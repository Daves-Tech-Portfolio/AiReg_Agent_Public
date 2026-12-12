"""Bounded jurisdiction routing and validation for historical expanded evidence."""

from datetime import date
import os
import re
from typing import NotRequired, TypedDict
from urllib.parse import parse_qsl, urlsplit

from .evidence import MalformedEvidence
from .planning import MAX_TOOL_CALLS, research_date
from .source_notices import source_reuse

JURISDICTIONS = {
    "EU": ("European Union", r"eu|european union|eu ai act|(?<!uk )gdpr|dsa|nis2|dora|ccd2|eecc|consumer rights directive|cyber resilience act|"
           r"austria|belgium|bulgaria|croatia|cyprus|czechia|czech republic|denmark|estonia|finland|france|"
           r"germany|greece|hungary|ireland|italy|latvia|lithuania|luxembourg|malta|netherlands|poland|"
           r"portugal|romania|slovakia|slovenia|spain|sweden"),
    "US": ("United States", r"u\.?s\.?a?\.?|united states|coppa|fcra|ecoa|title vii|nist|ftc act"),
    "GB": ("United Kingdom", r"u\.?k\.?|united kingdom|great britain|british|data use and access act"),
    "SG": ("Singapore", r"singapore|singaporean"),
    "INTL": ("Council of Europe", r"council of europe|framework convention on artificial intelligence"),
    "CN": ("China", r"china|chinese"),
    "JP": ("Japan", r"japan|japanese|appi"),
    "AE": ("United Arab Emirates", r"u\.?a\.?e\.?|united arab emirates|dubai|emirati"),
    "AU": ("Australia", r"australia|australian|oaic"),
    "SA": ("Saudi Arabia", r"saudi arabia|saudi"),
    "IN": ("India", r"india|indian|dpdp"),
}
SOURCE_HOSTS = {
    "EU": {"eur-lex.europa.eu", "publications.europa.eu"},
    "US": {"www.govinfo.gov", "www.ecfr.gov", "doi.org", "nvlpubs.nist.gov", "www.nist.gov"},
    "GB": {"www.legislation.gov.uk", "legislation.gov.uk"},
    "SG": {"sso.agc.gov.sg"},
    "INTL": {"rm.coe.int", "www.coe.int", "coe.int"},
    "CN": {"www.cac.gov.cn", "cac.gov.cn", "flk.npc.gov.cn"},
    "JP": {"www.ppc.go.jp", "ppc.go.jp", "laws.e-gov.go.jp"},
    "AE": {"uaelegislation.gov.ae"},
    "AU": {"www.oaic.gov.au", "oaic.gov.au", "www.legislation.gov.au"},
    "SA": {"dgp.sdaia.gov.sa", "sdaia.gov.sa"},
    "IN": {"www.meity.gov.in", "meity.gov.in"},
}
AUTHORITIES = frozenset({
    "regulation", "directive", "statute", "treaty", "administrative_measures",
    "statute_translation", "regulator_guidance", "voluntary_framework",
})
MAX_MARKETS = 3
RELEASE_ID = re.compile(r"[a-f0-9]{64}")
SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
LOCATOR_ID = re.compile(r"(?:art|sec)_[1-9][0-9]{0,3}[A-Z]?")
SINGAPORE_REUSE = {
    "reuseNotice": ("Singapore legislation is subject to copyright of the Singapore Government and is reproduced "
                    "with the permission of AGC. Check Singapore Statutes Online for the latest version."),
    "reuseTermsUrl": "https://sso.agc.gov.sg/Terms-of-Use",
    "latestSourceUrl": "https://sso.agc.gov.sg/Act/PDPA2012",
}
LINK_ONLY_SOURCES = {"in-dpdp-act-2023-enacted": "IN", "sa-pdpl-m19-m148-ar": "SA"}
OFFICIAL_LINK_ONLY = "official_link_only"
OFFICIAL_LINK_NOTICE = "Open the official source to read the full text."
MARKET_MATCH = {
    code: re.compile(r"(?<![\w])(?:" + aliases + r")(?![\w])", re.I if code != "US" else 0)
    for code, (_, aliases) in JURISDICTIONS.items()
}
# The English pronoun "us" is not a market reference. Named instruments and the
# full country name are case-insensitive. Abbreviations require uppercase forms.
MARKET_MATCH["US"] = re.compile(
    r"(?<!\w)(?:U\.?S\.?A?\.?|(?i:united states|coppa|fcra|ecoa|title vii|nist|ftc act))(?!\w)"
)
OUTSIDE_CATALOGUE = re.compile(
    r"\b(?:Canada|Brazil|Mexico|South Korea|New Zealand|South Africa|Russia|Malaysia|Indonesia|"
    r"Vietnam|Thailand|Nigeria|Kenya|Switzerland|Norway|Taiwan|Hong Kong)\b", re.I
)
COMPARISON = re.compile(r"^\s*(?:please\s+)?(?:compare|contrast)\b", re.I)
COMPARISON_SPLIT = re.compile(r"\s+(?:with|versus|vs\.?)\s+", re.I)
REQUEST_WORDS = (
    r"what|when|which|who|where|how|does|do|is|are|can|check|review|find|explain|show|"
    r"identify|outline|describe|summari[sz]e|locate|list|distinguish|verify|separate|trace|"
    r"give|detail|provide|set\s+out|look\s+up"
)
ORDER_WORDS = r"first|second|next|finally|separately|also"
INDEPENDENT_SPLIT = re.compile(
    rf"\s*[;?]\s*|\.(?=\s+(?:{REQUEST_WORDS}|{ORDER_WORDS})\b)\s+|"
    rf"\s+(?:and\s+then|then)\s+|,?\s+and\s+(?=(?:{REQUEST_WORDS}|{ORDER_WORDS})\b)", re.I,
)
INDEPENDENT_REQUEST = re.compile(
    rf"(?:^|[,—:]\s*)(?:please\s+)?(?:(?:{ORDER_WORDS})\b[\s,]+)?(?:{REQUEST_WORDS})\b", re.I,
)
WORD_CONJUNCTION = re.compile(r"\s+and\s+", re.I)
SHARED_INTRO = re.compile(r"^((?:under|for|in|given|as of|as at)\b[^,:;?.]{1,160}[,:])\s+(.+)$", re.I)
SHARED_TRAILER = re.compile(r"\s+(under\s+[^;?]+)[?]?$", re.I)
ABSENCE_INSTRUCTION = re.compile(
    r"^(?:(?:and|then|also)\s+)?if\s+(?:any|either|one|the (?:first|second|other)|it)\b"
    r"[^;?]{0,100}\b(?:missing|absent|unavailable|not (?:covered|indexed|available|found))\b"
    r"[^;?]{0,60}\b(?:say|state|show|note|tell|flag|indicate)\b", re.I,
)
ABSENCE_TRAILER = re.compile(r"(?:[,;.]\s*|\s+and\s+)(if\s+.+)$", re.I)
LOCATOR = re.compile(r"(?:\b(?:art(?:icle)?\.?|sec(?:tion)?\.?)\s+|§\s*)\d", re.I)
INSTRUMENT = re.compile(
    r"\b(?:ai act|artificial intelligence act|gdpr|general data protection regulation|"
    r"dsa|digital services act|data act|nis2|cyber resilience act|product liability directive|"
    r"coppa|fcra|ecoa|title vii|fair credit reporting act|equal credit opportunity act|"
    r"ftc act|federal trade commission act|children.s online privacy protection act|"
    r"data protection act(?: 2018)?|data use and access act|pdpa|pdpl|dpdp|appi|"
    r"digital personal data protection act|personal data protection (?:law|act)|"
    r"interim measures|framework convention|privacy principles|ai rmf|ai risk management framework)\b", re.I,
)
NAMED_TITLE = re.compile(
    r"\b((?!(?:Under|Compare|Contrast|Check|Explain|For|First|Second|The|A|Review|"
    r"Find|Identify|List|Describe|Summarize|Locate|Read|What|Give|Assess|Which)\b)"
    r"[A-Z][A-Za-z’'-]+(?:\s+(?:[A-Z][A-Za-z’'-]+|of|and|the|for)){0,6}"
    r"\s+(?:Act|Directive|Regulation|Code|Convention|Framework))(?:\s+(\d{4}))?\b",
)
LEGAL_TOPIC = re.compile(
    r"\b(?:notices?|disclosures?|consent|(?:time|dead)lines?|assessments?|safeguards?|restrictions?|"
    r"rights?|prohibitions?|duties|obligations?|retention|deletion|reports?|reviews?)\b", re.I,
)
ACTOR_RIGHT = re.compile(
    r"^\s*(?:(?:the|a|an|our|their|your)\s+)?(?P<actor>[A-Za-z-]+)(?:[’']s|s[’'])?\s+"
    r"(?:[\w-]+\s+){0,3}"
    r"(?:rights?|duties|obligations?|notices?|disclosures?|safeguards?|protections?)\b", re.I,
)
CURRENT_LAW = re.compile(
    r"\b(?:current (?:legally )?"
    r"(?:(?:legal|regulatory|statutory|EU|UK|US|AI|artificial intelligence|data protection|privacy) ){0,2}"
    r"(?:law|legislation|regulations?|rules|duties|requirements|obligations)|"
    r"(?:currently|presently) (?:in force|legally binding|binding|effective|applicable|appl(?:y|ies))|"
    r"today[’']s(?: (?:currently|legally|binding|consolidated)){0,3} "
    r"(?:law|legislation|regulations?|rules|duties|requirements|obligations|text|version)|"
    r"(?:in force|in effect|appl(?:y|ies)|binding) (?:today|now)|as of today|right now|"
    r"(?:law|rules|legislation|regulations) as (?:it|they) stand(?:s)?(?: today| now)?|"
    r"(?:latest|most recent) (?:(?:legally|binding|consolidated|official) )*"
    r"(?:law|legislation|regulations?|rules|requirements|"
    r"version|text|amendments?))\b", re.I,
)
RESEARCH_INTENT = re.compile(
    r"\b(?:regulat\w+|compliance|compl(?:y|ies)|legal|law|laws|legislation|statutory|"
    r"rules?|obligations?|requirements?|restrictions?|guidance|standards?|frameworks?|"
    r"rights?|duties|risk management|conformity|licens\w+|authoris\w+|authoriz\w+|"
    r"governance|litera(?:cy|te)|train(?:ing)?\s+(?:staff|employees)|provider|deployer)\b", re.I,
)
READING = {
    "research_focus_required": "What rules or guidance would you like help checking?",
    "question_required": "Enter a question about the rules for your use of AI.",
    "jurisdiction_required": "Which countries or regions should we check?",
    "jurisdiction_limit": "Choose up to three countries or regions for this search.",
    "question_part_limit": f"Ask up to {MAX_TOOL_CALLS} separate questions at a time.",
    "unsupported_jurisdiction": "We don’t have official sources for that country or region yet.",
    "date_required": "What date should we check the rules for?",
    "current_law_unverified": "Our sources show the rules as they were on specific dates. Check the latest version with the official publisher.",
}
EVIDENCE_GAPS = {
    "unsupported_jurisdiction": "We don’t have official sources for this country or region yet.",
    "no_eligible_sources": "We didn’t find a matching source for the country and date you selected.",
    "instrument_outside_scope": "We don’t have a source for the rule you named.",
    "instrument_required": "Which law or guidance contains the section you want to check?",
    "instrument_coverage_missing": "We didn’t find passages for every rule you named.",
    "locator_not_indexed": "We didn’t find the section you asked about in our sources.",
    "insufficient_coverage": "We didn’t find an official source that answers this part of your question.",
    "evidence_unavailable": "We couldn’t check the official sources right now. Try again shortly.",
    "tool_budget_exhausted": "This check was skipped because the brief reached its search limit. You can ask about it separately.",
    "source_update_pending_review": "We’re checking an update to this source. Use the official website to see the latest version.",
    "source_withdrawn": "This version of the rules had been withdrawn by the date you selected.",
}


def expanded_scenario(scenario):
    return scenario.get("corpus") == "expanded"


def expanded_enabled(env=None):
    env = os.environ if env is None else env
    return (env.get("AIREG_AGENT_ENABLE_EXPANDED_CORPUS") == "1"
            and env.get("AIREG_AGENT_ENABLE_INDEX") == "1"
            and bool(env.get("AIREG_AGENT_INDEX_SEARCH_TOKEN")))


def resolve_jurisdictions(scenario):
    explicit = scenario.get("jurisdictions")
    if explicit:
        return list(explicit)
    if explicit := scenario.get("jurisdiction"):
        return [explicit]
    text = " ".join((scenario.get("question", ""), scenario.get("facts", {}).get("operation_location", "")))
    matches = []
    for code, pattern in MARKET_MATCH.items():
        if match := pattern.search(text):
            matches.append((match.start(), code))
    return [code for _, code in sorted(matches)]


def unserved_markets(scenario):
    text = " ".join((scenario.get("question", ""), scenario.get("facts", {}).get("operation_location", "")))
    return list(dict.fromkeys(match.group().title() for match in OUTSIDE_CATALOGUE.finditer(text)))


def market_keywords(question, jurisdiction):
    """Separate explicit two-market comparisons and retain shared-topic prompts."""
    parts = COMPARISON_SPLIT.split(question) if COMPARISON.match(question) else []
    if len(parts) == 2:
        first, second = [resolve_jurisdictions({"question": text}) for text in parts]
        if len(first) == len(second) == 1 and first != second:
            for text, market in zip(parts, (first[0], second[0]), strict=True):
                if market == jurisdiction:
                    return text
    return question


class ResearchPart(TypedDict):
    id: str
    jurisdiction: str
    question: str
    namedInstrument: NotRequired[str]
    readingCheck: NotRequired[str]
    companyQuestion: NotRequired[str]
    companyMarket: NotRequired[str]


READING_CHECKS = {
    "general_purpose_model": {
        "query": "EU AI Act Article 53 obligations for providers of general-purpose AI models",
        "sources": ("eu-ai-act-02024r1689-20260727-en", "eu-ai-act-32024r1689-oj-en"),
        "provision": "art_53",
        "title": "Supplying general-purpose AI models",
        "lead": ("If the company supplies a general-purpose AI model on the EU market, check the duties "
                 "for technical documentation, information for other developers and copyright policy."),
    },
    "recruitment": {
        "query": "EU AI Act Annex III recruitment and selection of people, analysing and filtering job applications",
        "sources": ("eu-ai-act-02024r1689-20260727-en", "eu-ai-act-32024r1689-oj-en"),
        "provision": "anx_III",
        "title": "AI in recruitment",
        "lead": ("The EU AI Act lists AI used to filter job applications as a high-risk recruitment use case. "
                 "Start by checking what role the tool plays in screening or selecting applicants."),
    },
    "automated_hiring": {
        "query": "GDPR Article 22 solely automated decisions about job applicants",
        "sources": ("eu-gdpr-32016r0679-oj-en",),
        "provision": "art_22",
        "title": "Automated decisions about applicants",
        "lead": ("Check GDPR Article 22 if the tool can reject applicants through a solely automated decision "
                 "with a legal or similarly significant effect."),
        "followUp": "Does a person meaningfully review and have the power to change a rejection before it takes effect?",
    },
    "works_council": {
        "query": "Works Constitution Act Germany works council involvement in AI-assisted recruitment selection guidelines",
        "instrument": "Works Constitution Act",
        "title": "German works-council rules",
        "gap": ("We couldn't verify German works-council rules in the searchable sources. "
                "Check the German Works Constitution Act separately if a works council is involved."),
    },
    "finance_perimeter": {
        "query": "Financial Services and Markets Act 2000 Section 19 regulated activities authorisation",
        "sources": ("uk-fsma-s19-20261210",),
        "provision": "sec_19",
        "title": "Financial services authorisation",
        "lead": ("Start with what the app does. Does it track spending, recommend financial products, or help users buy them? "
                 "If it recommends or arranges products, check whether that activity needs authorisation."),
        "followUp": "Does the app only track spending, or does it also recommend products, arrange them or make decisions about customers?",
    },
    "insurance_automated_decisions": {
        "query": "Data Use and Access Act 2025 Section 80 significant automated decisions and safeguards",
        "sources": ("uk-duaa-2025-enacted",),
        "provision": "sec_80",
        "title": "Human review of customer decisions",
        "lead": ("If AI can affect who gets a quote, the terms they receive or how a claim is handled, "
                 "check whether a person can review and change the outcome. The automated-decision safeguards "
                 "are worth checking where significant decisions are made without meaningful human involvement."),
        "followUp": "Does AI influence quotes, eligibility or claims, and who can change the outcome?",
    },
    "insurance_sensitive_data": {
        "query": "Data Protection Act 2018 Section 10 special categories of personal data health data",
        "sources": ("uk-dpa-2018-enacted",),
        "provision": "sec_10",
        "title": "Health and other sensitive customer data",
        "lead": ("If the workflow uses health information or other special-category data, check what data the AI "
                 "actually sees and which conditions permit its use."),
    },
    "finance_automated_decisions": {
        "query": "Data Use and Access Act Section 80 significant automated decisions about customers",
        "sources": ("uk-duaa-2025-enacted",),
        "provision": "sec_80",
        "title": "Automated decisions about customers",
        "lead": ("Read the UK automated-decision rules if the app makes significant decisions about a person "
                 "without meaningful human involvement. Check separately how the app handles personal data."),
    },
}


def unfamiliar_instrument(question):
    matches = {match.group() for match in NAMED_TITLE.finditer(question) if not INSTRUMENT.search(match.group())}
    return next(iter(matches)) if len(matches) == 1 and not INSTRUMENT.search(question) else None


def names_official_instrument(title, name):
    title_words = " ".join(re.findall(r"\w+", title.casefold()))
    name_words = " ".join(re.findall(r"\w+", name.casefold()))
    return f" {name_words} " in f" {title_words} "


def named_obligation(text):
    instrument = INSTRUMENT.search(text) or NAMED_TITLE.search(text)
    if not instrument:
        return False
    outside = text[:instrument.start()] + " " + text[instrument.end():]
    return bool(LOCATOR.search(outside) or LEGAL_TOPIC.search(outside))


def rights_actor(text):
    request = INDEPENDENT_REQUEST.match(text)
    actor = ACTOR_RIGHT.match(text[request.end():] if request else text)
    return actor["actor"].casefold() if actor else None


def make_part(goal, market, question):
    title = unfamiliar_instrument(question)
    return {"id": goal, "jurisdiction": market, "question": question,
            **({"namedInstrument": title} if title else {})}


def compound_parts(scenario, scopes):
    """Split only clauses with independent wording and a clear market assignment."""
    question = scenario.get("question", "")
    shared, body = "", question
    if intro := SHARED_INTRO.match(question):
        shared, body = intro.groups()
    if (trailer := ABSENCE_TRAILER.search(body)) and ABSENCE_INSTRUCTION.search(trailer[1]):
        body = body[:trailer.start()]
    clauses = [text.strip() for text in INDEPENDENT_SPLIT.split(body) if text.strip()]
    if len(clauses) > 1 and ABSENCE_INSTRUCTION.search(clauses[-1]):
        clauses.pop()
    if len(clauses) > 1 and not all(INDEPENDENT_REQUEST.search(text) or named_obligation(text) or
                                    (shared and INSTRUMENT.search(shared) and LEGAL_TOPIC.search(text))
                                    for text in clauses):
        return []
    if len(clauses) == 1 and COMPARISON.match(body):
        clauses = COMPARISON_SPLIT.split(body)
    if len(clauses) == 1:
        anchored = WORD_CONJUNCTION.split(clauses[0])
        if len(anchored) > 1 and all(named_obligation(text) for text in anchored):
            clauses = anchored
        elif len(anchored) == 2:
            first_actor, second_actor = map(rights_actor, anchored)
            same_actor = first_actor and first_actor == second_actor
            if same_actor and shared and INSTRUMENT.search(shared):
                clauses = anchored
            elif same_actor and (trailer := SHARED_TRAILER.search(anchored[1])):
                restriction = trailer[1]
                if not INSTRUMENT.search(anchored[0]) and INSTRUMENT.search(restriction):
                    clauses = [anchored[0] + " " + restriction, anchored[1]]
    if len(clauses) < 2:
        return []
    shared_markets = resolve_jurisdictions({"question": shared})
    scoped = []
    for clause in clauses:
        named = resolve_jurisdictions({"question": clause})
        market = named[0] if len(named) == 1 else scopes[0] if not named and len(scopes) == 1 else None
        if (market not in scopes or unserved_markets({"question": clause})
                or (shared_markets and shared_markets != [market])
                or (LOCATOR.search(clause) and not scenario.get("source_id")
                    and not INSTRUMENT.search(clause) and not NAMED_TITLE.search(clause)
                    and not INSTRUMENT.search(shared))):
            return []
        if shared and INSTRUMENT.search(shared) and (instrument := INSTRUMENT.search(clause)):
            if not names_official_instrument(shared, instrument.group()):
                return []
        if shared and INSTRUMENT.search(shared) and unfamiliar_instrument(clause):
            return []
        if shared:
            clause = shared + " " + clause
        scoped.append((market, clause))
    if set(scopes) != {market for market, _ in scoped}:
        return []
    counts = {market: sum(part_market == market for part_market, _ in scoped) for market in scopes}
    offsets = dict.fromkeys(scopes, 0)
    parts = []
    for market, clause in scoped:
        offsets[market] += 1
        goal = market if counts[market] == 1 else f"{market}:{offsets[market]}"
        parts.append(make_part(goal, market, clause))
    return parts


def research_parts(scenario) -> list[ResearchPart]:
    scopes = resolve_jurisdictions(scenario)
    compound = compound_parts(scenario, scopes)
    if compound:
        return compound
    question = scenario["question"]
    checks = ()
    if not (scenario.get("source_id") or scenario.get("authority") or LOCATOR.search(question)):
        names_ai_act = bool(re.search(r"\b(?:AI Act|Artificial Intelligence Act)\b", question, re.I))
        names_gdpr = bool(re.search(r"\b(?:GDPR|General Data Protection Regulation)\b", question, re.I))
        if (scopes == ["EU"] and re.search(r"\b(?:job applications?|job applicants?|cv screening|recruitment)\b", question, re.I)
                and names_ai_act == names_gdpr and not unfamiliar_instrument(question)):
            checks = ("recruitment", "automated_hiring")
            if re.search(r"\b(?:Germany|German)\b", question, re.I):
                checks += ("works_council",)
        elif (scopes == ["GB"] and re.search(r"\b(?:spending|budgeting|budget app|personal finance app)\b", question, re.I)
              and not INSTRUMENT.search(question) and not unfamiliar_instrument(question)):
            checks = ("finance_perimeter", "finance_automated_decisions")
    if checks:
        return [{
            "id": f"{scopes[0]}:{number}", "jurisdiction": scopes[0], "readingCheck": key,
            "question": READING_CHECKS[key]["query"],
            **({"namedInstrument": instrument} if (instrument := READING_CHECKS[key].get("instrument")) else {}),
        } for number, key in enumerate(checks, 1)]
    return [
        make_part(market, market, market_keywords(scenario["question"], market))
        for market in scopes
    ]


def research_part(state, goal) -> ResearchPart:
    if part := state.get("research_parts", {}).get(goal):
        return part
    # Expanded v1 checkpoints never had multiple part IDs within a market.
    return {"id": goal, "jurisdiction": goal,
            "question": market_keywords(state["scenario"].get("question", ""), goal)}


def scope_issue(scenario):
    if not scenario.get("question", "").strip():
        return "question_required"
    question = scenario["question"]
    if CURRENT_LAW.search(question):
        return "current_law_unverified"
    if not any(pattern.search(question) for pattern in (RESEARCH_INTENT, INSTRUMENT, LEGAL_TOPIC, NAMED_TITLE, LOCATOR)):
        return "research_focus_required"
    scopes = resolve_jurisdictions(scenario)
    if not scopes:
        return "unsupported_jurisdiction" if unserved_markets(scenario) else "jurisdiction_required"
    if len(scopes) > MAX_MARKETS:
        return "jurisdiction_limit"
    if len(compound_parts(scenario, scopes)) > MAX_TOOL_CALLS:
        return "question_part_limit"
    if not research_date(scenario):
        return "date_required"
    return None


def goal_label(goal):
    return f"Review captured official sources for {JURISDICTIONS[goal][0]}."


def official_link_only(row):
    return row.get("sourceId") in LINK_ONLY_SOURCES


def official_link_citation(row):
    return {**{key: value for key, value in row.items() if key not in ("text", "quote")},
            "delivery": OFFICIAL_LINK_ONLY, "quoteNotice": OFFICIAL_LINK_NOTICE}


def scope_view(scenario, pin=None):
    jurisdictions = resolve_jurisdictions(scenario)
    return {
        "question": scenario.get("question"),
        "jurisdictions": jurisdictions,
        "unservedMarkets": unserved_markets(scenario),
        "jurisdiction": jurisdictions[0] if len(jurisdictions) == 1 else None,
        "requestedAsOf": research_date(scenario),
        "dateBasis": ("explicit_as_of" if scenario.get("as_of") else
                      "reported_deployment_date" if research_date(scenario) else "date_required"),
        "resolvedIndexVersion": pin[0] if pin else None,
        "indexGeneration": pin[1] if pin else None,
        "retrievalMode": scenario.get("retrieval_mode"),
        "corpus": "expanded",
        "historicalEvidenceOnly": True,
    }


def validate_scope(scenario):
    scopes = scenario.get("jurisdictions", [])
    if (not isinstance(scopes, list) or len(scopes) > MAX_MARKETS
            or any(not isinstance(scope, str) or scope not in JURISDICTIONS for scope in scopes)
            or len(scopes) != len(set(scopes))
            or ("jurisdiction" in scenario and scenario["jurisdiction"] not in JURISDICTIONS)
            or ("jurisdiction" in scenario and scopes and scenario["jurisdiction"] not in scopes)):
        raise ValueError("Invalid expanded jurisdictions.")
    if "index_version" in scenario or "research_goals" in scenario:
        raise ValueError("Expanded runs resolve only the active release and use jurisdiction goals.")
    authority = scenario.get("authority")
    if authority is not None and (not isinstance(authority, str) or authority not in AUTHORITIES):
        raise ValueError("Invalid source authority.")
    source = scenario.get("source_id")
    if source is not None and (not isinstance(source, str) or not SOURCE_ID.fullmatch(source)):
        raise ValueError("Invalid source identifier.")


def source_url(value, jurisdiction):
    try:
        url = urlsplit(value)
        if (url.scheme != "https" or url.hostname not in SOURCE_HOSTS[jurisdiction]
                or url.username is not None or url.port is not None or url.netloc != url.hostname
                or not url.path.startswith("/") or path_is_invalid(url.hostname, url.path)):
            raise ValueError
        if url.hostname == "flk.npc.gov.cn":
            if not re.fullmatch(r"id=[a-f0-9]{32}", url.query):
                raise ValueError
        elif url.query:
            params = parse_qsl(url.query, strict_parsing=True)
            if (url.hostname != "sso.agc.gov.sg" or not 1 <= len(params) <= 2
                    or len(set(key for key, _ in params)) != len(params)
                    or any(not (key == "ValidDate" and re.fullmatch(r"[0-9]{8}", value)
                                or key == "ViewType" and value == "Pdf") for key, value in params)):
                raise ValueError
    except (KeyError, ValueError):
        raise MalformedEvidence from None
    return value


def path_is_invalid(host, path):
    if host == "flk.npc.gov.cn":
        return path != "/detail"
    if host == "www.ecfr.gov":
        return not re.fullmatch(r"/on/\d{4}-\d{2}-\d{2}/title-\d+/section-\d+\.\d+[a-z]?", path)
    if host == "laws.e-gov.go.jp":
        return not re.fullmatch(r"/law/(\d{3}AC\d{10})/\1_\d{8}_(?:\d{3}AC\d{10}|0{15})", path)
    if host == "www.legislation.gov.au":
        return not re.fullmatch(r"/(?:C\d{4}A\d{5}/\d{4}-\d{2}-\d{2}|F\d{4}L\d{5}/asmade)/text", path)
    if host == "eur-lex.europa.eu":
        return not path.startswith("/eli/")
    if host == "publications.europa.eu":
        return not path.startswith("/resource/")
    if host == "doi.org":
        return not path.startswith("/10.6028/NIST.")
    return False


def bounded_text(row, field, size):
    value = row.get(field)
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > size:
        raise MalformedEvidence
    return value


def parse_evidence(payload, jurisdiction, as_of, *, pin=None, source_id=None, authority=None):
    """Validate metadata even for empty reads, which also participate in release pinning."""
    if not isinstance(payload, dict) or payload.get("contract") != "index.evidence.v1":
        raise MalformedEvidence
    release = payload.get("releaseId")
    generation = payload.get("expandedGeneration")
    if not isinstance(release, str) or not RELEASE_ID.fullmatch(release) or type(generation) is not int or generation < 1:
        raise MalformedEvidence
    if pin is not None and tuple(pin) != (release, generation):
        raise MalformedEvidence
    fresh = payload.get("freshness")
    rows = payload.get("evidence")
    status = payload.get("status")
    if (payload.get("historicalEvidenceOnly") is not True or not isinstance(fresh, dict)
            or fresh.get("asOf") != as_of or fresh.get("currentLawUsable") is not False
            or not isinstance(rows, list) or len(rows) > 5 or status not in {"ok", "no_evidence"}
            or bool(rows) != (status == "ok") or fresh.get("state") not in {"historical", "out_of_scope"}
            or (rows and (fresh["state"] != "historical" or fresh.get("reason") != "historical_edition_only"))):
        raise MalformedEvidence
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise MalformedEvidence
        validated = {key: bounded_text(row, key, size) for key, size in (
            ("provision", 300), ("version", 100), ("sourceId", 100), ("title", 350),
            ("url", 450), ("edition", 350), ("snapshotDate", 10),
            ("authority", 40),
        )}
        identity = validated["sourceId"]
        if (not SOURCE_ID.fullmatch(identity) or validated["version"] != identity
                or row.get("indexVersion") != release or type(row.get("indexGeneration")) is not int
                or row["indexGeneration"] != generation or row.get("jurisdiction") != jurisdiction
                or validated["authority"] not in AUTHORITIES
                or (source_id is not None and identity != source_id)
                or (authority is not None and validated["authority"] != authority)):
            raise MalformedEvidence
        if official_link_only(validated):
            if (jurisdiction != LINK_ONLY_SOURCES[identity] or validated["authority"] != "statute"
                    or (row.get("delivery") != OFFICIAL_LINK_ONLY
                        and ("delivery" in row or not isinstance(row.get("text"), str)))):
                raise MalformedEvidence
            validated["delivery"] = OFFICIAL_LINK_ONLY
        else:
            if "delivery" in row:
                raise MalformedEvidence
            validated["text"] = bounded_text(row, "text", 8000)
        try:
            if (date.fromisoformat(validated["snapshotDate"]).isoformat() != validated["snapshotDate"]
                    or validated["snapshotDate"] > as_of):
                raise ValueError
        except ValueError:
            raise MalformedEvidence from None
        source_url(validated["url"], jurisdiction)
        validated.update(source_reuse(identity))
        for key in ("language", "translationStatus", "region"):
            if row.get(key) is not None:
                validated[key] = bounded_text(row, key, 100)
        if entity := row.get("entity"):
            if not isinstance(entity, dict):
                raise MalformedEvidence
            entity_id = bounded_text(entity, "id", 100)
            if not SOURCE_ID.fullmatch(entity_id):
                raise MalformedEvidence
            validated["entity"] = {"id": entity_id, "name": bounded_text(entity, "name", 300)}
        if identity == "sg-pdpa-2012-2026-10-16":
            if any(row.get(key) != value for key, value in SINGAPORE_REUSE.items()):
                raise MalformedEvidence
            validated.update(SINGAPORE_REUSE)
        result.append({**validated, "indexVersion": release, "indexGeneration": generation,
                       "jurisdiction": jurisdiction, "sourceTitle": validated["title"]})
    expected = payload.get("requestedInstruments", [])
    if (not isinstance(expected, list) or len(expected) > 24 or any(
            not isinstance(group, list) or not 1 <= len(group) <= 24
            or any(not isinstance(key, str) or not SOURCE_ID.fullmatch(key) for key in group) for group in expected)):
        raise MalformedEvidence
    return result, (release, generation), expected


def parse_locator_scope(payload):
    scope = {field: payload.get(field, []) for field in ("requestedLocators", "missingLocators")}
    for locators in scope.values():
        if (not isinstance(locators, list) or len(locators) > 10
                or any(not isinstance(locator, str) or not LOCATOR_ID.fullmatch(locator) for locator in locators)
                or len(set(locators)) != len(locators)):
            raise MalformedEvidence
    if not set(scope["missingLocators"]) <= set(scope["requestedLocators"]):
        raise MalformedEvidence
    return scope
