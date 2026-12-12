"""Bounded company website discovery and confirmed regulatory research scope."""

from contextvars import ContextVar
from datetime import UTC, datetime
from http.client import HTTPException
import os
import re
from time import monotonic
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

from .expanded import JURISDICTIONS, READING_CHECKS, ResearchPart, research_parts, resolve_jurisdictions
from .product import PageText, PublicPageStatus, product_url, read_public_resource

MAX_PAGES = 8
MAX_PROFILE_FACTS = 18
MAX_LOCATIONS = 150
MAX_PAGE_CONTEXT = 3_500
MAX_LINK_CANDIDATES = 36
MODEL_DISCOVERY_SECONDS = 12
AI_SIGNAL = re.compile(r"\b(?:AI|artificial intelligence|machine learning|automated|algorithmic)\b", re.I)
ECONOMIC_FOOTPRINT = re.compile(r"\b(?:GDP|FDI|foreign direct investment)\b", re.I)
browser_company_advance = ContextVar("browser_company_advance", default=False)
COMPANY_ADVANCE_NODES = {"company_screen_start", "company_continue", "company_write"}
FACT_KINDS = ("overview", "activity", "product", "audience", "role", "ai", "data", "decision", "footprint", "market", "sector")
LINK_TOPICS = ("about", "locations", "offices", "markets", "services", "solutions", "products", "technology", "privacy", "industries", "sectors", "insights", "intelligence")
LOCATION_PATHS = {"locations", "offices", "where-we-operate", "our-offices"}
HEADLINE_FOOTPRINT = re.compile(r"\b\d{1,3}\s+(?:jurisdictions|countries|territories|markets)\b", re.I)
INACTIVE = re.compile(r"\b(?:don't know|not sure|unknown|not confirmed|n/a)\b", re.I)


def company_enabled():
    return os.getenv("AIREG_AGENT_ENABLE_COMPANY_ASSESSMENT") == "1"


def public_company_enabled():
    return company_enabled() and os.getenv("AIREG_AGENT_ENABLE_PUBLIC_COMPANY_ASSESSMENT") == "1"


class CompanyPage(PageText):
    def __init__(self):
        super().__init__()
        self.links = []
        self.anchor = None
        self.description = ""

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and not self.description:
            meta = dict(attrs)
            if (meta.get("name") or "").casefold() == "description" and meta.get("content"):
                self.description = " ".join(meta["content"].split())
        if tag == "a":
            self.anchor = (dict(attrs).get("href"), [])
        super().handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor[1].append(data)
        super().handle_data(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            href, words = self.anchor
            if href and words:
                self.links.append((href, " ".join(" ".join(words).split())))
            self.anchor = None
        super().handle_endtag(tag)


def company_links(page, base, host):
    for href, label in page.links:
        try:
            candidate = product_url(urljoin(base, href))
        except ValueError:
            continue
        if candidate.hostname == host:
            yield candidate.geturl(), label


def crawl_company(url, question, *, deadline=None, read=read_public_resource, discover=None, page_limit=MAX_PAGES):
    """Read a small, deterministic company-site sample. Raw text stays in this call."""
    from .navigation import public_prose, redact_reported_text
    from .smartrouter import ModelOutputInvalid, ModelUnavailable

    if not url:
        return [], [], []
    network_deadline = monotonic() + 16
    deadline = min(deadline or float("inf"), network_deadline + (MODEL_DISCOVERY_SECONDS if discover else 0))
    initial = product_url(url)
    bare = initial.hostname.removeprefix("www.")
    hosts = {initial.hostname, bare, "www." + bare}
    pages, unavailable, footprint, seen = [], [], {}, set()
    question_words = set(re.findall(r"[a-z]{4,}", question.casefold()))
    robots_by_host = {}

    def allowed(target):
        host = product_url(target).hostname
        if host not in hosts:
            return False
        if host not in robots_by_host:
            robots = RobotFileParser()
            try:
                _, policy = read(f"https://{host}/robots.txt", deadline=min(deadline, network_deadline), hosts={host}, media_type="text/plain")
                robots.parse(policy.splitlines())
            except PublicPageStatus as error:
                if error.status not in (404, 410):
                    robots.disallow_all = True
                else:
                    robots.allow_all = True
            except (ValueError, OSError, HTTPException):
                robots.disallow_all = True
            robots_by_host[host] = robots
        return robots_by_host[host].can_fetch("*", target)

    pending = {url: (-1, 0)}
    for _ in range(min(page_limit, MAX_PAGES)):
        if not pending or monotonic() >= min(deadline, network_deadline):
            break
        target = min(pending, key=pending.__getitem__)
        pending.pop(target)
        seen.add(target)
        try:
            effective, markup = read(target, deadline=min(deadline, network_deadline), hosts=hosts, allowed=allowed)
            seen.add(effective)
        except (ValueError, OSError, HTTPException):
            unavailable.append({"url": target, "status": "unavailable"})
            continue
        parser = CompanyPage()
        parser.feed(markup)
        parser.close()
        host = product_url(effective).hostname
        links = list(dict.fromkeys(company_links(parser, effective, host)))
        path = product_url(effective).path.rstrip("/")
        location_directory = path.rsplit("/", 1)[-1].casefold() in LOCATION_PATHS
        if location_directory:
            for address, label in links:
                if (product_url(address).path.startswith(path + "/") and public_prose(label, 80)
                        and len(footprint) < MAX_LOCATIONS):
                    footprint.setdefault(label.casefold(), {"name": label, "url": address, "directory": effective})
        paragraphs = [redact_reported_text(piece) for piece in parser.pieces
                      if piece.casefold() not in {"skip to content", "speak with an expert", "learn more", "read more"}]
        excerpt = " ".join(paragraphs)[:MAX_PAGE_CONTEXT]
        # Keep a stated count visible even when it appears later on the page.
        stated = next((p for p in paragraphs if HEADLINE_FOOTPRINT.search(p) and public_prose(p, 400)), None)
        if stated and stated not in excerpt:
            excerpt = excerpt[:MAX_PAGE_CONTEXT - len(stated) - 1] + " " + stated
        pages.append({"url": effective, "status": "read", "text": excerpt, "reportedFootprint": stated,
                      "description": parser.description})
        candidates = {}
        for address, label in links:
            if address in seen or (location_directory and product_url(address).path.startswith(path + "/")):
                continue
            link_path = product_url(address).path
            words = set(re.findall(r"[a-z]{3,}", (link_path + " " + label).casefold()))
            topics = [i for i, topic in enumerate(LINK_TOPICS) if topic in words]
            priority = (min(topics, default=len(LINK_TOPICS)), -len(words & question_words))
            if topics and address not in pending and len(pending) < 80:
                pending[address] = priority
            if discover and len(candidates) < 120:
                safe_label = redact_reported_text(label)[:85]
                if public_prose(safe_label, 85):
                    candidates.setdefault(address, (priority, safe_label))
        if discover and candidates:
            directory = next((address for address in candidates
                              if product_url(address).path.rstrip("/").rsplit("/", 1)[-1].casefold()
                              in LOCATION_PATHS), None)
            if directory:
                pending[directory] = (-3, 0)
            selected = sorted(candidates, key=lambda address: candidates[address][0])[:MAX_LINK_CANDIDATES]
            started = monotonic()
            try:
                selection = discover(question, excerpt[:750], [
                    {"id": i, "label": candidates[address][1], "path": redact_reported_text(product_url(address).path)[:100]}
                    for i, address in enumerate(selected)
                ])
            except (ModelOutputInvalid, ModelUnavailable):
                selection = None
            network_deadline += min(monotonic() - started, MODEL_DISCOVERY_SECONDS)
            if isinstance(selection, dict) and selection.keys() == {"pageIds"} and isinstance(selection["pageIds"], list):
                for rank, page_id in enumerate(selection["pageIds"][:MAX_PAGES - 1]):
                    if type(page_id) is int and 0 <= page_id < len(selected):
                        address = selected[page_id]
                        if pending.get(address, (0, 0))[0] >= 0:
                            pending[address] = (-2, rank)
            discover = None
    return pages, list(footprint.values()), unavailable


def company_profile(url, question, extract=None, *, deadline=None, crawl=crawl_company, discover=None, page_limit=MAX_PAGES):
    from .navigation import public_prose
    from .smartrouter import ModelOutputInvalid, ModelUnavailable

    crawl_deadline = deadline - 14 if deadline is not None and extract else deadline
    pages, footprint, unavailable = crawl(url, question, deadline=crawl_deadline,
                                          **({"discover": discover} if discover else {}),
                                          **({"page_limit": page_limit} if page_limit != MAX_PAGES else {}))
    read_on = datetime.now(UTC).date().isoformat()
    facts = []
    failure = None
    proposals = []
    if pages and extract:
        try:
            result = extract([{"page": i, "text": page["text"]} for i, page in enumerate(pages)])
        except (ModelUnavailable, ModelOutputInvalid) as error:
            failure = getattr(error, "event", "model_output_rejected")
        else:
            rows = result.get("facts") if isinstance(result, dict) else None
            accepted = {}
            for i, row in enumerate(rows[:MAX_PROFILE_FACTS] if isinstance(rows, list) else ()):
                if not isinstance(row, dict) or row.keys() != {"kind", "page", "excerpt"}:
                    continue
                kind, page, excerpt = row["kind"], row["page"], row["excerpt"]
                if (kind in FACT_KINDS and type(page) is int and 0 <= page < len(pages)
                        and public_prose(excerpt, 350) and len(excerpt) >= 12 and excerpt in pages[page]["text"]):
                    if (kind == "data" and ECONOMIC_FOOTPRINT.search(excerpt)
                            or kind == "ai" and not AI_SIGNAL.search(excerpt)):
                        continue
                    if kind == "market" and ECONOMIC_FOOTPRINT.search(excerpt):
                        kind = "footprint"
                    if kind == "footprint" and not re.search(
                        r"\b(?:jurisdictions?|regions?|markets?|territor(?:y|ies)|countries|offices?|locations?|worldwide|GDP|FDI)\b",
                        excerpt, re.I,
                    ):
                        continue
                    fact = {"kind": kind, "text": excerpt, "url": pages[page]["url"]}
                    if fact not in facts:
                        facts.append(fact)
                    accepted[i] = fact
            proposals = company_scope_proposals(result, accepted)
    if not facts:
        description = next((page for page in pages if public_prose(page.get("description"), 350)), None)
        if description:
            facts.append({"kind": "overview", "text": description["description"], "url": description["url"]})
    for page in pages:
        if page["reportedFootprint"]:
            fact = {"kind": "footprint", "text": page["reportedFootprint"], "url": page["url"]}
            if not any(row["kind"] == "footprint" for row in facts):
                facts.append(fact)
            break
    return {
        "website": url, "readOn": read_on, "facts": facts,
        "pages": [{k: page[k] for k in ("url", "status")} for page in pages] + unavailable,
        "footprint": footprint, "profileWarning": failure, "scopeProposals": proposals,
    }


def company_scope_proposals(result, accepted):
    from .navigation import public_prose

    rows = result.get("scope") if isinstance(result, dict) else None
    proposals = []
    seen = set()
    for row in rows[:3] if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.keys() != {"market", "fact"} or type(row["fact"]) is not int:
            continue
        market = row["market"]
        fact = accepted.get(row["fact"])
        if (not public_prose(market, 60) or market.casefold() in seen or not market_code(market)
                or not fact or fact["kind"] != "ai" or len(fact["text"]) > 130
                or not re.search(r"(?<!\w)" + re.escape(market) + r"(?!\w)", fact["text"], re.I)):
            continue
        proposals.append({"market": market, "activity": fact["text"], "url": fact["url"]})
        seen.add(market.casefold())
    return proposals


def company_review(value):
    from .navigation import public_prose
    if (not isinstance(value, dict) or not {"markets", "corrections"} <= value.keys()
            or not value.keys() <= {"markets", "corrections", "screen_footprint"}
            or type(value.get("screen_footprint", False)) is not bool):
        raise ValueError("Provide the assessment scope and any corrections.")
    markets, corrections = value["markets"], value["corrections"]
    if not isinstance(markets, list) or len(markets) > 3 or not isinstance(corrections, str):
        raise ValueError("Choose up to three priority markets.")
    if corrections and not public_prose(corrections, 400):
        raise ValueError("Use plain business details without URLs or private information.")
    names = set()
    for market in markets:
        if not isinstance(market, dict) or market.keys() != {"name", "activity", "people", "decision"}:
            raise ValueError("Each market needs a name and optional assessment facts.")
        name = market["name"]
        if (not public_prose(name, 60) or name.casefold() in names
                or not all(isinstance(market[k], str) and (not market[k] or public_prose(market[k], 130))
                           for k in ("activity", "people", "decision"))):
            raise ValueError("Use distinct market names and short business details.")
        names.add(name.casefold())
    return value


def market_code(name):
    normalized = name.strip().casefold()
    if normalized in {"united states of america", "u.s.a."}:
        return "US"
    for code, (label, pattern) in JURISDICTIONS.items():
        if normalized in {code.casefold(), label.casefold()} or re.fullmatch(pattern, normalized, re.I):
            return code
    return None


def requested_company_screen(question):
    """Recognise a direct instruction such as 'Screen the EU, UK and US for AI rules'."""
    request = re.search(r"(?:^|[.!?]\s+)(?:please\s+)?screen\s+(.+?)(?:\s+for\s+|[.!?]?$)", question, re.I)
    if not request:
        return []
    names = [re.sub(r"^the\s+", "", name.strip(), flags=re.I)
             for name in re.split(r",\s*(?:and\s+)?|\s+and\s+", request[1])]
    codes = [market_code(name) for name in names]
    return list(dict.fromkeys(codes)) if 1 <= len(codes) <= 3 and all(code and code != "INTL" for code in codes) else []


INSURANCE_BROKER = re.compile(r"\binsurance\s+(?:and reinsurance\s+)?broker(?:s|age|ages)?\b", re.I)
INSURANCE_CHECKS = ("insurance_automated_decisions", "insurance_sensitive_data")


def uk_insurance_scope(profile, question, markets):
    return any(market_code(name) == "GB" for name in markets) and (
        bool(INSURANCE_BROKER.search(question))
        or any(row["kind"] in ("overview", "activity", "role", "sector")
               and INSURANCE_BROKER.search(row["text"]) for row in profile["facts"])
    )


def insurance_parts(goal, market, company_question):
    return [{"id": f"{goal}:{key}", "jurisdiction": "GB", "readingCheck": key,
             "question": READING_CHECKS[key]["query"],
             "companyQuestion": (company_question + " Distinguish meaningful human involvement in the original "
                                 "decision from a person's ability to ask for human intervention or contest a "
                                 "solely automated decision afterwards."
                                 if key == "insurance_automated_decisions" else company_question),
             "companyMarket": market}
            for key in INSURANCE_CHECKS]


def screen_company_footprint(profile, review, *, executive=False):
    """Look up conditional reading leads for the reported business footprint."""
    markets = {}
    names_to_check = [row["name"] for row in review["markets"]]
    if not review.get("requested_only"):
        names_to_check += profile.get("suggestedMarkets", []) + [row["name"] for row in profile.get("footprint", [])]
    for name in names_to_check:
        code = market_code(name)
        if code and code != "INTL":
            names = markets.setdefault(code, [])
            if name not in names:
                names.append(name)
    business = " ".join(fact["text"].casefold() for fact in profile["facts"]
                        if fact["kind"] in {"activity", "product", "overview", "sector"})
    themes = [theme for needles, theme in (
        (("payroll", "human resources", "recruitment"), "employment payroll and automated decisions"),
        (("financial", "fund", "accounting"), "financial services"),
        (("search", "advertising", "digital"), "online services and consumer protection"),
        (("artificial intelligence", "machine learning", "generative"), "AI transparency and risk management"),
    ) if any(needle in business for needle in needles)]
    topics = " ".join(themes) or "business services"
    reports_ai_models = any(
        fact["kind"] in {"activity", "product", "ai"} and re.search(
            r"\b(?:(?:our|own|develops?|offers?|provides?|builds?)\b[^.!?]{0,45}\b(?:AI|foundation) models?\b)",
            fact["text"], re.I,
        )
        for fact in profile["facts"]
    )
    parts, matrix = [], []
    preferred = [market_code(row["name"]) for row in review["markets"]]
    preferred += [market_code(name) for name in profile.get("suggestedMarkets", [])]
    order = list(dict.fromkeys([*preferred, "EU", "GB", "US", "SG", "JP", "CN", "AU", "IN", "AE", "SA", *markets]))
    for code in order:
        if code not in markets:
            continue
        names = markets[code]
        name = JURISDICTIONS[code][0]
        goal = "company:screen:" + code
        if code == "GB" and profile.get("decisionFocus") == "uk_insurance":
            checks = insurance_parts(
                goal, name, "For a UK insurance broker, what should the team check if AI affects quotes, "
                "eligibility or claims, or handles health information? Actual AI use is unknown.",
            )
            parts.extend(checks)
            matrix.append({"name": name, "market": code, "goalIds": [part["id"] for part in checks], "locations": names})
            continue
        if code == "EU" and executive and reports_ai_models:
            check = "general_purpose_model"
            parts.append({"id": goal, "jurisdiction": code, "readingCheck": check,
                          "question": READING_CHECKS[check]["query"],
                          "companyQuestion": ("The company website describes its own AI models. What should the team "
                                              "check if it supplies a general-purpose AI model on the EU market?"),
                          "companyMarket": name})
            matrix.append({"name": name, "market": code, "goalIds": [goal], "locations": names})
            continue
        starting_points = {
            "EU": "EU AI Act Article 4 AI literacy for staff and people operating AI systems",
            "GB": "Data Use and Access Act Section 80 significant automated decisions and safeguards",
            "US": "NIST AI Risk Management Framework GOVERN and MAP for organisational AI oversight",
        }
        query = (starting_points[code] if executive and code in starting_points
                 else f"AI governance data protection {topics} in {name}")
        parts.append({"id": goal, "jurisdiction": code, "question": query,
                      "companyQuestion": query, "companyMarket": name})
        matrix.append({"name": name, "market": code, "goalIds": [goal], "locations": names})
    return parts, matrix


def company_parts(review, question, *, insurance=False):
    primary, supplemental = [], []
    matrix = []
    for i, market in enumerate(review["markets"], 1):
        name = market["name"]
        code = market_code(name)
        activity = market["activity"]
        row = {"name": name, "market": code, "goalIds": []}
        matrix.append(row)
        if code is None or not activity or INACTIVE.search(activity):
            row["status"] = "outside_corpus" if code is None else "use_unknown"
            continue
        facts = ". ".join(value for value in (activity, market["people"], market["decision"]) if value)
        query = f"What AI rules should we check for {facts} in {name}?"
        if insurance and code == "GB" and re.search(r"\b(?:quotes?|quoting|pricing|eligibility|claims?|underwriting|health data|medical data)\b", facts, re.I):
            parts = insurance_parts(f"company:{i}", name, query)
        else:
            parts = research_parts({"jurisdictions": [code], "question": query})
        for j, part in enumerate(parts, 1):
            wrapped: ResearchPart = {**part, "id": part["id"] if part.get("readingCheck") in INSURANCE_CHECKS else f"company:{i}:{j}",
                                     "companyQuestion": part.get("companyQuestion", query), "companyMarket": name}
            row["goalIds"].append(wrapped["id"])
            (primary if j == 1 else supplemental).append(wrapped)
        if (len(parts) == 1 and code == "EU" and re.search(r"\b(?:personal data|employee data|payroll|customer data)\b", facts, re.I)):
            goal = f"company:{i}:privacy"
            row["goalIds"].append(goal)
            supplemental.append({"id": goal, "jurisdiction": code,
                "question": "GDPR data protection obligations for processing employee or customer personal data",
                "companyQuestion": query, "companyMarket": name})
    return primary + supplemental, matrix


def company_suggestions(profile, question, explicit=None):
    suggestions = []
    for code in explicit or resolve_jurisdictions({"question": question}):
        if code != "INTL":
            suggestions.append(next((loc["name"] for loc in profile["footprint"]
                                     if market_code(loc["name"]) == code and loc["name"].casefold() in question.casefold()),
                                    JURISDICTIONS[code][0]))
    return suggestions[:3]
