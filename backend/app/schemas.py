import ipaddress
import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, SecretStr, model_validator

BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".arpa", ".test", ".example")


def public_website(value: str) -> str:
    """Accept only ordinary public web addresses. n8n's SSRF protection is the second layer."""
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    host = (parts.hostname or "").rstrip(".").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("must be an http or https URL")
    if parts.username or parts.password or parts.port not in (None, 80, 443):
        raise ValueError("must not contain credentials or a custom port")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("must use a domain name, not an IP address")
    if "." not in host or host.endswith(BLOCKED_SUFFIXES) or host.rsplit(".", 1)[1].isdigit():
        raise ValueError("must be a public domain name")
    return f"{parts.scheme}://{host}{parts.path or '/'}"


def site_key(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def canonical_mailbox(email: str) -> str:
    """Same mailbox, same string. Gmail ignores dots and anything after a plus sign."""
    local, domain = email.strip().lower().rsplit("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.split("+", 1)[0].replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


Website = Annotated[str, Field(max_length=500), AfterValidator(public_website)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Priority = Literal["pricing", "features", "positioning", "target_customers", "marketing", "differentiators"]


class StrictModel(BaseModel):
    # Unknown fields are rejected, so a caller can't slip in a customer_id or connection_id.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CompanyIn(StrictModel):
    name: Name
    website: Website | None = None
    description: str | None = Field(None, min_length=20, max_length=2000)

    @model_validator(mode="after")
    def website_or_description(self):
        if not self.website and not self.description:
            raise ValueError("provide a website or a short description")
        return self


class CompetitorIn(StrictModel):
    name: Name
    website: Website


class AnalysisIn(StrictModel):
    company: CompanyIn
    competitors: list[CompetitorIn] = Field(min_length=2, max_length=2)
    priorities: list[Priority] = Field(default_factory=list, max_length=6)
    recipient_email: EmailStr

    @model_validator(mode="after")
    def three_different_companies(self):
        sites = [site_key(c.website) for c in (self.company, *self.competitors) if c.website]
        names = [c.name.lower() for c in (self.company, *self.competitors)]
        if len(set(sites)) != len(sites) or len(set(names)) != 3:
            raise ValueError("the company and both competitors must be different")
        return self


class EmailConnectionIn(StrictModel):
    email: EmailStr
    app_password: SecretStr = Field(min_length=8, max_length=200)


class EmailConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    email: str
    status: str
    verified_at: datetime


class ErrorOut(BaseModel):
    code: str
    message: str


class DeliveryOut(BaseModel):
    id: uuid.UUID
    analysis_id: uuid.UUID
    status: str
    sender_email: str
    recipient_email: str
    message_id: str | None
    error: ErrorOut | None
    created_at: datetime
    sent_at: datetime | None


class AnalysisOut(BaseModel):
    id: uuid.UUID
    status: str
    company: str
    competitors: list[str]
    recipient_email: str
    error: ErrorOut | None
    email_delivery: DeliveryOut | None
    report_url: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


# --- Callbacks from n8n ---

class RunningIn(StrictModel):
    execution_id: str = Field(min_length=1, max_length=64)


class FailedIn(StrictModel):
    execution_id: str = Field(min_length=1, max_length=64)
    code: str = Field(pattern=r"^[a-z_]{3,60}$")
    message: str = Field(max_length=2000)


class ExecutionFailedIn(StrictModel):
    message: str = Field(max_length=2000)


CompanyKey = Literal["company", "competitor_1", "competitor_2"]


class SourceIn(BaseModel):
    id: str = Field(pattern=r"^S\d+$")
    company_key: CompanyKey
    kind: Literal["web", "customer_provided"]
    url: str | None
    title: str
    fetched_at: datetime
    text: str


class FactIn(BaseModel):
    id: str = Field(pattern=r"^F\d+$")
    company_key: CompanyKey
    dimension: str
    statement: str
    quote: str
    source_id: str


class Statement(BaseModel):
    text: str
    type: Literal["fact", "interpretation"]
    fact_ids: list[str] = []


class CompanyStatement(Statement):
    company_key: CompanyKey


class Cell(BaseModel):
    text: str
    fact_ids: list[str] = []


class ComparisonRow(BaseModel):
    dimension: str
    company: Cell
    competitor_1: Cell
    competitor_2: Cell
    meaning: str


class Recommendation(BaseModel):
    priority: Literal["high", "medium", "low"]
    action: str
    rationale: str
    fact_ids: list[str] = []


class DraftReport(BaseModel):
    """What the LLM must return."""
    executive_summary: list[Statement]
    comparison: list[ComparisonRow]
    profiles: list[CompanyStatement]
    similarities: list[Statement]
    differentiators: list[CompanyStatement]
    strengths: list[CompanyStatement]
    weaknesses: list[CompanyStatement]
    market_gaps: list[Statement]
    opportunities: list[Statement]
    threats: list[Statement]
    recommendations: list[Recommendation] = Field(min_length=1)


class ResultIn(StrictModel):
    execution_id: str
    report: dict
    sources: list[SourceIn]
    facts: list[FactIn]
    limitations: list[str] = []
    models: list[str] = []
