import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

Timestamp = DateTime(timezone=True)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


class EmailConnection(Base):
    """One connected sender account per customer."""

    __tablename__ = "email_connections"
    # (id, customer_id) is the target of the composite foreign key on deliveries.
    __table_args__ = (UniqueConstraint("id", "customer_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), unique=True)
    email: Mapped[str] = mapped_column(String(320))
    # Canonical mailbox, so one mailbox can't be connected by two customers.
    mailbox: Mapped[str] = mapped_column(String(320), unique=True)
    encrypted_password: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | needs_reauth
    verified_at: Mapped[datetime] = mapped_column(Timestamp)


class Analysis(Base):
    __tablename__ = "analyses"
    __table_args__ = (UniqueConstraint("id", "customer_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | completed | failed
    request: Mapped[dict] = mapped_column(JSONB)
    recipient_email: Mapped[str] = mapped_column(String(320))
    n8n_execution_id: Mapped[str | None] = mapped_column(String(64))
    report: Mapped[dict | None] = mapped_column(JSONB)
    evidence: Mapped[dict | None] = mapped_column(JSONB)  # page text and facts as received
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(Timestamp)
    finished_at: Mapped[datetime | None] = mapped_column(Timestamp)
    deadline_at: Mapped[datetime] = mapped_column(Timestamp)


class Delivery(Base):
    """One attempt to email a report.

    Both composite foreign keys share customer_id, so PostgreSQL itself refuses a row that
    pairs one customer's report with another customer's email account.
    """

    __tablename__ = "deliveries"
    __table_args__ = (
        ForeignKeyConstraint(["analysis_id", "customer_id"], ["analyses.id", "analyses.customer_id"]),
        ForeignKeyConstraint(
            ["connection_id", "customer_id"],
            ["email_connections.id", "email_connections.customer_id"],
            ondelete="SET NULL (connection_id)",
        ),
        # A report can't be queued twice or sent again after success. Failed attempts may be retried.
        Index(
            "one_live_delivery_per_analysis",
            "analysis_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'sending', 'sent')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    analysis_id: Mapped[uuid.UUID]
    connection_id: Mapped[uuid.UUID | None]
    sender_email: Mapped[str] = mapped_column(String(320))
    recipient_email: Mapped[str] = mapped_column(String(320))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | sending | sent | failed
    n8n_execution_id: Mapped[str | None] = mapped_column(String(64))
    message_id: Mapped[str | None] = mapped_column(String(320))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(Timestamp)
    deadline_at: Mapped[datetime] = mapped_column(Timestamp)
