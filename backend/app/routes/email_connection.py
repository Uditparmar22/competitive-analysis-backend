from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Customer, EmailConnection
from ..schemas import EmailConnectionIn, EmailConnectionOut, canonical_mailbox
from ..security import current_customer, encrypt_for_customer
from ..services import mailer
from ..services.state import now

router = APIRouter(prefix="/email-connection", tags=["email connection"])


def find_connection(db: Session, customer: Customer) -> EmailConnection | None:
    return db.scalar(select(EmailConnection).where(EmailConnection.customer_id == customer.id))


@router.put("", response_model=EmailConnectionOut)
def connect(
    body: EmailConnectionIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Connect or replace this customer's sender account. Saved only if the login works."""
    password = body.app_password.get_secret_value().replace(" ", "")  # Google shows it in groups of four
    try:
        mailer.verify(body.email, password)
    except mailer.MailError as exc:
        status = 400 if exc.code == "email_auth_failed" else 502
        raise HTTPException(status, {"code": exc.code, "message": exc.message}) from exc

    connection = find_connection(db, customer) or EmailConnection(customer_id=customer.id)
    connection.email = body.email
    connection.mailbox = canonical_mailbox(body.email)
    connection.encrypted_password = encrypt_for_customer(password, customer.id)
    connection.status = "active"
    connection.verified_at = now()
    db.add(connection)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This mailbox is already connected to another customer") from exc
    return connection


@router.get("", response_model=EmailConnectionOut)
def show(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    connection = find_connection(db, customer)
    if not connection:
        raise HTTPException(404, "No email account is connected")
    return connection


@router.delete("", status_code=204)
def disconnect(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    connection = find_connection(db, customer)
    if connection:
        db.delete(connection)
        db.commit()
    return Response(status_code=204)
