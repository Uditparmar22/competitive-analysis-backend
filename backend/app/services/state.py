"""Shared status handling for analyses and deliveries."""
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Analysis, Delivery


def now() -> datetime:
    return datetime.now(UTC)


def fail_analysis(analysis: Analysis, code: str, message: str) -> None:
    analysis.status, analysis.finished_at = "failed", now()
    analysis.error_code, analysis.error_message = code, message


def fail_delivery(delivery: Delivery, code: str, message: str) -> None:
    delivery.status = "failed"
    delivery.error_code, delivery.error_message = code, message


def expire(record: Analysis | Delivery) -> None:
    """Fail a run whose callback never came. Called with the row locked."""
    if record.deadline_at > now():
        return
    if isinstance(record, Analysis) and record.status in ("queued", "running"):
        fail_analysis(record, "timed_out", "The workflow did not finish in time.")
    elif isinstance(record, Delivery) and record.status == "pending":
        fail_delivery(record, "timed_out", "The workflow did not start the delivery in time.")
    elif isinstance(record, Delivery) and record.status == "sending":
        fail_delivery(
            record, "delivery_unconfirmed",
            "Sending was interrupted, so the outcome is unknown. Check the Sent folder before retrying.",
        )


def load(db: Session, model: type, record_id: uuid.UUID, customer_id: uuid.UUID | None = None):
    """Load and lock one record. With customer_id, another customer's record looks missing.

    The caller commits.
    """
    query = (
        select(model).where(model.id == record_id).with_for_update().execution_options(populate_existing=True)
    )
    if customer_id is not None:
        query = query.where(model.customer_id == customer_id)
    record = db.scalar(query)
    if record is None:
        raise HTTPException(404, f"{model.__name__} not found")
    expire(record)
    return record
