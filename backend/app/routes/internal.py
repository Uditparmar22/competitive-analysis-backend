"""Callbacks from n8n. Every route needs the service token."""
import uuid
from email.message import EmailMessage
from email.utils import make_msgid

from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Analysis, Delivery, EmailConnection
from ..schemas import ExecutionFailedIn, FailedIn, ResultIn, RunningIn, canonical_mailbox
from ..security import decrypt_for_customer, require_service_token
from ..services import mailer
from ..services.report import InvalidReport, build_report, render
from ..services.state import fail_analysis, fail_delivery, load, now

router = APIRouter(prefix="/internal", dependencies=[Depends(require_service_token)], include_in_schema=False)


def _running_analysis(db: Session, analysis_id: uuid.UUID, execution_id: str) -> Analysis:
    """Accept a result only from the execution that started this analysis."""
    analysis = load(db, Analysis, analysis_id)
    if analysis.status != "running" or analysis.n8n_execution_id != execution_id:
        db.commit()
        raise HTTPException(409, f"Callback refused: analysis is {analysis.status}")
    return analysis


@router.post("/analyses/{analysis_id}/running")
def analysis_running(analysis_id: uuid.UUID, body: RunningIn, db: Session = Depends(get_db)):
    analysis = load(db, Analysis, analysis_id)
    if analysis.status != "queued":
        db.commit()
        raise HTTPException(409, f"Callback refused: analysis is {analysis.status}")
    analysis.status, analysis.started_at = "running", now()
    analysis.n8n_execution_id = body.execution_id
    db.commit()
    return {"status": analysis.status}


@router.post("/analyses/{analysis_id}/result")
def analysis_result(analysis_id: uuid.UUID, body: ResultIn, db: Session = Depends(get_db)):
    analysis = _running_analysis(db, analysis_id, body.execution_id)
    analysis.evidence = body.model_dump(mode="json", include={"sources", "facts"})
    try:
        analysis.report = build_report(body, analysis.request)
        analysis.status, analysis.finished_at = "completed", now()
    except InvalidReport as exc:
        fail_analysis(analysis, "report_invalid", f"The generated report failed its evidence check: {exc}")
    db.commit()
    return {"status": analysis.status}


@router.post("/analyses/{analysis_id}/failed")
def analysis_failed(analysis_id: uuid.UUID, body: FailedIn, db: Session = Depends(get_db)):
    analysis = _running_analysis(db, analysis_id, body.execution_id)
    fail_analysis(analysis, body.code, body.message)
    db.commit()
    return {"status": analysis.status}


@router.post("/executions/{execution_id}/failed")
def execution_failed(execution_id: str, body: ExecutionFailedIn, db: Session = Depends(get_db)):
    """Safety net: n8n's Error Trigger knows only the execution ID."""
    analysis_id = db.scalar(select(Analysis.id).where(Analysis.n8n_execution_id == execution_id))
    if analysis_id:
        analysis = load(db, Analysis, analysis_id)
        if analysis.status == "running":
            fail_analysis(analysis, "workflow_failed", f"The n8n workflow failed: {body.message}")
        db.commit()
    # A delivery is never changed here: the backend does the sending, so it already knows the outcome.
    return {"matched": bool(analysis_id)}


@router.post("/deliveries/{delivery_id}/send")
def send_delivery(delivery_id: uuid.UUID, body: RunningIn, db: Session = Depends(get_db)):
    """Send one delivery. n8n supplies only its ID; the sender comes from the delivery's own customer."""
    delivery = load(db, Delivery, delivery_id)
    if delivery.status != "pending":
        db.commit()
        raise HTTPException(409, f"Send refused: delivery is {delivery.status}")
    # Claim it and commit before sending, so a repeated call can't send a second email.
    delivery.status = "sending"
    delivery.n8n_execution_id = body.execution_id
    db.commit()

    try:
        message_id, sender = _send(db, delivery)
        delivery = load_sending(db, delivery_id)
        delivery.status, delivery.sent_at = "sent", now()
        delivery.message_id, delivery.sender_email = message_id, sender
    except mailer.MailError as exc:
        delivery = load_sending(db, delivery_id)
        fail_delivery(delivery, exc.code, exc.message)
        if exc.code == "email_auth_failed" and delivery.connection_id:
            db.get(EmailConnection, delivery.connection_id).status = "needs_reauth"
    db.commit()
    return {"status": delivery.status, "error_code": delivery.error_code}


def load_sending(db: Session, delivery_id: uuid.UUID) -> Delivery:
    """Lock the claimed row again to record the outcome, even if its deadline has just passed."""
    return db.scalar(
        select(Delivery).where(Delivery.id == delivery_id).with_for_update().execution_options(populate_existing=True)
    )


def _send(db: Session, delivery: Delivery) -> tuple[str, str]:
    analysis = db.scalar(
        select(Analysis).where(Analysis.id == delivery.analysis_id, Analysis.customer_id == delivery.customer_id)
    )
    connection = db.scalar(
        select(EmailConnection).where(
            EmailConnection.id == delivery.connection_id,
            EmailConnection.customer_id == delivery.customer_id,
        )
    )
    if connection is None:
        raise mailer.MailError("email_not_connected", "The sender account was disconnected.")
    if connection.mailbox == canonical_mailbox(delivery.recipient_email):
        raise mailer.MailError("recipient_is_sender", "The recipient is the same as the sender account.")
    try:
        password = decrypt_for_customer(connection.encrypted_password, delivery.customer_id)
    except InvalidTag as exc:
        raise mailer.MailError("email_auth_failed", "The stored credential is unreadable. Reconnect the account.") from exc

    message = EmailMessage()
    message["From"] = connection.email
    message["To"] = delivery.recipient_email
    message["Subject"] = " ".join(f"Competitive analysis: {analysis.report['companies']['company']}".split())
    message["Message-ID"] = make_msgid(domain=connection.email.rsplit("@", 1)[1])
    message.set_content(render(analysis.report, "md"))
    message.add_alternative(render(analysis.report, "html"), subtype="html")

    sender = connection.email
    db.commit()  # don't hold a transaction open during SMTP
    mailer.send(sender, password, message)
    return message["Message-ID"], sender
