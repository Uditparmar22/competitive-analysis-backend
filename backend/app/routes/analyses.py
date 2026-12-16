import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Analysis, Customer
from ..schemas import AnalysisIn, AnalysisOut, ErrorOut, canonical_mailbox
from ..security import current_customer
from ..services import n8n
from ..services.report import render
from ..services.state import fail_analysis, load, now
from .deliveries import delivery_out, latest_delivery
from .email_connection import find_connection

router = APIRouter(prefix="/analyses", tags=["analyses"])


def analysis_out(db: Session, a: Analysis) -> AnalysisOut:
    delivery = latest_delivery(db, a.id, a.customer_id)
    return AnalysisOut(
        id=a.id,
        status=a.status,
        company=a.request["company"]["name"],
        competitors=[c["name"] for c in a.request["competitors"]],
        recipient_email=a.recipient_email,
        error=ErrorOut(code=a.error_code, message=a.error_message) if a.error_code else None,
        email_delivery=delivery_out(delivery) if delivery else None,
        report_url=f"/analyses/{a.id}/report" if a.status == "completed" else None,
        created_at=a.created_at,
        started_at=a.started_at,
        finished_at=a.finished_at,
    )


@router.post("", status_code=202, response_model=AnalysisOut)
def submit(body: AnalysisIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    connection = find_connection(db, customer)
    if connection and canonical_mailbox(body.recipient_email) == connection.mailbox:
        raise HTTPException(422, "The recipient must be different from the connected sender account")

    request = body.model_dump(exclude={"recipient_email"})
    analysis = Analysis(
        customer_id=customer.id,
        request=request,
        recipient_email=body.recipient_email,
        deadline_at=now() + timedelta(seconds=settings.analysis_timeout_seconds),
    )
    db.add(analysis)
    db.commit()

    try:
        # n8n never sees the customer ID, recipient or sender. It only needs the analysis ID.
        n8n.trigger("analyze", {"analysis_id": str(analysis.id), **request})
    except n8n.N8nUnavailable as exc:
        analysis = load(db, Analysis, analysis.id, customer.id)
        if analysis.status == "queued":
            fail_analysis(analysis, "n8n_unavailable", str(exc))
        db.commit()
    return analysis_out(db, analysis)


@router.get("", response_model=list[AnalysisOut])
def list_own(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    ids = db.scalars(
        select(Analysis.id).where(Analysis.customer_id == customer.id).order_by(Analysis.created_at.desc()).limit(50)
    ).all()
    result = [analysis_out(db, load(db, Analysis, i, customer.id)) for i in ids]
    db.commit()
    return result


@router.get("/{analysis_id}", response_model=AnalysisOut)
def get_one(analysis_id: uuid.UUID, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    result = analysis_out(db, load(db, Analysis, analysis_id, customer.id))
    db.commit()
    return result


@router.get("/{analysis_id}/report")
def get_report(
    analysis_id: uuid.UUID,
    format: Literal["json", "html", "md"] = "json",
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    analysis = load(db, Analysis, analysis_id, customer.id)
    db.commit()
    if analysis.status != "completed":
        raise HTTPException(409, f"The analysis is {analysis.status}, so there is no report")
    if format == "json":
        return JSONResponse({
            "analysis_id": str(analysis.id),
            "generated_at": analysis.finished_at.isoformat(),
            **analysis.report,
        })
    text = render(analysis.report, format)
    return HTMLResponse(text) if format == "html" else PlainTextResponse(text, media_type="text/markdown")
