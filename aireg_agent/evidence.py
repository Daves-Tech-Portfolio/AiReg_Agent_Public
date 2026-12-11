"""Fixture evidence and read-only tool boundary for the headless graph."""

from datetime import date
from typing import Literal, TypedDict
from urllib.parse import urlsplit

from .planning import QUESTION_TEXT


class Evidence(TypedDict):
    provision: str
    version: str
    indexVersion: str
    indexGeneration: int
    title: str
    text: str
    url: str
    appliesFrom: str | None
    publishedOn: str
    sourceTitle: str
    jurisdiction: Literal["EU"]
    score: float


class FixtureDenied(Exception):
    pass


class MalformedEvidence(ValueError):
    pass


QUESTIONS = QUESTION_TEXT
READ_TOOL = "index.search"
EVIDENCE_CONTRACT = "index.evidence.v1"
INDEX_VERSION = "eu-ai-act-synthetic-v1"
FIXTURE_VERSION = "fixture.1"


class FixtureIndex:
    """Adapt a deterministic scenario to the existing Index response contract."""

    def __init__(self, access: Literal["allowed", "denied"] = "allowed") -> None:
        if access not in {"allowed", "denied"}:
            raise ValueError("Unknown fixture access policy")
        self.access = access

    def invoke(self, tool: str, question: str, jurisdiction: str) -> object:
        if tool != READ_TOOL or self.access == "denied":
            raise FixtureDenied
        if question not in QUESTIONS or jurisdiction != "EU":
            raise FixtureDenied
        provision, label, text = {
            "literacy": ("art_4", "AI literacy", "Synthetic rule: providers and deployers take measures for appropriate AI literacy."),
            "application": (
                "art_113/a",
                "Application timetable",
                "Synthetic case: the selected literacy provision applies from 2 February 2025.",
            ),
            "general_application": (
                "art_113/default", "General application",
                "Synthetic case: the general application date is 2 August 2026.",
            ),
            "entry_into_force": (
                "art_113/entry-into-force", "Entry into force",
                "Synthetic case: the regulation enters into force on the twentieth day after publication.",
            ),
        }.get(question, (None, None, None))
        records = [
            ("art_3/3", "Provider definition", "Synthetic definition: a provider develops and markets a system."),
            ("art_3/4", "Deployer definition", "Synthetic definition: a deployer uses a system under its authority."),
        ] if question == "role_scope" else [(provision, label, text)]
        return {
            "contract": EVIDENCE_CONTRACT,
            "status": "ok",
            "mode": "lexical",
            "requestId": f"fixture-{question}",
            "evidence": [{
                "provision": provision,
                "version": INDEX_VERSION,
                "indexVersion": INDEX_VERSION,
                "indexGeneration": 1,
                "title": label,
                "text": text,
                "url": f"https://example.test/eu-ai-act#{provision.replace('/', '-')}",
                "appliesFrom": {"general_application": "2026-08-02", "entry_into_force": "2024-08-01"}.get(
                    question, "2025-02-02",
                ),
                "publishedOn": "2024-07-12",
                "sourceTitle": "EU AI Act synthetic fixture",
                "jurisdiction": "EU",
                "score": 1.0,
            } for provision, label, text in records],
        }


def validated_evidence(payload: object, *, source_hosts=frozenset({"example.test"})) -> list[Evidence]:
    if not isinstance(payload, dict) or payload.get("contract") != EVIDENCE_CONTRACT:
        raise MalformedEvidence
    rows = payload.get("evidence")
    if (
        payload.get("status") not in ("ok", "no_evidence")
        or not isinstance(rows, list)
        or len(rows) > 5
        or bool(rows) != (payload["status"] == "ok")
    ):
        raise MalformedEvidence

    evidence: list[Evidence] = []
    for row in rows:
        fields = (
            "provision", "version", "indexVersion", "title", "text", "url",
            "publishedOn", "sourceTitle",
        )
        if not isinstance(row, dict) or any(
            not isinstance(row.get(field), str)
            or not row[field].strip()
            or len(row[field].encode()) > (8_000 if field == "text" else 300)
            for field in fields
        ):
            raise MalformedEvidence
        try:
            url = urlsplit(row["url"])
            if (
                url.scheme != "https" or url.hostname not in source_hosts
                or url.username is not None or url.port is not None or url.query
                or not url.fragment or row["jurisdiction"] != "EU"
                or (url.hostname == "eur-lex.europa.eu" and not url.path.startswith("/eli/"))
                or (url.hostname == "publications.europa.eu" and not url.path.startswith("/resource/"))
                or type(row["indexGeneration"]) is not int or row["indexGeneration"] < 1
                or type(row["score"]) not in {int, float}
                or not -1_000_000 <= row["score"] <= 1_000_000
            ):
                raise MalformedEvidence
            for field in ("publishedOn", "appliesFrom"):
                value = row[field]
                if field == "appliesFrom" and value is None:
                    continue
                if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                    raise MalformedEvidence
            evidence.append({key: row[key] for key in Evidence.__annotations__})
        except (KeyError, ValueError):
            raise MalformedEvidence from None
    return evidence
