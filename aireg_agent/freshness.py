"""Read-only review of a bounded difference between two published Index snapshots."""

from datetime import date
from uuid import uuid4

from .evidence import QUESTIONS, READ_TOOL, MalformedEvidence
from .index_http import IndexDenied, IndexUnavailable, VERSION_ID
from .planning import supported_rows
from .telemetry import current_trace_id, operation


def compare_published(index, goal, before, after):
    if goal not in QUESTIONS:
        raise ValueError("Unknown freshness research goal.")
    for snapshot in (before, after):
        effective = date.fromisoformat(snapshot["as_of"])
        if not VERSION_ID.fullmatch(snapshot["version"]) or effective.isoformat() != snapshot["as_of"]:
            raise ValueError("Freshness snapshots require explicit published versions and ISO dates.")
    if before["as_of"] >= after["as_of"] or before["version"] == after["version"]:
        raise ValueError("Freshness comparison requires distinct versions and increasing dates.")

    review_id = uuid4().hex
    compared = {}
    index_generation = None
    reason = None
    with operation("agent.freshness.compare", review_id) as span:
        for side, snapshot in (("before", before), ("after", after)):
            try:
                rows = index.search(READ_TOOL, goal, "EU", version=snapshot["version"],
                                    query_variant="targeted", as_of=snapshot["as_of"])
            except IndexDenied:
                reason = "policy_denied"
                break
            except (IndexUnavailable, MalformedEvidence, TimeoutError):
                reason = "evidence_unavailable"
                break
            versions = {row["indexVersion"] for row in rows}
            generations = {row["indexGeneration"] for row in rows}
            if rows and (versions != {snapshot["version"]} or len(generations) != 1
                         or (index_generation is not None and generations != {index_generation})):
                reason = "inconsistent_evidence"
                break
            if generations:
                index_generation = next(iter(generations))
            relevant = supported_rows(goal, rows)
            if not relevant:
                reason = "insufficient_coverage"
            evidence_bytes = sum(len(row["text"].encode()) for row in relevant)
            if evidence_bytes > 4_000:
                reason = "evidence_budget_exhausted"
            else:
                compared[side] = {"version": snapshot["version"], "asOf": snapshot["as_of"], "citations": relevant}

        successful = reason is None
        change = None
        if successful:
            def snapshot_text(side):
                return {(row["provision"], row["text"], row["appliesFrom"])
                        for row in compared[side]["citations"]}
            change = snapshot_text("before") != snapshot_text("after")
        action = ("investigate_coverage" if not successful else
                  "review_selected_difference" if change else "verify_unchanged_selection")
        span.set_attribute("agent.outcome", "completed" if successful else "partial")
        if reason:
            span.set_attribute("agent.stop_reason", reason)
        return {
            "contract": "agent.freshness.v1",
            "reviewId": review_id,
            "traceId": current_trace_id(),
            "status": "completed" if successful else "partial",
            "scope": "published_versions_only",
            "jurisdiction": "EU",
            "question": QUESTIONS[goal],
            "indexGeneration": index_generation,
            "snapshots": compared,
            "selectedEvidenceChanged": change,
            "suggestedAction": action,
            "humanReviewRequired": True,
            "stopReason": reason,
        }
