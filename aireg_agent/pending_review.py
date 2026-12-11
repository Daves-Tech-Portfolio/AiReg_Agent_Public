"""Read one unpublished review packet and propose an operator follow-up."""

from datetime import date, datetime
import re
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from .evidence import MalformedEvidence
from .index_http import IndexDenied, IndexUnavailable, OFFICIAL_SOURCE_HOSTS, REQUEST_TIMEOUT, VERSION_ID
from .telemetry import current_trace_id, operation

CELEX_PATTERN = r"^3[0-9]{4}[RL][0-9]{4}(?:R\([0-9]{2}\))?$"
DIGEST = re.compile(r"[a-f0-9]{64}")
CODE = re.compile(r"[a-z][a-z0-9_]{0,79}")


def label(value, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise MalformedEvidence
    return value


def date_field(value, *, optional=False):
    if value is None and optional:
        return None
    if date.fromisoformat(label(value, 10)).isoformat() != value:
        raise MalformedEvidence
    return value


def timestamp(value):
    parsed = datetime.fromisoformat(label(value, 40))
    if parsed.tzinfo is None:
        raise MalformedEvidence
    return value


def official_url(value, *, provenance=False):
    parsed = urlsplit(label(value, 2000))
    if parsed.scheme != "https" or parsed.netloc not in OFFICIAL_SOURCE_HOSTS:
        raise MalformedEvidence
    if parsed.netloc == "publications.europa.eu":
        if not parsed.path.startswith("/resource/") or parsed.query or parsed.fragment:
            raise MalformedEvidence
    elif provenance or not parsed.path.startswith("/eli/"):
        raise MalformedEvidence
    return value


def version_summary(raw):
    if raw is None:
        return None
    version = label(raw["version"], 100)
    checksum = label(raw["checksum"], 64)
    if not VERSION_ID.fullmatch(version) or not DIGEST.fullmatch(checksum):
        raise MalformedEvidence
    return {
        "version": version,
        "checksum": checksum,
        "sourceUrl": official_url(raw["sourceUrl"]),
        "publicationDate": date_field(raw["publicationDate"], optional=True),
        "effectiveFrom": date_field(raw["effectiveFrom"], optional=True),
    }


def citation_rows(raw, expected):
    if not isinstance(raw, list) or len(raw) > 8 or (raw and expected is None):
        raise MalformedEvidence
    result = []
    for row in raw:
        source_version = label(row["sourceVersion"], 100)
        if (row["indexVersion"] != expected["version"] or not VERSION_ID.fullmatch(source_version)
                or type(row["truncated"]) is not bool):
            raise MalformedEvidence
        result.append({
            "provision": label(row["provision"]),
            "title": label(row["title"], 500),
            "text": label(row["text"], 1800),
            "indexVersion": expected["version"],
            "sourceVersion": source_version,
            "sourceUrl": official_url(row["sourceUrl"]),
            "publicationDate": date_field(row["publicationDate"], optional=True),
            "appliesFrom": date_field(row["appliesFrom"], optional=True),
            "truncated": row["truncated"],
        })
    return result


def validate_packet(payload, celex):
    try:
        if payload["contract"] != "index.review.v1" or payload["hasMore"] is not False:
            raise MalformedEvidence
        as_of = date_field(payload["asOf"])
        packets = payload["packets"]
        if not isinstance(packets, list) or len(packets) > 1:
            raise MalformedEvidence
        if not packets:
            return None
        raw = packets[0]
        if raw["celex"] != celex or raw["status"] != "pending_review":
            raise MalformedEvidence
        active = version_summary(payload["activeVersion"])
        staged = version_summary(raw["stagedVersion"])
        if not staged and (raw["before"] or raw["after"]):
            raise MalformedEvidence
        codes = raw["uncertainty"]
        if (not isinstance(codes, list) or len(codes) > 12
                or any(not CODE.fullmatch(label(code, 80)) for code in codes)):
            raise MalformedEvidence
        urls = raw["officialUrls"]
        refs = raw["provenance"]
        if not isinstance(urls, list) or not 1 <= len(urls) <= 8 or not isinstance(refs, list) or len(refs) > 8:
            raise MalformedEvidence
        provenance = []
        for reference in refs:
            checksum = label(reference["sha256"], 64)
            if not DIGEST.fullmatch(checksum):
                raise MalformedEvidence
            provenance.append({"uri": official_url(reference["uri"], provenance=True), "sha256": checksum})
        return {
            "asOf": as_of,
            "celex": celex,
            "subject": label(raw["subject"], 500),
            "relationship": label(raw["relationship"]),
            "checkedAt": timestamp(raw["checkedAt"]),
            "officialUrls": [official_url(url, provenance=True) for url in urls],
            "provenance": provenance,
            "activeVersion": active,
            "stagedVersion": staged,
            "before": citation_rows(raw["before"], active),
            "after": citation_rows(raw["after"], staged),
            "uncertainty": codes,
        }
    except (KeyError, TypeError, ValueError):
        raise MalformedEvidence from None


def investigate_pending(index, read_secret, celex, deadline):
    if not re.fullmatch(CELEX_PATTERN, celex):
        raise ValueError("Invalid CELEX identifier.")
    if not re.fullmatch(r"[!-~]{32,512}", read_secret):
        raise ValueError("Index review credential is malformed.")
    review_id = uuid4().hex
    with operation("agent.freshness.pending", review_id) as span:
        packet = None
        reason = None
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            with operation("agent.index.review_packets"):
                payload = index.review_packet(celex, read_secret, timeout=min(REQUEST_TIMEOUT, remaining))
                packet = validate_packet(payload, celex)
            if not packet:
                reason = "pending_packet_not_found"
            elif (not packet["stagedVersion"] or not packet["before"] or not packet["after"]
                  or "invalid_evidence_origin" in packet["uncertainty"]):
                reason = "comparison_evidence_incomplete"
        except IndexDenied:
            reason = "policy_denied"
        except (IndexUnavailable, MalformedEvidence, TimeoutError):
            reason = "review_evidence_unavailable"

        uncertainty = set(packet.pop("uncertainty")) if packet else set()
        uncertainty.add("pending_operator_review")
        if reason:
            uncertainty.add(reason)
        if packet and any(row["truncated"] for row in packet["before"] + packet["after"]):
            uncertainty.add("excerpt_truncated")
        if reason:
            action = "verify_and_stage_official_text" if packet and not packet["stagedVersion"] else "investigate_missing_evidence"
        else:
            action = "review_cited_before_and_after"
        outcome = "partial" if reason else "completed"
        span.set_attribute("agent.outcome", outcome)
        if reason:
            span.set_attribute("agent.stop_reason", reason)
        return {
            "contract": "agent.freshness.v1",
            "scope": "pending_source",
            "reviewId": review_id,
            "traceId": current_trace_id(),
            "status": outcome,
            "celex": celex,
            "packet": packet,
            "suggestedAction": action,
            "uncertainty": sorted(uncertainty),
            "humanReviewRequired": True,
            "stopReason": reason,
        }
