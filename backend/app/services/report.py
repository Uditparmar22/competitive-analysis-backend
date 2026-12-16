"""Checks the LLM's draft against the collected evidence, then renders it."""
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from pydantic import ValidationError

from ..schemas import Cell, ComparisonRow, DraftReport, FactIn, ResultIn, Statement

UNAVAILABLE = "Not found on the pages reviewed"
DIMENSIONS = {
    "products_features": "Products and key features",
    "target_customers": "Target customers and industries",
    "pricing": "Pricing and packaging",
    "positioning": "Positioning and value proposition",
    "differentiators": "Differentiators",
    "go_to_market": "Marketing and go-to-market",
}
COMPANY_KEYS = ("company", "competitor_1", "competitor_2")
STATEMENT_SECTIONS = (
    "executive_summary", "profiles", "similarities", "differentiators", "strengths",
    "weaknesses", "market_gaps", "opportunities", "threats",
)

NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
NUMBER_WORDS = {word: str(n) for n, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
NUMBER_WORD = re.compile(rf"\b({'|'.join(NUMBER_WORDS)})\b", re.IGNORECASE)
MONEY_OR_PERCENT = re.compile(r"[$€£]\s?(\d+(?:[.,]\d+)*)|(\d+(?:[.,]\d+)*)\s?%")


class InvalidReport(Exception):
    pass


def normalise(text: str) -> str:
    """Must match normalise() in n8n/src/lib.js."""
    for fancy, plain in (("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'),
                         ("–", "-"), ("—", "-"), (" ", " ")):
        text = text.replace(fancy, plain)
    return re.sub(r"\s+", " ", text).strip().lower()


def _number(raw: str) -> str:
    raw = raw.replace(",", "")
    return raw.rstrip("0").rstrip(".") if "." in raw else raw


def numbers(text: str) -> set[str]:
    return {_number(n) for n in NUMBER.findall(text)}


def evidence_numbers(text: str) -> set[str]:
    """Figures in a quote, where "One site" also supports "1 site"."""
    return numbers(text) | {NUMBER_WORDS[w.lower()] for w in NUMBER_WORD.findall(text)}


def money_and_percentages(text: str) -> set[str]:
    return {_number(a or b) for a, b in MONEY_OR_PERCENT.findall(text)}


class Checker:
    def __init__(self, result: ResultIn):
        sources = {s.id: s for s in result.sources}
        if len(sources) != len(result.sources) or len({f.id for f in result.facts}) != len(result.facts):
            raise InvalidReport("duplicate source or fact IDs")
        for fact in result.facts:
            source = sources.get(fact.source_id)
            if not source or source.company_key != fact.company_key:
                raise InvalidReport(f"fact {fact.id} does not belong to its source")
            if not fact.quote.strip() or normalise(fact.quote) not in normalise(source.text):
                raise InvalidReport(f"the quote for fact {fact.id} is not in its source")
        self.facts: dict[str, FactIn] = {f.id: f for f in result.facts}
        self.all_numbers = evidence_numbers(" ".join(f.quote for f in result.facts))
        self.removed = 0

    def _known(self, fact_ids: list[str]) -> None:
        unknown = [i for i in fact_ids if i not in self.facts]
        if unknown:
            raise InvalidReport(f"the report cites unknown facts: {', '.join(unknown[:5])}")

    def _figures_supported(self, text: str, fact_ids: list[str]) -> bool:
        return numbers(text) <= evidence_numbers(" ".join(self.facts[i].quote for i in fact_ids))

    def statements(self, items: list) -> list:
        kept = []
        for item in items:
            self._known(item.fact_ids)
            cited = {self.facts[i].company_key for i in item.fact_ids}
            if item.type == "fact":
                supported = bool(cited) and self._figures_supported(item.text, item.fact_ids)
                supported = supported and getattr(item, "company_key", None) in (None, *cited)
                if len(cited) > 1:
                    # Combining companies is the model's own comparison, and where it mixes them up.
                    item = item.model_copy(update={"type": "interpretation"})
            else:
                # Interpretation is free-form, but may not introduce prices or percentages.
                supported = money_and_percentages(item.text) <= self.all_numbers
            if supported:
                kept.append(item)
            else:
                self.removed += 1
        return kept

    def cell(self, cell: Cell, company_key: str, dimension: str) -> Cell:
        self._known(cell.fact_ids)
        own_facts = all(self.facts[i].company_key == company_key for i in cell.fact_ids)
        if cell.fact_ids and own_facts and self._figures_supported(cell.text, cell.fact_ids):
            return cell
        # Use the verified facts directly. "Unavailable" must mean there is no evidence.
        own = [f for f in self.facts.values() if f.company_key == company_key]
        cited = [f for f in own if f.id in cell.fact_ids]
        facts = (cited or [f for f in own if f.dimension == dimension])[:4]
        if not facts:
            return Cell(text=UNAVAILABLE)
        texts = [f.statement if self._figures_supported(f.statement, [f.id]) else " ".join(f.quote.split()) for f in facts]
        return Cell(text=" ".join(t if t.endswith((".", "!", "?")) else t + "." for t in texts), fact_ids=[f.id for f in facts])

    def comparison(self, rows: list[ComparisonRow]) -> list[ComparisonRow]:
        by_dimension = {row.dimension: row for row in rows}
        checked = []
        for dimension in DIMENSIONS:
            row = by_dimension.get(dimension)
            if row is None:
                empty = Cell(text=UNAVAILABLE)
                row = ComparisonRow(dimension=dimension, company=empty, competitor_1=empty,
                                    competitor_2=empty, meaning="")
            cells = {key: self.cell(getattr(row, key), key, dimension) for key in COMPANY_KEYS}
            meaning = self.statements([Statement(text=row.meaning, type="interpretation")])
            checked.append(ComparisonRow(dimension=dimension, meaning=meaning[0].text if meaning else "", **cells))
        return checked


def build_report(result: ResultIn, request: dict) -> dict:
    """Return the final report, or raise InvalidReport if its evidence doesn't hold up."""
    try:
        draft = DraftReport.model_validate(result.report)
    except ValidationError as exc:
        where = ".".join(str(part) for part in exc.errors()[0]["loc"])
        raise InvalidReport(f"the LLM's report has an invalid or missing field: {where}") from exc

    checker = Checker(result)
    sections = {name: checker.statements(getattr(draft, name)) for name in STATEMENT_SECTIONS}
    comparison = checker.comparison(draft.comparison)

    recommendations = []
    for item in sorted(draft.recommendations, key=lambda r: ("high", "medium", "low").index(r.priority)):
        checker._known(item.fact_ids)
        if money_and_percentages(f"{item.action} {item.rationale}") <= checker.all_numbers:
            recommendations.append(item)
        else:
            checker.removed += 1

    if not sections["executive_summary"] or not recommendations:
        raise InvalidReport("too little of the report was supported by evidence")

    limitations = list(result.limitations)
    if checker.removed:
        limitations.append(
            f"{checker.removed} generated statement(s) were removed because the evidence did not support them."
        )

    return {
        "companies": {
            "company": request["company"]["name"],
            "competitor_1": request["competitors"][0]["name"],
            "competitor_2": request["competitors"][1]["name"],
        },
        "priorities": request["priorities"],
        **{name: [s.model_dump() for s in items] for name, items in sections.items()},
        "comparison": [row.model_dump() for row in comparison],
        "recommendations": [r.model_dump() for r in recommendations],
        "facts": [f.model_dump() for f in result.facts],
        "sources": [s.model_dump(mode="json", exclude={"text"}) for s in result.sources],
        "limitations": limitations,
        "models": result.models,
    }


_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent.parent / "templates"),
    autoescape=lambda name: bool(name) and ".html" in name,
    trim_blocks=True,
    lstrip_blocks=True,
)


def _markdown_safe(value: str) -> str:
    """Page and LLM text must not be able to add links, HTML or table columns."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", " ".join(str(value).split()))


_templates.filters["md"] = _markdown_safe


def render(report: dict, fmt: str) -> str:
    facts = {f["id"]: f for f in report["facts"]}
    order = {s["id"]: n for n, s in enumerate(report["sources"], 1)}

    def citations(fact_ids: list[str]) -> list[dict]:
        """Numbered sources behind some facts, each listed once."""
        ids = sorted({facts[i]["source_id"] for i in fact_ids}, key=order.get)
        urls = {s["id"]: s["url"] for s in report["sources"]}
        return [{"n": order[i], "url": urls[i]} for i in ids]

    return _templates.get_template(f"report.{fmt}.j2").render(
        r=report, dimensions=DIMENSIONS, keys=COMPANY_KEYS, citations=citations, unavailable=UNAVAILABLE
    )
