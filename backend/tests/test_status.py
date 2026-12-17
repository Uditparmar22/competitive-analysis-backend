"""Analysis and delivery status, including every way a run can fail."""
import smtplib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.models import Analysis, Delivery
from app.services import mailer, n8n

from .conftest import PASSWORDS, request_body, result_body
from .test_isolation import send


def test_status_moves_through_queued_running_completed(a):
    analysis_id = a.submit("Acme", "manager@example.com")
    path = f"/analyses/{analysis_id}"
    assert a.get(path).json()["status"] == "queued"
    assert a.get(f"{path}/report").status_code == 409
    a.callback(f"{path}/running", {"execution_id": "1"})
    assert a.get(path).json()["status"] == "running"
    a.callback(f"{path}/result", result_body())
    body = a.get(path).json()
    assert body["status"] == "completed" and body["email_delivery"] is None
    assert a.get(body["report_url"]).json()["analysis_id"] == analysis_id


def test_unreachable_n8n_is_reported(a, monkeypatch):
    def down(action, payload):
        raise n8n.N8nUnavailable("n8n could not be reached (ConnectError)")
    monkeypatch.setattr(n8n, "trigger", down)
    body = a.post("/analyses", request_body()).json()
    assert body["status"] == "failed" and body["error"]["code"] == "n8n_unavailable"


def test_failure_callback_and_error_trigger(a):
    first, second = a.submit("Acme", "m@example.com"), a.submit("Acme", "m@example.com")
    for analysis_id, execution_id in ((first, "1"), (second, "2")):
        a.callback(f"/analyses/{analysis_id}/running", {"execution_id": execution_id})
    a.callback(f"/analyses/{first}/failed",
               {"execution_id": "1", "code": "research_failed", "message": "No readable page for Rival One."})
    assert a.get(f"/analyses/{first}").json()["error"]["code"] == "research_failed"
    assert a.callback("/executions/2/failed", {"message": "node crashed"}).json() == {"matched": True}
    assert a.get(f"/analyses/{second}").json()["error"]["code"] == "workflow_failed"


def test_late_duplicate_and_foreign_callbacks_are_refused(a):
    analysis_id = a.submit("Acme", "m@example.com")
    path = f"/analyses/{analysis_id}"
    assert a.callback(f"{path}/result", result_body()).status_code == 409  # not running yet
    assert a.callback(f"{path}/running", {"execution_id": "1"}).status_code == 200
    assert a.callback(f"{path}/running", {"execution_id": "2"}).status_code == 409
    assert a.callback(f"{path}/result", result_body("2")).status_code == 409  # another execution
    assert a.callback(f"{path}/result", result_body("1")).status_code == 200
    assert a.callback(f"{path}/result", result_body("1")).status_code == 409


@pytest.mark.parametrize("start", [False, True])
def test_overdue_analysis_fails(a, db, start):
    analysis_id = a.submit("Acme", "m@example.com")
    if start:
        a.callback(f"/analyses/{analysis_id}/running", {"execution_id": "1"})
    db.get(Analysis, uuid.UUID(analysis_id)).deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert a.get(f"/analyses/{analysis_id}").json()["error"]["code"] == "timed_out"
    assert a.callback(f"/analyses/{analysis_id}/result", result_body()).status_code == 409


def test_failed_email_is_never_sent_and_can_be_retried(a, outbox, monkeypatch):
    a.connect("sender.a@gmail.com")
    analysis_id = a.complete("Acme", "m@example.com")
    original = PASSWORDS["sender.a@gmail.com"]
    monkeypatch.setitem(PASSWORDS, "sender.a@gmail.com", "changed-at-google")
    send(a, a.post(f"/analyses/{analysis_id}/deliveries").json()["id"])

    body = a.get(f"/analyses/{analysis_id}").json()
    assert body["status"] == "completed" and body["error"] is None
    assert body["email_delivery"]["status"] == "failed"
    assert body["email_delivery"]["error"]["code"] == "email_auth_failed"
    assert body["email_delivery"]["sent_at"] is None and outbox == []
    assert a.get("/email-connection").json()["status"] == "needs_reauth"

    monkeypatch.setitem(PASSWORDS, "sender.a@gmail.com", original)
    a.connect("sender.a@gmail.com")
    retry = a.post(f"/analyses/{analysis_id}/deliveries")
    assert send(a, retry.json()["id"]).json()["status"] == "sent" and len(outbox) == 1


def test_a_report_is_emailed_once(a, outbox):
    a.connect("sender.a@gmail.com")
    analysis_id = a.complete("Acme", "m@example.com")
    delivery_id = a.post(f"/analyses/{analysis_id}/deliveries").json()["id"]
    assert a.post(f"/analyses/{analysis_id}/deliveries").status_code == 409
    assert send(a, delivery_id).status_code == 200
    assert send(a, delivery_id).status_code == 409
    assert a.post(f"/analyses/{analysis_id}/deliveries").status_code == 409
    assert len(outbox) == 1


def test_interrupted_send_is_not_reported_as_sent(a, db):
    a.connect("sender.a@gmail.com")
    analysis_id = a.complete("Acme", "m@example.com")
    delivery = db.get(Delivery, uuid.UUID(a.post(f"/analyses/{analysis_id}/deliveries").json()["id"]))
    delivery.status, delivery.deadline_at = "sending", datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    body = a.get(f"/deliveries/{delivery.id}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "delivery_unconfirmed"


def test_delivery_needs_a_report_an_account_and_another_recipient(a):
    running = a.submit("Acme", "m@example.com")
    assert a.post(f"/analyses/{running}/deliveries").status_code == 409
    analysis_id = a.complete("Acme", "Sender.A+reports@googlemail.com", "2")
    assert a.post(f"/analyses/{analysis_id}/deliveries").json()["detail"] == "Connect an email account first"
    a.connect("sender.a@gmail.com")
    assert "different" in a.post(f"/analyses/{analysis_id}/deliveries").json()["detail"]
    assert a.post("/analyses", request_body(recipient="sendera@gmail.com")).status_code == 422


@pytest.mark.parametrize("error, code", [
    (smtplib.SMTPRecipientsRefused({}), "recipient_rejected"),
    (smtplib.SMTPDataError(552, b"blocked"), "email_rejected"),
    (smtplib.SMTPServerDisconnected(), "delivery_unconfirmed"),
    (TimeoutError(), "delivery_unconfirmed"),
])
def test_smtp_errors_map_to_useful_codes(monkeypatch, error, code):
    class FakeSmtp:
        def __init__(self, *args, **kwargs): pass
        def starttls(self, context): pass
        def login(self, *args): pass
        def close(self): pass
        def send_message(self, *args, **kwargs): raise error
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    with pytest.raises(mailer.MailError) as caught:
        mailer.send("a@gmail.com", "secret", None)
    assert caught.value.code == code


@pytest.mark.parametrize("login_errors, code", [
    ([smtplib.SMTPAuthenticationError(535, b"bad")], "email_auth_failed"),
    # Gmail closes the connection instead of replying 535 when an app password is revoked.
    ([smtplib.SMTPServerDisconnected(), smtplib.SMTPServerDisconnected()], "email_auth_failed"),
    ([smtplib.SMTPServerDisconnected(), None], None),
    ([TimeoutError()], "email_provider_unavailable"),
])
def test_login_errors_map_to_useful_codes(monkeypatch, login_errors, code):
    attempts = iter(login_errors)

    class FakeSmtp:
        def __init__(self, *args, **kwargs): pass
        def starttls(self, context): pass
        def login(self, *args):
            error = next(attempts)
            if error:
                raise error
        def close(self): pass
        def send_message(self, *args, **kwargs): pass
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    if code is None:
        mailer.send("a@gmail.com", "secret", None)
        return
    with pytest.raises(mailer.MailError) as caught:
        mailer.send("a@gmail.com", "secret", None)
    assert caught.value.code == code


@pytest.mark.parametrize("website", [
    "http://localhost/", "http://backend:8000/", "http://127.0.0.1/", "http://169.254.169.254/latest",
    "http://[::1]/", "http://2130706433/", "ftp://rival.com", "https://user:pw@rival.com",
    "https://rival.com:8443/", "http://db.internal/",
])
def test_private_websites_are_rejected(a, website):
    body = request_body()
    body["competitors"][0]["website"] = website
    assert a.post("/analyses", body).status_code == 422


def test_exactly_two_different_competitors(a):
    body = request_body()
    assert a.post("/analyses", {**body, "competitors": body["competitors"][:1]}).status_code == 422
    assert a.post("/analyses", {**body, "competitors": [body["competitors"][0]] * 2}).status_code == 422
    body["company"] = {"name": "Acme", "description": "A short description of what Acme does."}
    assert a.post("/analyses", body).status_code == 202
