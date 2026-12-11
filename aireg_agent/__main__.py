"""Local JSON interface for the regulatory research agent."""

import argparse
import json
import os
from pathlib import Path
import sqlite3

from .index_http import IndexConfigurationError, IndexHttp
from .service import RunError, local_runs
from .telemetry import configure, flush
from .smartrouter import SmartRouter

ROLES = ["provider", "deployer", "unknown"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".agent-state/checkpoints.sqlite"))
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--jurisdiction", default="EU")
    start.add_argument("--role", choices=ROLES)
    start.add_argument("--timing", action="store_true")
    start.add_argument("--question")
    start.add_argument("--as-of")
    start.add_argument("--index-version")
    start.add_argument("--system-purpose")
    start.add_argument("--affected-people")
    start.add_argument("--operation-location")
    start.add_argument("--max-tool-calls", type=int, default=2)
    start.add_argument("--evidence-source", choices=["fixtures", "index"], default="fixtures")
    start.add_argument("--fixture-access", choices=["allowed", "denied"], default="allowed")
    start.add_argument("--synthesis", choices=["fixtures", "smartrouter_fixture"], default="fixtures")
    for name in ("status", "clarify", "advance", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("run_id")
        if name == "clarify":
            command.add_argument("role", choices=ROLES)
    args = parser.parse_args()
    try:
        try:
            configure(os.environ)
        except ValueError:
            raise RunError("Agent telemetry configuration is invalid.") from None
        index = None
        if os.getenv("AIREG_AGENT_ENABLE_INDEX") == "1":
            index = IndexHttp(os.getenv("AIREG_AGENT_INDEX_ORIGIN", ""),
                              os.getenv("AIREG_AGENT_INDEX_BYPASS_SECRET", ""),
                              retrieval_mode=os.getenv("AIREG_AGENT_INDEX_RETRIEVAL_MODE", "hybrid"),
                              search_token=os.getenv("AIREG_AGENT_INDEX_SEARCH_TOKEN"))
        enabled = os.getenv("AIREG_AGENT_ENABLE_SMARTROUTER") == "1"
        key = os.getenv("AIREG_AGENT_SMARTROUTER_API_KEY")
        model = SmartRouter(key) if enabled and key else None
        with local_runs(args.db, os.getenv("AIREG_AGENT_OWNER_TOKEN", ""),
                        smartrouter=model, synthesis_enabled=enabled, index=index) as runs:
            if args.command == "start":
                scenario = {
                    "organisation_role": args.role,
                    "jurisdiction": args.jurisdiction.strip().upper(),
                    "include_timing": args.timing,
                }
                for field in ("question", "as_of", "index_version"):
                    if (value := getattr(args, field)) is not None:
                        scenario[field] = value
                facts = {field: getattr(args, field) for field in ("system_purpose", "affected_people", "operation_location")
                         if getattr(args, field) is not None}
                if facts:
                    scenario["facts"] = facts
                result = runs.start(scenario, args.max_tool_calls, args.fixture_access, args.synthesis, args.evidence_source)
            elif args.command == "clarify":
                result = runs.clarify(args.run_id, args.role)
            else:
                result = getattr(runs, args.command)(args.run_id)
    except (RunError, IndexConfigurationError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    except (OSError, sqlite3.Error):
        print(json.dumps({"error": "Checkpoint store unavailable."}))
        return 2
    finally:
        flush()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
