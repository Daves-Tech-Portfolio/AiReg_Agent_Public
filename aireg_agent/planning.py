"""Bounded scenario, research planning, and coverage rules."""

from datetime import date
import re
from typing import Literal, TypedDict

MAX_QUESTIONS = 3
MAX_TOOL_CALLS = 6
MAX_MODEL_PLANNING_CALLS = 2
MAX_SYNTHESIS_CALLS = 1
MAX_QUESTION_BYTES = 600
INDEX_VERSION_PATTERN = r"^[a-zA-Z0-9._-]{1,100}$"
ResearchGoal = Literal["literacy", "application", "role_scope", "general_application", "entry_into_force"]
PlanningPhase = Literal["plan", "review"]
RetrievalMode = Literal["hybrid", "lexical"]

QUESTION_TEXT = {
    "literacy": "What should the organisation verify about AI literacy for people using its systems?",
    "application": "When does the selected literacy provision apply in this edition?",
    "role_scope": "How does the EU AI Act define providers and deployers?",
    "general_application": "What is the general application date under Article 113?",
    "entry_into_force": "What entry-into-force rule does Article 113 state?",
}
TARGETED_QUERIES = {
    "literacy": "Article 4 AI literacy obligations providers deployers staff",
    "application": "Article 113(a) Chapter I AI literacy February 2025 application",
    "role_scope": "Article 3 definitions provider deployer",
    "general_application": "Article 113 general application default shall apply from",
    "entry_into_force": "Article 113 entry into force twentieth day following publication",
}
EXPECTED_ARTICLES = {"literacy": "art_4"}
ROLE_PROVISIONS = frozenset({"art_3/3", "art_3/4"})
ARTICLE_113_CLAUSE = re.compile(r"\barticle\s+113\s*,?\s*(?:(?:point|letter)\s+)?\(\s*([a-z])\s*\)", re.I)
UNSUPPORTED_TIMING_NOTICE = "The requested Article 113 clause is outside the supported timing scope."
EXACT_PROVISIONS = {"application": "art_113/a", "general_application": "art_113/default",
                    "entry_into_force": "art_113/entry-into-force"}
FOLLOW_UP_ACTIONS = {
    "literacy": "Check whether training and instructions match the people operating the system.",
    "application": "Confirm the applicable date for the relevant edition before setting a deadline.",
    "role_scope": "Confirm the organisation’s role for this use case before assigning obligations.",
    "general_application": "Check whether a provision-specific date qualifies the general application rule.",
    "entry_into_force": "Distinguish entry into force from the application date of the provision being assessed.",
}


class ScenarioFacts(TypedDict, total=False):
    system_purpose: str
    deployment_context: str
    deployment_date: str
    affected_people: str
    operation_location: str


def scenario_enhanced(scenario):
    return (any(key in scenario for key in ("question", "as_of", "index_version"))
            or bool({"affected_people", "operation_location"} & scenario.get("facts", {}).keys()))


def research_date(scenario):
    return scenario.get("as_of") or scenario.get("facts", {}).get("deployment_date")


def iso_date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Scenario dates must be YYYY-MM-DD.")


def validate_scenario_details(scenario) -> None:
    if "retrieval_mode" in scenario and scenario["retrieval_mode"] not in ("hybrid", "lexical"):
        raise ValueError("Unknown Index retrieval mode.")
    if "question" in scenario:
        question = scenario["question"]
        if (not isinstance(question, str) or not question.strip() or len(question.encode()) > MAX_QUESTION_BYTES
                or any(ord(character) < 32 for character in question)):
            raise ValueError("Question must be nonempty plain text of at most 600 bytes.")
    if "as_of" in scenario:
        iso_date(scenario["as_of"])
    if "index_version" in scenario:
        version = scenario["index_version"]
        if not isinstance(version, str) or not re.fullmatch(INDEX_VERSION_PATTERN, version):
            raise ValueError("Invalid requested Index release.")

    if "facts" in scenario:
        facts = scenario["facts"]
        if not isinstance(facts, dict) or not facts.keys() <= ScenarioFacts.__annotations__.keys():
            raise ValueError("Unknown scenario fact.")
        for key, value in facts.items():
            if not isinstance(value, str) or not value.strip() or len(value.encode()) > 400:
                raise ValueError("Scenario facts must be nonempty strings of at most 400 bytes.")
            if key == "deployment_date":
                iso_date(value)
    if "research_goals" in scenario:
        goals = scenario["research_goals"]
        if (not isinstance(goals, list) or not 1 <= len(goals) <= MAX_QUESTIONS
                or any(not isinstance(goal, str) or goal not in QUESTION_TEXT for goal in goals)
                or len(set(goals)) != len(goals)):
            raise ValueError("Choose one to three unique supported research goals.")


def unsupported_article_113(question):
    return any(letter.lower() != "a" for letter in ARTICLE_113_CLAUSE.findall(question))


def goals_for_question(question):
    # Translate private input into reviewed research goal IDs. The raw
    # question never becomes a model instruction or a tool query.
    entry = re.search(r"\b(?:enter(?:s)? into force|entry into force)\b", question, re.I)
    general = re.search(r"\b(?:general application|default application|generally applies|"
                        r"when .*\b(?:the ai act|this regulation)\s+(?:apply|applies))\b", question, re.I)
    literacy = re.search(r"\b(?:article\s+4\b|ai literacy|staff literacy|literacy measures|"
                         r"(?:staff|my team|operators|personnel|employees)\s+(?:ai\s+)?training)\b", question, re.I)
    early = re.search(r"\b(?:article\s+113\s*\(\s*a\s*\)|chapters?\s+i{1,2}\b|early application|"
                      r"earlier application|literacy .*\b(?:apply|start|starts|begin|begins)\b)", question, re.I)
    timing = early or (not general and not entry and (
        re.search(r"\barticle\s+113\b", question, re.I) or (literacy and re.search(
            r"\b(?:when|application date|appl(?:y|ies) from)\b", question, re.I))))
    role = re.search(r"\b(?:article\s+3\b|organisation(?:al)? role|which role|what role|"
                     r"provider or (?:a )?deployer|deployer or (?:a )?provider|are we (?:a )?(?:provider|deployer)|"
                     r"(?:definition|meaning|difference) .*"
                     r"(?:provider|deployer)|(?:what|who) is (?:a |an )?(?:provider|deployer))\b", question, re.I)
    matches = (("literacy", literacy), ("application", timing and not unsupported_article_113(question)), ("general_application", general),
               ("entry_into_force", entry), ("role_scope", role))
    return [goal for goal, matched in matches if matched][:MAX_QUESTIONS]


def research_questions(scenario):
    if "research_goals" in scenario:
        goals = list(scenario["research_goals"])
    elif "question" in scenario:
        goals = goals_for_question(scenario["question"])
        if 0 < len(goals) < MAX_QUESTIONS and "application" not in goals and scenario["include_timing"]:
            goals.append("application")
    else:
        goals = ["literacy", "application"] if (
            scenario["include_timing"] or "deployment_date" in scenario.get("facts", {})
        ) else ["literacy"]
    if unsupported_article_113(scenario.get("question", "")):
        goals = [goal for goal in goals if goal != "application"]
    return goals


def scenario_scope(scenario, pin):
    return {
        "question": scenario.get("question"),
        "jurisdiction": scenario["jurisdiction"],
        **({"retrievalMode": scenario["retrieval_mode"]} if "retrieval_mode" in scenario else {}),
        "requestedAsOf": research_date(scenario),
        "dateBasis": ("explicit_as_of" if "as_of" in scenario else
                      "reported_deployment_date" if research_date(scenario) else "index_default"),
        "requestedIndexVersion": scenario.get("index_version"),
        "resolvedIndexVersion": pin[0] if pin else None,
        "indexGeneration": pin[1] if pin else None,
        "goalSelection": ("explicit_goals" if "research_goals" in scenario else
                          "question_routing" if "question" in scenario else "default_goals"),
    }


def scenario_follow_up(goal, facts, role):
    if goal == "literacy" and "affected_people" in facts:
        audience = ("Confirm which recorded groups operate or use the system on the organisation’s behalf, "
                    "and which groups are instead affected by its output.")
        if "system_purpose" in facts:
            return audience + " Use the recorded system purpose to tailor the literacy review."
        return audience
    if goal == "literacy" and "system_purpose" in facts:
        return "Review literacy measures for the recorded system purpose and the people who use the system."
    if goal == "role_scope" and role == "unknown":
        return "Verify who develops or supplies the system and who operates it before assigning an organisation-specific role."
    return FOLLOW_UP_ACTIONS[goal]


def validate_plan(payload, allowed):
    """Only reorder the complete, caller-approved set of questions."""
    if not isinstance(payload, dict) or payload.keys() != {"questionIds"}:
        raise ValueError("Invalid research plan.")
    ids = payload["questionIds"]
    if (not isinstance(ids, list) or len(ids) != len(allowed)
            or any(not isinstance(key, str) for key in ids) or set(ids) != set(allowed)):
        raise ValueError("Invalid research plan.")
    return ids


def supported_rows(question, evidence):
    """Check structural source coverage separately from passage entailment."""
    if question == "role_scope":
        by_provision = {row["provision"]: row for row in evidence if row["provision"] in ROLE_PROVISIONS}
        return [by_provision[provision] for provision in sorted(ROLE_PROVISIONS)] if by_provision.keys() == ROLE_PROVISIONS else []
    if question in EXACT_PROVISIONS:
        return [row for row in evidence if row["provision"] == EXACT_PROVISIONS[question]]
    article = EXPECTED_ARTICLES[question]
    return [row for row in evidence if row["provision"].split("/", 1)[0] == article]
