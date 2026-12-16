import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Analysis, Customer, Delivery
from ..schemas import DeliveryOut, ErrorOut, canonical_mailbox
from ..security import current_customer
from ..services import n8n
from ..services.state import fail_delivery, load, now
from .email_connection import find_connection

router = APIRouter(tags=["deliveries"])


def delivery_out(d: Delivery) -> DeliveryOut:
    error = ErrorOut(code=d.error_code, message=d.error_message) if d.error_code else None
    return DeliveryOut(
        id=d.id, analysis_id=d.analysis_id, status=d.status, sender_email=d.sender_email,
        recipient_email=d.recipient_email, message_id=d.message_id, error=error,
        created_at=d.created_at, sent_at=d.sent_at,
    )


def latest_delivery(db: Session, analysis_id: uuid.UUID, customer_id: uuid.UUID) -> Delivery | None:
    delivery_id = db.scalar(
        select(Delivery.id)
        .where(Delivery.analysis_id == analysis_id, Delivery.customer_id == customer_id)
        .order_by(Delivery.created_at.desc())
        .limit(1)
    )
    return load(db, Delivery, delivery_id, customer_id) if delivery_id else None


@router.post("/analyses/{analysis_id}/deliveries", status_code=202, response_model=DeliveryOut)
def request_delivery(
    analysis_id: uuid.UUID,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Email a completed report from the customer's own account to the analysis recipient."""
    analysis = load(db, Analysis, analysis_id, customer.id)
    if analysis.status != "completed":
        raise HTTPException(409, f"The analysis is {analysis.status}, so there is no report to send")
    connection = find_connection(db, customer)
    if not connection:
        raise HTTPException(409, "Connect an email account first")
    if canonical_mailbox(analysis.recipient_email) == connection.mailbox:
        raise HTTPException(409, "The recipient must be different from the connected sender account")
    latest_delivery(db, analysis.id, customer.id)  # expires a stuck attempt so it can be retried

    delivery = Delivery(
        customer_id=customer.id,
        analysis_id=analysis.id,
        connection_id=connection.id,
        sender_email=connection.email,
        recipient_email=analysis.recipient_email,
        deadline_at=now() + timedelta(seconds=settings.delivery_timeout_seconds),
    )
    db.add(delivery)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This report has already been sent or is being sent") from exc

    try:
        n8n.trigger("deliver", {"delivery_id": str(delivery.id)})
    except n8n.N8nUnavailable as exc:
        delivery = load(db, Delivery, delivery.id, customer.id)
        if delivery.status == "pending":
            fail_delivery(delivery, "n8n_unavailable", str(exc))
        db.commit()
    return delivery_out(delivery)


@router.get("/deliveries/{delivery_id}", response_model=DeliveryOut)
def get_delivery(
    delivery_id: uuid.UUID,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    delivery = load(db, Delivery, delivery_id, customer.id)
    db.commit()
    return delivery_out(delivery)
