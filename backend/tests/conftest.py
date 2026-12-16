import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

# Tests use their own database on the same PostgreSQL server, never the app's data.
app_url = make_url(os.environ["DATABASE_URL"])
test_url = app_url.set(database="app_test")
with create_engine(app_url, isolation_level="AUTOCOMMIT").connect() as connection:
    if not connection.scalar(text("SELECT 1 FROM pg_database WHERE datname = 'app_test'")):
        connection.execute(text("CREATE DATABASE app_test"))
os.environ["DATABASE_URL"] = test_url.render_as_string(hide_password=False)

from fastapi.testclient import TestClient  # noqa: E402

from app.cli import create_customer  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import mailer, n8n  # noqa: E402

PASSWORDS = {"sender.a@gmail.com": "passwordforaaaaa", "sender.b@gmail.com": "passwordforbbbbb"}


@pytest.fixture(autouse=True)
def clean_database():
    assert engine.url.database == "app_test"
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def triggers(monkeypatch):
    """Everything the backend sent to n8n."""
    calls = []
    monkeypatch.setattr(n8n, "trigger", lambda action, payload: calls.append({"action": action, **payload}))
    return calls


@pytest.fixture
def outbox(monkeypatch):
    """Fake Gmail: checks passwords like the real one and records accepted messages."""
    sent = []

    def verify(email, password):
        if PASSWORDS.get(email) != password:
            raise mailer.MailError("email_auth_failed", "rejected")

    def send(email, password, message):
        verify(email, password)
        sent.append(message)

    monkeypatch.setattr(mailer, "verify", verify)
    monkeypatch.setattr(mailer, "send", send)
    return sent


class Api:
    """A customer's view of the API, plus n8n's callbacks."""

    def __init__(self, client, key):
        self.client = client
        self.headers = {"Authorization": f"Bearer {key}"}
        self.service = {"X-Service-Token": settings.internal_service_token.get_secret_value()}

    def get(self, path):
        return self.client.get(path, headers=self.headers)

    def post(self, path, body=None):
        return self.client.post(path, json=body, headers=self.headers)

    def connect(self, email, password=None):
        body = {"email": email, "app_password": password or PASSWORDS[email]}
        return self.client.put("/email-connection", json=body, headers=self.headers)

    def callback(self, path, body):
        return self.client.post(f"/internal{path}", json=body, headers=self.service)

    def submit(self, name, recipient):
        response = self.post("/analyses", request_body(name, recipient))
        assert response.status_code == 202, response.text
        return response.json()["id"]

    def complete(self, name, recipient, execution_id="1"):
        analysis_id = self.submit(name, recipient)
        self.callback(f"/analyses/{analysis_id}/running", {"execution_id": execution_id})
        response = self.callback(f"/analyses/{analysis_id}/result", result_body(execution_id))
        assert response.json() == {"status": "completed"}, response.text
        return analysis_id


@pytest.fixture
def a(client, triggers, outbox):
    return Api(client, create_customer("Customer A"))


@pytest.fixture
def b(client, triggers, outbox):
    return Api(client, create_customer("Customer B"))


def request_body(name="Acme", recipient="manager@example.com"):
    return {
        "company": {"name": name, "website": "acme.com"},
        "competitors": [
            {"name": "Rival One", "website": "https://rival-one.com"},
            {"name": "Rival Two", "website": "https://rival-two.com"},
        ],
        "priorities": ["pricing"],
        "recipient_email": recipient,
    }


def result_body(execution_id="1"):
    keys = ("company", "competitor_1", "competitor_2")
    sources = [
        {"id": f"S{n}", "company_key": key, "kind": "web", "url": f"https://{key.replace('_', '-')}.com/pricing",
         "title": "Pricing", "fetched_at": "2026-12-16T10:00:00Z",
         "text": f"Plans start at ${n}9 per month.\nBuilt for small teams."}
        for n, key in enumerate(keys, 1)
    ]
    facts = [
        {"id": f"F{n}", "company_key": key, "dimension": "pricing", "statement": f"Starts at ${n}9 a month",
         "quote": f"Plans start at ${n}9 per month.", "source_id": f"S{n}"}
        for n, key in enumerate(keys, 1)
    ]
    fact = {"text": "Plans start at $19 per month.", "type": "fact", "fact_ids": ["F1"]}
    view = {"text": "Price is the clearest advantage.", "type": "interpretation", "fact_ids": ["F1", "F2"]}
    report = {
        "executive_summary": [fact, view],
        "comparison": [{
            "dimension": "pricing",
            "company": {"text": "From $19", "fact_ids": ["F1"]},
            "competitor_1": {"text": "From $29", "fact_ids": ["F2"]},
            "competitor_2": {"text": "From $39", "fact_ids": ["F3"]},
            "meaning": "Cheapest entry price of the three.",
        }],
        "profiles": [{**fact, "company_key": "company"}],
        "similarities": [], "differentiators": [], "strengths": [], "weaknesses": [],
        "market_gaps": [view], "opportunities": [view], "threats": [view],
        "recommendations": [
            {"priority": "low", "action": "Later", "rationale": "Less urgent.", "fact_ids": []},
            {"priority": "high", "action": "Lead with price", "rationale": "It is lowest.", "fact_ids": ["F1"]},
        ],
    }
    return {"execution_id": execution_id, "report": report, "sources": sources, "facts": facts,
            "limitations": ["Official websites only."], "models": ["test"]}
