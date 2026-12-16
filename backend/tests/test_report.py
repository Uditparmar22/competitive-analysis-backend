"""The evidence check, and safe rendering."""
import pytest

from app.schemas import ResultIn
from app.services.report import UNAVAILABLE, InvalidReport, build_report, render

from .conftest import request_body, result_body


def build(change=lambda body: None):
    body = result_body()
    change(body)
    return build_report(ResultIn(**body), request_body())


def test_supported_report_is_complete():
    report = build()
    pricing = next(row for row in report["comparison"] if row["dimension"] == "pricing")
    assert pricing["competitor_2"]["text"] == "From $39"
    assert len(report["comparison"]) == 6
    assert report["recommendations"][0]["priority"] == "high"
    assert "text" not in report["sources"][0]
    missing = next(row for row in report["comparison"] if row["dimension"] == "positioning")
    assert missing["company"]["text"] == UNAVAILABLE


@pytest.mark.parametrize("change, message", [
    (lambda b: b["facts"][0].update(quote="Plans start at $5 per month."), "not in its source"),
    (lambda b: b["facts"][0].update(source_id="S2"), "does not belong"),
    (lambda b: b["report"]["threats"][0].update(fact_ids=["F99"]), "unknown facts"),
    (lambda b: b["report"].pop("threats"), "threats"),
])
def test_broken_evidence_is_refused(change, message):
    with pytest.raises(InvalidReport, match=message):
        build(change)


@pytest.mark.parametrize("cell", [
    {"text": "From $25", "fact_ids": ["F2"]},  # figure not in the quote
    {"text": "From $19", "fact_ids": ["F1"]},  # another company's evidence
    {"text": "Not publicly available", "fact_ids": []},  # overlooked evidence
])
def test_unsupported_cell_falls_back_to_verified_facts(cell):
    report = build(lambda b: b["report"]["comparison"][0].update(competitor_1=cell))
    pricing = next(row for row in report["comparison"] if row["dimension"] == "pricing")
    assert pricing["competitor_1"] == {"text": "Starts at $29 a month.", "fact_ids": ["F2"]}


def test_rejected_cell_uses_the_facts_it_cited():
    def change(body):
        body["facts"][1]["dimension"] = "positioning"
        body["report"]["comparison"][0]["competitor_1"] = {"text": "From $25", "fact_ids": ["F2"]}
    pricing = next(row for row in build(change)["comparison"] if row["dimension"] == "pricing")
    assert pricing["competitor_1"]["fact_ids"] == ["F2"]


def test_cell_without_any_evidence_is_unavailable():
    def change(body):
        body["facts"][1]["dimension"] = "positioning"
        body["report"]["comparison"][0]["competitor_1"] = {"text": "Free plan", "fact_ids": []}
    pricing = next(row for row in build(change)["comparison"] if row["dimension"] == "pricing")
    assert pricing["competitor_1"] == {"text": UNAVAILABLE, "fact_ids": []}


def test_number_words_in_a_quote_support_figures():
    def change(body):
        body["sources"][0]["text"] = body["facts"][0]["quote"] = "Starter $19 One site"
        body["report"]["comparison"][0]["company"]["text"] = "$19 for 1 site"
    pricing = next(row for row in build(change)["comparison"] if row["dimension"] == "pricing")
    assert pricing["company"]["text"] == "$19 for 1 site"


def test_only_single_company_statements_count_as_sourced_facts():
    def change(body):
        body["report"]["similarities"] = [{"type": "fact", "text": "Both publish prices.", "fact_ids": ["F1", "F2"]}]
        body["report"]["strengths"] = [
            {"company_key": "competitor_2", "type": "fact", "text": "Publishes prices.", "fact_ids": ["F1"]}]
    report = build(change)
    assert report["similarities"][0]["type"] == "interpretation"
    assert report["strengths"] == []  # cites another company's evidence


def test_unsupported_statements_are_removed_and_disclosed():
    def change(body):
        body["report"]["profiles"] = [
            {"company_key": "company", "type": "fact", "text": "Has 5,000 customers.", "fact_ids": ["F1"]},
            {"company_key": "company", "type": "fact", "text": "Is popular.", "fact_ids": []},
        ]
        body["report"]["opportunities"] = [
            {"type": "interpretation", "text": "Undercut them at $7.", "fact_ids": []},
            {"type": "interpretation", "text": "Reach parity within 90 days.", "fact_ids": []},
        ]
    report = build(change)
    assert report["profiles"] == []
    assert [s["text"] for s in report["opportunities"]] == ["Reach parity within 90 days."]
    assert report["limitations"][-1].startswith("3 generated statement(s)")


def test_rendering_escapes_untrusted_text():
    def change(body):
        body["report"]["threats"][0]["text"] = "<script>x</script> [click](http://evil.test) | a"
    report = build(change)
    html, md = render(report, "html"), render(report, "md")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "[click](http" not in md and "<script>" not in md
    assert 'href="https://company.com/pricing"' in html and "(<https://company.com/pricing>)" in md


def test_a_result_failing_the_check_fails_the_analysis(a):
    analysis_id = a.submit("Acme", "m@example.com")
    a.callback(f"/analyses/{analysis_id}/running", {"execution_id": "1"})
    body = result_body()
    body["report"]["threats"][0]["fact_ids"] = ["F99"]
    assert a.callback(f"/analyses/{analysis_id}/result", body).json() == {"status": "failed"}
    assert a.get(f"/analyses/{analysis_id}").json()["error"]["code"] == "report_invalid"
