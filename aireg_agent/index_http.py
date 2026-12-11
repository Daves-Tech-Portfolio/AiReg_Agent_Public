"""Read-only adapter for the operator-configured protected Index deployment."""

import json
import re
from datetime import date
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from .evidence import QUESTIONS, READ_TOOL, MalformedEvidence, validated_evidence
from .expanded import JURISDICTIONS, market_keywords, parse_evidence, parse_locator_scope
from .planning import MAX_QUESTION_BYTES, TARGETED_QUERIES
from .smartrouter import RejectRedirects
from .telemetry import current_session_id, operation, propagation_headers

MAX_BODY_BYTES = 48_000
MAX_REVIEW_PACKET_BYTES = 160_000
REQUEST_TIMEOUT = 8
OFFICIAL_SOURCE_HOSTS = frozenset({"eur-lex.europa.eu", "publications.europa.eu"})
VERSION_ID = re.compile(r"[a-zA-Z0-9._-]{1,100}")
LEXICAL_FALLBACK_REASONS = (
    "query_embedding_unavailable", "historical_vectors_retired", "query_vectors_unavailable",
)


class IndexConfigurationError(ValueError):
    pass


class IndexDenied(PermissionError):
    pass


class IndexUnavailable(OSError):
    pass


class IndexReleaseChanged(IndexUnavailable):
    pass


class IndexNotCurrent(IndexUnavailable):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def require_usable_freshness(payload, as_of):
    freshness = payload.get("freshness")
    if not isinstance(freshness, dict):
        raise IndexNotCurrent("source_freshness_unverified")
    effective = freshness.get("asOf")
    try:
        if (not isinstance(effective, str) or date.fromisoformat(effective).isoformat() != effective
                or (as_of is not None and effective != as_of)):
            raise ValueError
    except ValueError:
        raise IndexNotCurrent("source_freshness_unverified") from None
    state = freshness.get("state")
    usable = freshness.get("currentLawUsable")
    if usable is True and (state == "checked" or (state == "historical" and as_of is not None)):
        return
    if usable is False:
        reasons = {"review_pending": "source_update_pending_review", "stale": "source_freshness_stale",
                   "withdrawn": "source_withdrawn"}
        if isinstance(state, str) and state in reasons:
            raise IndexNotCurrent(reasons[state])
    raise IndexNotCurrent("source_freshness_unverified")


class IndexHttp:
    def __init__(self, origin: str, bypass_secret: str = "", *, retrieval_mode="hybrid",
                 search_token=None, allow_expanded=False, open_request=None):
        try:
            parsed = urlsplit(origin)
            # The deployment origin is operator configuration and never a tool argument.
            if (parsed.scheme != "https" or not parsed.hostname or parsed.port is not None
                    or parsed.netloc != parsed.hostname or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment
                    or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", parsed.hostname)
                    or not re.search(r"\.[a-z][a-z0-9-]+$", parsed.hostname)):
                raise IndexConfigurationError("Index origin must be a trusted HTTPS origin without a path.")
        except ValueError:
            raise IndexConfigurationError("Index origin must be a trusted HTTPS origin without a path.") from None
        if (bypass_secret or search_token is None) and not re.fullmatch(r"[!-~]{16,256}", bypass_secret):
            raise IndexConfigurationError("Index protection bypass credential is missing or malformed.")
        if retrieval_mode not in ("hybrid", "lexical"):
            raise IndexConfigurationError("Index retrieval mode must be hybrid or lexical.")
        if search_token is not None and not re.fullmatch(r"[!-~]{32,512}", search_token):
            raise IndexConfigurationError("Index search credential is malformed.")
        self._search_token = search_token
        self._allow_expanded = allow_expanded
        self.origin = f"https://{parsed.hostname}"
        self.retrieval_mode = retrieval_mode
        self._bypass_secret = bypass_secret
        self._open = open_request or build_opener(RejectRedirects()).open

    def search(self, tool, question, jurisdiction, *, version=None, query_variant="primary", as_of=None,
               retrieval_mode=None, semantic_query=None):
        if tool != READ_TOOL or question not in QUESTIONS or jurisdiction != "EU" or query_variant not in ("primary", "targeted"):
            raise IndexDenied
        if version is not None and (not isinstance(version, str) or not VERSION_ID.fullmatch(version)):
            raise MalformedEvidence

        mode = self.retrieval_mode if retrieval_mode is None else retrieval_mode
        if mode not in ("hybrid", "lexical"):
            raise IndexDenied
        if semantic_query is not None and (not isinstance(semantic_query, str) or not semantic_query.strip()
                                           or len(semantic_query.encode()) > MAX_QUESTION_BYTES
                                           or any(ord(char) < 32 for char in semantic_query)):
            raise MalformedEvidence
        with operation("agent.index.search") as span:
            return self._search(question, jurisdiction, version, query_variant, as_of, mode,
                                semantic_query, span)

    def search_expanded(self, tool, question, jurisdiction, *, as_of, retrieval_mode, pin=None,
                        source_id=None, authority=None, confirmed_product=None):
        if tool != READ_TOOL or jurisdiction not in JURISDICTIONS or not self._search_token or not self._allow_expanded:
            raise IndexDenied
        if (retrieval_mode not in ("hybrid", "lexical") or not isinstance(question, str)
                or not question.strip() or len(question.encode()) > MAX_QUESTION_BYTES
                or any(ord(char) < 32 for char in question)):
            raise MalformedEvidence
        try:
            if date.fromisoformat(as_of).isoformat() != as_of:
                raise ValueError
        except (TypeError, ValueError):
            raise MalformedEvidence from None
        query = market_keywords(question, jurisdiction)
        params = {"corpus": "expanded", "query": query, "jurisdiction": jurisdiction,
                  "asOf": as_of, "mode": retrieval_mode, "limit": 5}
        if retrieval_mode == "hybrid":
            semantic_query = query
            if confirmed_product:
                prefix = " Product context: "
                facts = []
                used = len((query + prefix).encode())
                for fact in confirmed_product:
                    used += len(fact.encode()) + 1
                    if used <= MAX_QUESTION_BYTES:
                        facts.append(fact)
                    else:
                        break
                if facts:
                    semantic_query += prefix + " ".join(facts)
            params.update({"semanticQuery": semantic_query, "fallback": "lexical"})
        if pin:
            params["version"] = pin[0]
        if source_id:
            params["sourceId"] = source_id
        if authority:
            params["authority"] = authority
        with operation("agent.index.search") as span:
            payload = self._read_json("/api/search", {}, body=params, expanded=True,
                                      headers={"Authorization": f"Bearer {self._search_token}"})
            mode = actual_search_mode(payload, retrieval_mode)
            evidence, release, expected = parse_evidence(payload, jurisdiction, as_of, pin=pin,
                                                         source_id=source_id, authority=authority)
            span.set_attribute("index.version", release[0])
            span.set_attribute("index.generation", release[1])
            span.set_attribute("index.retrieval_mode", mode)
            span.set_attribute("agent.evidence_count", len(evidence))
            reason = payload["freshness"].get("reason") if not evidence else None
            return evidence, release, expected, mode, reason, parse_locator_scope(payload)

    def _search(self, question, jurisdiction, version, query_variant, as_of, requested_mode, semantic_query, span):
        query = TARGETED_QUERIES[question] if query_variant == "targeted" else QUESTIONS[question]
        params = {"query": query, "jurisdiction": jurisdiction, "mode": requested_mode, "limit": 5}
        if requested_mode == "hybrid":
            params["fallback"] = "lexical"
        if version is not None:
            params["version"] = version
        if as_of is not None:
            try:
                if not isinstance(as_of, str) or date.fromisoformat(as_of).isoformat() != as_of:
                    raise MalformedEvidence
            except ValueError:
                raise MalformedEvidence from None
            params["asOf"] = as_of
        if self._search_token:
            if requested_mode == "hybrid" and semantic_query:
                params["semanticQuery"] = semantic_query
            payload = self._read_json("/api/search", {}, body=params,
                                      headers={"Authorization": f"Bearer {self._search_token}"})
        else:
            payload = self._read_json("/api/search", params)
        try:
            mode = actual_search_mode(payload, requested_mode)
            fallback_reason = payload.get("reason")
            require_usable_freshness(payload, as_of)
            rows = validated_evidence(payload, source_hosts=OFFICIAL_SOURCE_HOSTS)
            for row in rows:
                if not VERSION_ID.fullmatch(row["indexVersion"]):
                    raise MalformedEvidence
            request_id = payload.get("requestId")
            if isinstance(request_id, str) and re.fullmatch(r"[0-9a-f-]{36}", request_id):
                span.set_attribute("index.request_id", request_id)
            if rows:
                span.set_attribute("index.version", rows[0]["indexVersion"])
                span.set_attribute("index.generation", rows[0]["indexGeneration"])
            span.set_attribute("index.retrieval_mode", mode)
            if mode != requested_mode:
                span.set_attribute("index.retrieval_fallback", fallback_reason)
            span.set_attribute("agent.evidence_count", len(rows))
            return rows
        except (ValueError, RecursionError):
            raise MalformedEvidence from None

    def review_packet(self, celex, credential, *, timeout):
        return self._read_json("/api/review-packets", {"celex": celex, "limit": 1},
                               headers={"Authorization": f"Bearer {credential}"},
                               timeout=timeout, max_bytes=MAX_REVIEW_PACKET_BYTES)

    def _read_json(self, path, params, *, headers=None, body=None, expanded=False,
                   timeout=REQUEST_TIMEOUT, max_bytes=MAX_BODY_BYTES):
        url = f"{self.origin}{path}" + (f"?{urlencode(params)}" if params else "")
        trace_headers = propagation_headers()
        if session := current_session_id():
            trace_headers["x-aireg-session-id"] = session
        request = Request(url, headers={
            **trace_headers,
            "Accept": "application/json",
            **({"x-vercel-protection-bypass": self._bypass_secret} if self._bypass_secret else {}),
            **({"Content-Type": "application/json"} if body is not None else {}),
            **(headers or {}),
        }, data=json.dumps(body).encode() if body is not None else None,
                          method="POST" if body is not None else "GET")
        try:
            with self._open(request, timeout=timeout) as response:
                if response.getcode() != 200 or response.headers.get_content_type() != "application/json":
                    raise IndexUnavailable
                raw = response.read(max_bytes + 1)
        except HTTPError as error:
            if error.code in (401, 403):
                raise IndexDenied from None
            if expanded and error.code in (409, 503):
                try:
                    reason = json.loads(error.read(1024)).get("error")
                except (AttributeError, TypeError, ValueError):
                    reason = None
                if reason in {"expanded_release_changed", "index_changed_during_request"}:
                    raise IndexReleaseChanged from None
            raise IndexUnavailable from None
        except OSError:
            raise IndexUnavailable from None

        try:
            if len(raw) > max_bytes:
                raise MalformedEvidence
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise MalformedEvidence from None


def actual_search_mode(payload, requested_mode):
    if not isinstance(payload, dict):
        raise MalformedEvidence
    mode = payload.get("mode")
    if mode != requested_mode and (requested_mode != "hybrid" or mode != "lexical"
            or payload.get("requestedMode") != "hybrid"
            or payload.get("reason") not in LEXICAL_FALLBACK_REASONS):
        raise MalformedEvidence
    return mode
