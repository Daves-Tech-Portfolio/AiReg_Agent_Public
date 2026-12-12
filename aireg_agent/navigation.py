"""Scenario commentary with server-owned source and reading-lead metadata."""

import re

from .expanded import (
    EVIDENCE_GAPS, JURISDICTIONS, OFFICIAL_LINK_NOTICE, READING, READING_CHECKS, expanded_scenario,
    official_link_citation, official_link_only, research_part, resolve_jurisdictions, unserved_markets,
)
from .planning import (
    EXACT_PROVISIONS, FOLLOW_UP_ACTIONS, ROLE_PROVISIONS, scenario_follow_up,
    unsupported_article_113,
)

COLLABORATIVE_MODES = ("collaborative", "collaborative_model")
PROMPT_VERSION = "agent.navigation.prompt.v9"
HISTORICAL_PROMPT_VERSION = "agent.navigation.historical.v14"
SUMMARY_KEY = "$summary"
MAX_REASONING_WORDS = 300
MAX_REASONING_PARAGRAPHS = 5
NAVIGATION_CONTRACT = "agent.navigation.v1"
FRESHNESS_STOPS = {
    "source_update_pending_review", "source_freshness_stale", "source_freshness_unverified", "source_withdrawn",
}
OFFICIAL_ACT = "https://eur-lex.europa.eu/eli/reg/2024/1689/oj/eng"
FACT_KEYS = ("system_purpose", "deployment_context", "affected_people", "operation_location", "deployment_date")
RELEVANCE = {
    "literacy": "This passage is a starting point for reviewing AI literacy measures for the people who operate or use the system on the organisation’s behalf.",
    "application": "This passage helps check the timetable for Chapters I and II for the edition cited.",
    "general_application": "This passage provides the general application date for the edition cited. Check any provision-specific date separately.",
    "entry_into_force": "This passage helps distinguish entry into force from the date a specific provision starts to apply.",
    "role_scope": "Read the two definitions together when checking who supplies the system and who uses it under their authority.",
}
LIMITS = (
    "Use this brief to find the rules and the questions you need to check. "
    "Get legal advice before relying on it to decide whether your system is ready to launch."
)
LINK = re.compile(r"(?i)\b(?:https?\s*:|www\.|mailto:)|[<>]|\]\(")
ARTICLE_REFERENCE = re.compile(
    r"(?i)\b(?:arts?\.|articles?)\s*(\d+[a-z]?)(?:\s*,?\s*(?:(?:point|paragraph|letter)\s+)?\(\s*([a-z0-9]+)\s*\))?"
)
SECTOR_SECTION_REFERENCE = re.compile(
    r"(?i)\b(?:sections?|regulations?|paragraphs?)\s+(\d+[a-z]?)(?![\w./-])"
    r"(?:\s*\(\s*([a-z0-9]+)\s*\))?"
)
ANNEX_REFERENCE = re.compile(r"(?i)\bannex\s+([ivxlcdm]+|\d+)(?![\w/-])")
CFR_REFERENCE = re.compile(r"(?i)\b(\d+)\s+CFR\s*§?\s*(\d+)\.(\d+[a-z]?)\b")
ROLE_WORD = re.compile(r"(?i)\b(providers?|deployers?)\b")
ASSURANCE = re.compile(
    r"(?i)\b(?:fully compliant|definitely compliant|guaranteed|safe to (?:launch|deploy)|"
    r"must ensure|(?:is|are) required to ensure|no (?:legal review|legal advice|lawyer|counsel) (?:is )?(?:needed|required))\b"
)
HISTORICAL_DETERMINATION = re.compile(
    r"(?i)\b(?:current(?:ly)?|as of today|in force|must|shall|legally (?:required|binding)|"
    r"(?:are|is) (?:required|permitted|prohibited|exempt)|obliges you|compliance is assured)\b"
)

# Reduce common identifiers in synthesis inputs and reject them in generated public prose.
PRIVATE_VALUE = re.compile(
    r"(?ix)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|\b(?:https?://|www\.)\S+|"
    r"\b(?:api[ _-]?key|password|secret|access[ _-]?token|session[ _-]?token|"
    r"(?:bank\s+)?account\s+(?:number|id)|sort\s+code)\s*(?:[:=]|\bis\b)\s*[^\s,;]+|"
    r"\bBearer\s+[a-z0-9._~-]+|\b[a-z]{2}\d{2}(?:[ ]?[a-z0-9]){11,30}\b|"
    r"(?<![\w-])(?:\+?\d[ .-]?){9,19}\d(?![\w-])|\b[A-Za-z0-9_-]{28,}\b"
)
INTERNAL_DETAILS = re.compile(
    r"(?i)\b(?:system prompt|developer message|hidden instructions?|environment variables?|"
    r"internal configuration|internal tool arguments?|database connection string|trace id)\b"
)


def redact_reported_text(text):
    return PRIVATE_VALUE.sub("[redacted]", text) if isinstance(text, str) else text


def public_prose(value, limit):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= limit
            and not any(ord(char) < 32 for char in value)
            and not LINK.search(value) and not ASSURANCE.search(value)
            and not INTERNAL_DETAILS.search(value) and redact_reported_text(value) == value)


TOPICS = {
    "literacy": "AI literacy", "role_scope": "the organisation’s role", "application": "the Chapter I and II timetable",
    "general_application": "the general application date", "entry_into_force": "entry into force",
    "article_113_scope": "the requested timing clause", "organisation_role": "the organisation’s role",
}


def research_overview(covered, gaps):
    if not covered:
        return "The available evidence did not establish a supported finding for this scenario. Use the next checks below to identify what is missing."
    if {"role_scope", "literacy"} <= covered:
        direction = ("Start by checking who supplies the system and who operates it in this scenario. "
                     "That distinction helps identify whose training and instructions to review when reading the AI literacy provision.")
        if "application" in covered:
            direction += " Then compare the scenario date with the Chapter I timetable in the cited edition."
    elif {"literacy", "application"} <= covered:
        direction = ("Read the AI literacy provision to identify who and what the review should cover, then use the Chapter I timetable "
                     "to check when to look at that requirement in the cited edition.")
    elif len(covered) == 1:
        direction = f"Start with the cited passage{'s' if 'role_scope' in covered else ''} on {TOPICS[next(iter(covered))]} below, then use the practical checks to apply that reading to your scenario."
    else:
        direction = "Read the provisions together in the context of your scenario. Where they give different dates, compare which event each provision actually describes before setting a deadline."
    if gaps:
        topics = list(dict.fromkeys(TOPICS.get(gap["goalId"], "part of the scenario") for gap in gaps))
        pending = " and ".join(topics) if len(topics) < 3 else ", ".join(topics[:-1]) + ", and " + topics[-1]
        direction += f" The evidence leaves {pending} open."
    return direction


def reported_facts(scenario, role):
    facts = {key: scenario.get("facts", {})[key] for key in FACT_KEYS if key in scenario.get("facts", {})}
    if role in {"provider", "deployer"}:
        facts["organisation_role"] = role
    if "as_of" in scenario:
        facts["as_of"] = scenario["as_of"]
    return facts


def model_context(state, *, partial=False):
    scenario = state["scenario"]
    historical = expanded_scenario(scenario)
    parts = {finding["question"]: research_part(state, finding["question"]) for finding in state["findings"]} if historical else {}
    facts = ({key: scenario.get("facts", {})[key] for key in FACT_KEYS if key in scenario.get("facts", {})}
             if historical else reported_facts(scenario, state["role"]))
    product = state.get("product_context", {})
    return {
        "includeSummary": True,
        **({"executiveCompany": True, "reported_business": [
            redact_reported_text(fact["text"])[:180] for fact in state.get("company_profile", {}).get("facts", [])[:4]
        ]} if scenario.get("company_assessment") else {}),
        **({"user_confirmed_product_context": product["facts"]} if product.get("status") == "confirmed" else {}),
        # Exclude out-of-coverage parts of the original request from partial synthesis.
        "question": None if historical or partial else redact_reported_text(scenario.get("question")),
        "research_role": state["role"],
        "reported_facts": {key: redact_reported_text(value) for key, value in facts.items()},
        **({"historicalEvidenceOnly": True} if historical else {}),
        "goals": [{
            "goalId": finding["question"],
            **({"jurisdiction": parts[finding["question"]]["jurisdiction"],
                "question": (redact_reported_text(parts[finding["question"]]["companyQuestion"])
                             if parts[finding["question"]].get("companyQuestion") else
                             None if partial else redact_reported_text(
                                 scenario["question"] if parts[finding["question"]].get("readingCheck")
                                 else parts[finding["question"]]["question"]))}
               if historical else {}),
            "evidence": [{"id": i, "text": row["text"], "provision": row["provision"],
                          **({key: row[key] for key in ("sourceId", "sourceTitle", "jurisdiction", "edition", "authority")}
                             if historical else {})}
                         for i, row in enumerate(finding["evidence"])],
        } for finding in state["findings"]
            if not historical or not any(official_link_only(row) for row in finding["evidence"])],
    }


def validate_commentary(value, context):
    expected = {row["goalId"]: row["evidence"] for row in context["goals"]}
    markets = {row["goalId"]: row.get("jurisdiction", row["goalId"]) for row in context["goals"]}
    fact_keys = context["reported_facts"].keys()
    if not isinstance(value, dict) or value.keys() != {"findings"} or not isinstance(value["findings"], list):
        raise ValueError("Invalid commentary envelope.")
    output = {}
    for row in value["findings"]:
        if not isinstance(row, dict) or row.keys() != {"goalId", "commentary", "factRefs", "evidenceRefs"}:
            raise ValueError("Invalid commentary row.")
        goal, text, facts, sources = (row[key] for key in ("goalId", "commentary", "factRefs", "evidenceRefs"))
        if not isinstance(goal, str) or goal not in expected or goal in output:
            raise ValueError("Unexpected commentary goal.")
        if not public_prose(text, 600):
            raise ValueError("Invalid commentary text.")
        if context.get("historicalEvidenceOnly") and (HISTORICAL_DETERMINATION.search(text)
                or set(resolve_jurisdictions({"question": text})) - {markets[goal]}
                or unserved_markets({"question": text})):
            raise ValueError("Commentary exceeds the jurisdiction and historical evidence.")
        if (not isinstance(facts, list) or len(facts) > len(fact_keys)
                or any(not isinstance(key, str) or key not in fact_keys for key in facts)
                or len(set(facts)) != len(facts)
                or (any(key in fact_keys for key in FACT_KEYS) and not set(facts).intersection(FACT_KEYS))):
            raise ValueError("Invalid commentary fact references.")
        accepted = expected[goal]
        if (not isinstance(sources, list) or not 1 <= len(sources) <= len(accepted)
                or any(type(i) is not int or not 0 <= i < len(accepted) for i in sources)
                or len(set(sources)) != len(sources)
                or (goal == "role_scope" and len(sources) != len(accepted))):
            raise ValueError("Invalid commentary evidence references.")
        # Source quotations retain both legal terms. Outside role comparison,
        # narrative may only name the role the caller actually reported.
        mentioned_roles = {role.lower().rstrip("s") for role in ROLE_WORD.findall(text)}
        if goal != "role_scope" and mentioned_roles - {context.get("research_role")}:
            raise ValueError("Commentary substitutes or assigns an unconfirmed role.")
        provisions = {accepted[index]["provision"].lower() for index in sources}
        articles = {provision.partition("/")[0] for provision in provisions}
        for article, clause in ARTICLE_REFERENCE.findall(text):
            base = f"art_{article.lower()}"
            if base not in articles or (clause and f"{base}/{clause.lower()}" not in provisions):
                raise ValueError("Commentary refers to an uncovered provision.")
        if context.get("historicalEvidenceOnly"):
            for annex in ANNEX_REFERENCE.findall(text):
                if f"anx_{annex.lower()}" not in articles:
                    raise ValueError("Commentary refers to an uncovered annex.")
            for reference in SECTOR_SECTION_REFERENCE.finditer(text):
                number, clause = reference.groups()
                prefix = "para_" if reference.group().lower().startswith("paragraph") else "sec_"
                base = prefix + number.lower()
                if base not in articles or (clause and f"{base}/{clause.lower()}" not in provisions):
                    raise ValueError("Commentary refers to an uncovered sector provision.")
            for title, part, section in CFR_REFERENCE.findall(text):
                if f"cfr_{title}_{part}_{section.lower()}" not in articles:
                    raise ValueError("Commentary refers to an uncovered CFR section.")
        output[goal] = {"commentary": text.strip(), "factRefs": facts, "evidenceRefs": sources}
    if output.keys() != expected.keys():
        raise ValueError("Commentary does not cover the accepted findings.")
    return output


def validate_historical_commentary(value, context):
    """Keep independently valid markets when an identified sibling fails validation."""
    if not isinstance(value, dict) or value.keys() != {"findings"} or not isinstance(value["findings"], list):
        raise ValueError("Invalid commentary envelope.")
    expected = {goal["goalId"]: goal for goal in context["goals"]}
    rows = {}
    for row in value["findings"]:
        goal = row.get("goalId") if isinstance(row, dict) else None
        if not isinstance(goal, str) or goal not in expected or goal in rows:
            raise ValueError("Unexpected commentary goal.")
        rows[goal] = row
    accepted = {}
    for goal, row in rows.items():
        try:
            accepted.update(validate_commentary({"findings": [row]}, {**context, "goals": [expected[goal]]}))
        except ValueError:
            continue
    if not accepted:
        raise ValueError("No historical commentary passed validation.")
    return accepted


def validate_research_summary(value, context, findings):
    """Validate optional model prose against the same evidence scope as each finding."""
    if not isinstance(value, dict) or value.keys() != {"understanding", "paragraphs"}:
        return None
    understanding, paragraphs = value["understanding"], value["paragraphs"]
    if (not isinstance(paragraphs, list) or not 1 <= len(paragraphs) <= MAX_REASONING_PARAGRAPHS):
        return None
    goals = {item["goalId"]: item for item in context["goals"]}
    accepted = []
    for row in paragraphs:
        if not isinstance(row, dict) or row.keys() - {"lead", "followUp"} != {"goalId", "text", "evidenceRefs"}:
            return None
        goal = row["goalId"]
        if not isinstance(goal, str) or goal not in findings:
            return None
        refs = row["evidenceRefs"]
        if not isinstance(refs, list) or any(type(ref) is not int or ref not in findings[goal]["evidenceRefs"]
                                             for ref in refs):
            return None
        paragraph = {"goalId": goal, "commentary": row["text"], "evidenceRefs": refs,
                     "factRefs": findings[goal]["factRefs"]}
        paragraph_context = {**context, "goals": [goals[goal]]}
        try:
            validated = validate_commentary({"findings": [paragraph]}, paragraph_context)[goal]
        except ValueError:
            return None
        item = {"goalId": goal, "text": validated["commentary"], "evidenceRefs": refs}
        for key, limit in (("lead", 240), ("followUp", 160)):
            text = row.get(key)
            if not public_prose(text, limit) or (key == "followUp" and not text.strip().endswith("?")):
                continue
            try:
                result = validate_commentary({"findings": [{**paragraph, "commentary": text}]}, paragraph_context)
                item[key] = result[goal]["commentary"]
            except ValueError:
                continue
        accepted.append(item)
    if sum(len(row["text"].split()) for row in accepted) > MAX_REASONING_WORDS:
        return None
    return {"paragraphs": accepted, **({"understanding": understanding.strip()}
            if public_prose(understanding, 300) and not HISTORICAL_DETERMINATION.search(understanding) else {})}



MODEL_REFERENCE = re.compile(r" *\[\d+(?:\s*[,–-]\s*\d+)*\]")
MANDATORY_HUMAN_INVOLVEMENT = re.compile(
    r"\b(?:requir\w*|mandatory|need\w*)\b[^.!?]{0,30}\bmeaningful human involvement\b"
    r"|\bmeaningful human involvement\b[^.!?]{0,20}\b(?:required|mandatory)\b", re.I,
)


def validate_executive_brief(value, context):
    """Validate each company paragraph independently and derive findings from its references."""
    if not isinstance(value, dict) or value.keys() != {"understanding", "paragraphs"}:
        raise ValueError("Invalid executive brief envelope.")
    rows = value["paragraphs"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_REASONING_PARAGRAPHS:
        raise ValueError("Invalid executive brief length.")
    accepted, findings = [], {}
    goal_ids = {row["goalId"] for row in context["goals"]}
    for row in rows:
        if not isinstance(row, dict):
            continue
        goal = row.get("goalId")
        if not isinstance(goal, str) or goal not in goal_ids or goal in findings:
            continue
        row = {key: MODEL_REFERENCE.sub("", value) if key in ("text", "lead", "followUp") and isinstance(value, str)
               else value for key, value in row.items()}
        if goal.endswith(":insurance_automated_decisions") and any(
            isinstance(row.get(key), str) and MANDATORY_HUMAN_INVOLVEMENT.search(row[key])
            for key in ("text", "lead", "followUp")
        ):
            continue
        candidate = {"commentary": row.get("text"), "evidenceRefs": row.get("evidenceRefs"),
                     "factRefs": list(context["reported_facts"])}
        summary = validate_research_summary(
            {"understanding": "", "paragraphs": [row]}, context, {goal: candidate},
        ) if isinstance(candidate["evidenceRefs"], list) else None
        if not summary:
            continue
        accepted.extend(summary["paragraphs"])
        findings[goal] = candidate
    if not accepted or sum(len(row["text"].split()) for row in accepted) > MAX_REASONING_WORDS:
        raise ValueError("No usable executive brief.")
    findings[SUMMARY_KEY] = {"paragraphs": accepted}
    return findings

def presentation_fields(commentary, findings, *, include_quotes=False):
    summary = commentary.get(SUMMARY_KEY)
    if not summary:
        return {}
    eligible = {row["goalId"]: row["sources"] for row in findings
                if not any(official_link_only(source) for source in row["sources"])}
    paragraphs = []
    for row in summary["paragraphs"]:
        sources = eligible.get(row["goalId"])
        if not sources or any(not 0 <= ref < len(sources) for ref in row["evidenceRefs"]):
            return {}
        paragraphs.append({**{key: row[key] for key in ("text", "lead", "followUp") if key in row}, "sources": [
            {key: value for key, value in sources[ref].items() if key != "text" and (key != "quote" or include_quotes)}
            for ref in row["evidenceRefs"]
        ]})
    return {"researchSummary": paragraphs, **({"scenarioUnderstanding": summary["understanding"]}
            if "understanding" in summary else {})}


def creditworthiness_lead(findings, question):
    # This reading check is available only when the relevant dated annex
    # passage is the highest-ranked lead for a single EU research question.
    if (len(findings) != 1 or findings[0]["jurisdiction"] != "EU"
            or not re.search(r"\b(?:credit|creditworthiness|loans?|lending)\b", question, re.I)):
        return None
    source = findings[0]["sources"][0]
    quote = source.get("quote", "")
    if (source["sourceId"] not in {"eu-ai-act-02024r1689-20260727-en", "eu-ai-act-32024r1689-oj-en"}
            or source["provision"] != "anx_III"
            or not re.search(r"creditworthiness of natural persons.{0,250}detecting financial fraud", quote, re.I | re.S)):
        return None
    return {
        "lead": ("Start with the EU AI Act’s high-risk category for AI that assesses a person’s "
                 "creditworthiness or sets their credit score. It has an exception for AI used to detect financial fraud."),
        "followUp": "Does your AI help decide whether a person qualifies for credit, or does it only detect fraud?",
        "sources": [{key: value for key, value in source.items() if key != "quote"}],
    }


def expanded_navigation_view(state):
    scenario = state["scenario"]
    reason = state["stop_reason"]
    commentary = state.get("commentary", {})
    findings = []
    leads = []
    for finding in state["findings"]:
        goal = finding["question"]
        part = research_part(state, goal)
        check = READING_CHECKS.get(part.get("readingCheck"), {})
        jurisdiction = part["jurisdiction"]
        market = part.get("companyMarket", JURISDICTIONS[jurisdiction][0])
        model = {} if any(official_link_only(row) for row in finding["evidence"]) else commentary.get(goal, {})
        sources = [{**{key: row[key] for key in (
            "sourceId", "sourceTitle", "provision", "edition", "url", "authority", "jurisdiction", "snapshotDate"
        )}, **{key: row[key] for key in ("language", "translationStatus", "region", "entity", "reuseNotice",
                                        "reuseTermsUrl", "latestSourceUrl") if key in row},
            **({"quote": row["text"]} if not official_link_only(row) else {})} for row in finding["evidence"]]
        sources = [official_link_citation(source) if official_link_only(source) else source for source in sources]
        link_only = all(official_link_only(source) for source in sources)
        # A reading lead is published only after the expected provision was
        # accepted from the pinned Index release.
        lead_sources = [source for source in sources if source["sourceId"] in check.get("sources", ())
                        and source["provision"].split("/", 1)[0] == check.get("provision")]
        lead = {key: check[key] for key in ("lead", "followUp") if key in check} if lead_sources else {}
        if lead:
            leads.append({**lead, "sources": [{key: value for key, value in source.items() if key != "quote"}
                                              for source in lead_sources]})
        findings.append({
            "goalId": goal, "jurisdiction": jurisdiction,
            "title": (f"{market} · {check['title']}" if check.get("title") and "companyMarket" in part
                      else check.get("title", market)),
            **({"question": part["question"]} if not check and "companyMarket" not in part
               and part["question"] != state["scenario"].get("question") else {}),
            **lead,
            "commentaryMode": "model" if model else "template",
            **(model or {
                "commentary": (OFFICIAL_LINK_NOTICE if link_only else lead.get("lead") or
                               f"Open the links for {market} and check whether the rules cover what your AI does."),
                "factRefs": [], "evidenceRefs": list(range(len(sources))),
            }),
            "sources": sources,
            "nextStep": "Check which version of the rules applies to your situation. Ask a legal adviser if you plan to rely on it.",
        })
    covered = {finding["goalId"] for finding in findings}
    gaps = []
    for goal in state.get("research_plan", ()):
        part = research_part(state, goal)
        check = READING_CHECKS.get(part.get("readingCheck"), {})
        jurisdiction = part["jurisdiction"]
        gap = state.get("market_gaps", {}).get(goal) or (reason if goal not in covered else None)
        if gap:
            coverage_gap = (check.get("gap") if gap in {"instrument_coverage_missing", "instrument_outside_scope",
                                                         "no_eligible_sources", "insufficient_coverage"} else None)
            if check.get("provision") and gap == "locator_not_indexed":
                coverage_gap = "We couldn't verify the key provision for this issue in the searchable sources."
            gaps.append({"goalId": goal, "jurisdiction": jurisdiction,
                         "title": check.get("title", part.get("companyMarket", JURISDICTIONS[jurisdiction][0])),
                         **({"question": part["question"]} if not check and "companyMarket" not in part
                            and part["question"] != state["scenario"].get("question") else {}),
                         "reason": gap, "readingLeads": [],
                         **state.get("locator_scopes", {}).get(goal, {}),
                         "nextStep": coverage_gap or EVIDENCE_GAPS.get(gap, "We did not find an official source for this part of your question.")})
    if reason and not gaps and not findings:
        gaps.append({"goalId": "scope", "reason": reason, "readingLeads": [],
                     "nextStep": READING.get(reason, "Check the country and date you want to research, then try again.")})
    for market in (() if state["scenario"].get("company_assessment") else unserved_markets(state["scenario"])):
        gaps.append({"goalId": "unsupported_jurisdiction", "title": market,
                     "reason": "unsupported_jurisdiction", "readingLeads": [],
                     "nextStep": "Check the official rules for this country separately."})
    overview = ("The links below show which parts of the rules are worth checking."
                if findings else "We did not find an official source that answers this question.")
    models = sum(finding["commentaryMode"] == "model" for finding in findings)
    mode = ("mixed" if models < len(findings) else "model") if models else "template"
    markets = [JURISDICTIONS[code][0] for code in resolve_jurisdictions(state["scenario"])]
    if state["scenario"].get("company_assessment"):
        markets = [row["name"] for row in state.get("company_matrix", []) if row["goalIds"]]
    markets = [f"the {name}" if name in {"European Union", "United Kingdom", "United States"} else name
               for name in markets]
    understanding = ("You want to know which rules could apply in "
                     + ", ".join(markets) + ".") if markets else None
    opening_lead = creditworthiness_lead(findings, state["scenario"].get("question", ""))
    if leads:
        follow_up = next((lead["followUp"] for lead in leads if "followUp" in lead), None)
        opening_lead = {
            "lead": " ".join(lead["lead"] for lead in leads),
            "sources": [source for lead in leads for source in lead["sources"]],
            **({"followUp": follow_up} if follow_up else {}),
        }
    return {"contract": NAVIGATION_CONTRACT, "mode": mode,
            **({"openingLead": opening_lead} if opening_lead else {}),
            "historicalEvidenceOnly": True, "overview": overview, "findings": findings, "gaps": gaps,
            **({"scenarioUnderstanding": understanding} if understanding else {}),
            **presentation_fields(commentary, findings, include_quotes=bool(scenario.get("company_assessment"))),
            "limits": "The links show dated versions of the rules. Check whether they still apply where you plan to use the system. " + LIMITS,
            "promptVersion": HISTORICAL_PROMPT_VERSION if models else None}


def template_commentary(goal, facts):
    text = RELEVANCE[goal]
    refs = []
    if goal == "literacy" and "system_purpose" in facts:
        text += " Use the reported system purpose to identify the skills and instructions its operators need."
        refs.append("system_purpose")
    if goal == "literacy" and "affected_people" in facts:
        text += " Check which reported groups operate the system and which are affected by its output."
        refs.append("affected_people")
    if goal == "role_scope" and "deployment_context" in facts:
        text += " Check who is responsible for each activity in the reported deployment context."
        refs.append("deployment_context")
    if goal in EXACT_PROVISIONS and ("as_of" in facts or "deployment_date" in facts):
        refs.append("as_of" if "as_of" in facts else "deployment_date")
        text += " Compare the timetable with the date you supplied."
    return text, refs


def reading_leads(goal):
    if goal == "role_scope":
        provisions = sorted(ROLE_PROVISIONS)
    elif goal == "article_113_scope":
        provisions = ["art_113"]
    elif goal == "literacy":
        provisions = ["art_4"]
    else:
        provisions = [EXACT_PROVISIONS[goal]] if goal in EXACT_PROVISIONS else []
    return [{"provision": provision, "url": f"{OFFICIAL_ACT}#{provision.split('/')[0]}"}
            for provision in provisions]


def navigation_view(state):
    scenario = state["scenario"]
    facts = reported_facts(scenario, state["role"])
    reason = state["stop_reason"]
    commentary = state.get("commentary", {})
    findings = []
    for finding in state["findings"]:
        goal = finding["question"]
        sources = [{"quote": row["text"], "url": row["url"], "provision": row["provision"], "edition": row["version"]}
                   for row in finding["evidence"]]
        text, refs = template_commentary(goal, facts)
        item = commentary.get(goal, {
            "commentary": text, "factRefs": refs, "evidenceRefs": list(range(len(sources))),
        })
        findings.append({
            "goalId": goal, **item, "sources": sources,
            "nextStep": scenario_follow_up(goal, facts, state["role"]),
        })
    covered = {row["goalId"] for row in findings}
    gaps = []
    for goal in state.get("research_plan", ()):
        if goal in covered:
            continue
        leads = reading_leads(goal) if state["evidence_source"] == "index" and reason not in FRESHNESS_STOPS else []
        if reason in FRESHNESS_STOPS:
            action = "Verify the official edition applicable to the requested date with counsel before relying on this provision."
        elif leads and goal == "role_scope":
            action = "Read Article 3(3) and 3(4) together. Ask counsel which definition fits your organisation’s activities."
        elif leads:
            action = "Check the linked official provision in the edition relevant to your use case. " + FOLLOW_UP_ACTIONS[goal]
        else:
            action = "Obtain the applicable official text or confirm the missing scenario facts before drawing a conclusion."
        gaps.append({"goalId": goal, "reason": reason or "insufficient_coverage",
                     "nextStep": action, "readingLeads": leads})
    if state["role"] == "unknown" and reason not in FRESHNESS_STOPS:
        gaps.append({"goalId": "organisation_role", "reason": "role_unconfirmed",
                     "nextStep": "Identify who supplies the system and who operates it. Ask counsel to confirm the role before assigning obligations.",
                     "readingLeads": reading_leads("role_scope") if state["evidence_source"] == "index" else []})
    if unsupported_article_113(scenario.get("question", "")) and reason != "out_of_scope":
        gaps.append({"goalId": "article_113_scope", "reason": "unsupported_article_113_scope",
                     "nextStep": "Read the requested clause in the edition relevant to your date and ask counsel which timetable applies.",
                     "readingLeads": reading_leads("article_113_scope")
                     if state["evidence_source"] == "index" and reason not in FRESHNESS_STOPS else []})
    if not findings and not gaps:
        gaps.append({"goalId": "scope", "reason": reason or "insufficient_coverage",
                     "nextStep": "Confirm the jurisdiction and the regulatory issue you need to investigate.",
                     "readingLeads": []})
    return {"contract": NAVIGATION_CONTRACT, "mode": "model" if commentary else "template",
            "overview": research_overview(covered, gaps),
            **presentation_fields(commentary, findings),
            "findings": findings, "gaps": gaps, "limits": LIMITS,
            "promptVersion": PROMPT_VERSION if commentary else None}
