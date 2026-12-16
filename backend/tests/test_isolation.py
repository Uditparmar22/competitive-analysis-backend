"""Customer separation: whose data, and whose email account."""
import uuid
from datetime import UTC, datetime

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import Analysis, Delivery, EmailConnection
from app.security import decrypt_for_customer

from .conftest import PASSWORDS, request_body


def send(api, delivery_id, execution_id="9"):
    return api.callback(f"/deliveries/{delivery_id}/send", {"execution_id": execution_id})


def test_each_report_goes_from_its_own_account_to_its_own_recipient(a, b, outbox, triggers):
    a.connect("sender.a@gmail.com")
    b.connect("sender.b@gmail.com")
    analysis_a = a.complete("Company A", "manager.a@example.com", "1")
    analysis_b = b.complete("Company B", "manager.b@example.com", "2")

    # Deliver in the opposite order to submission.
    for api, analysis_id in ((b, analysis_b), (a, analysis_a)):
        delivery = api.post(f"/analyses/{analysis_id}/deliveries").json()
        assert delivery["status"] == "pending"
        assert send(api, delivery["id"]).json()["status"] == "sent"

    assert [(m["From"], m["To"], m["Subject"]) for m in outbox] == [
        ("sender.b@gmail.com", "manager.b@example.com", "Competitive analysis: Company B"),
        ("sender.a@gmail.com", "manager.a@example.com", "Competitive analysis: Company A"),
    ]
    email = a.get(f"/analyses/{analysis_a}").json()["email_delivery"]
    assert email["message_id"] == outbox[1]["Message-ID"]


def test_other_customers_records_look_missing(a, b):
    b.connect("sender.b@gmail.com")
    analysis_id = b.complete("Company B", "manager.b@example.com")
    delivery_id = b.post(f"/analyses/{analysis_id}/deliveries").json()["id"]
    a.connect("sender.a@gmail.com")

    assert a.get(f"/analyses/{analysis_id}").status_code == 404
    assert a.get(f"/analyses/{analysis_id}/report").status_code == 404
    assert a.post(f"/analyses/{analysis_id}/deliveries").status_code == 404
    assert a.get(f"/deliveries/{delivery_id}").status_code == 404
    assert a.get("/analyses").json() == []
    assert a.get("/email-connection").json()["email"] == "sender.a@gmail.com"


@pytest.mark.parametrize("field", ["customer_id", "connection_id", "sender_email"])
def test_caller_cannot_name_a_customer_or_sender(a, field):
    assert a.post("/analyses", {**request_body(), field: str(uuid.uuid4())}).status_code == 422


def test_database_refuses_to_mix_customers(a, b, db):
    a.connect("sender.a@gmail.com")
    b.connect("sender.b@gmail.com")
    analysis = db.get(Analysis, uuid.UUID(a.complete("Company A", "manager.a@example.com")))
    b_connection = db.scalar(select(EmailConnection).where(EmailConnection.email == "sender.b@gmail.com"))

    for customer_id in (analysis.customer_id, b_connection.customer_id):
        db.add(Delivery(customer_id=customer_id, analysis_id=analysis.id, connection_id=b_connection.id,
                        sender_email="x", recipient_email="y", deadline_at=datetime.now(UTC)))
        with pytest.raises(IntegrityError, match="foreign key"):
            db.commit()
        db.rollback()


def test_stored_password_is_encrypted_for_one_customer(a, b, db):
    a.connect("sender.a@gmail.com")
    b.connect("sender.b@gmail.com")
    row_a, row_b = db.scalars(select(EmailConnection).order_by(EmailConnection.email)).all()
    password = PASSWORDS["sender.a@gmail.com"]
    assert password.encode() not in row_a.encrypted_password
    assert decrypt_for_customer(row_a.encrypted_password, row_a.customer_id) == password
    with pytest.raises(InvalidTag):
        decrypt_for_customer(row_a.encrypted_password, row_b.customer_id)


def test_one_mailbox_cannot_serve_two_customers(a, b, monkeypatch):
    assert a.connect("sender.a@gmail.com").status_code == 200
    monkeypatch.setitem(PASSWORDS, "senderA+x@gmail.com", "passwordforaaaaa")
    assert b.connect("senderA+x@gmail.com").status_code == 409


def test_passwords_never_reach_responses_n8n_or_logs(a, triggers, caplog, capfd):
    secret = PASSWORDS["sender.a@gmail.com"]
    good = a.connect("sender.a@gmail.com")
    shown = a.get("/email-connection")
    rejected = a.connect("sender.a@gmail.com", "wrongpassword123")
    malformed = a.client.put("/email-connection", headers=a.headers, json={"email": "nope", "app_password": secret})
    analysis_id = a.complete("Company A", "manager.a@example.com")
    a.post(f"/analyses/{analysis_id}/deliveries")

    assert (rejected.status_code, malformed.status_code) == (400, 422)
    printed = capfd.readouterr()
    everything = good.text + shown.text + rejected.text + malformed.text + str(triggers)
    everything += caplog.text + printed.out + printed.err
    assert secret not in everything and "wrongpassword123" not in everything
    assert set(triggers[-1]) == {"action", "delivery_id"}
    assert "manager.a@example.com" not in str(triggers)


def test_authentication_is_required(client, a):
    assert client.get("/analyses").status_code == 401
    assert client.get("/analyses", headers={"Authorization": "Bearer ca_wrong"}).status_code == 401
    path = f"/internal/deliveries/{uuid.uuid4()}/send"
    assert client.post(path, json={"execution_id": "1"}, headers=a.headers).status_code == 401
