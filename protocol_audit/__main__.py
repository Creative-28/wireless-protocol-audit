"""Command-line interface for submitted source and RFC sections."""

import argparse
import json
import sys
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .experience_agent import ExperienceAgent
from .model_agents import ModelAgents
from .model_client import ModelClient, ModelError
from .pipeline import DEFAULT_EXPERIENCE_LIMIT
from .project_verification import verify_review
from .review import prepare_submission, review_submission, revise_review


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review project source against a selected RFC section.")
    parser.add_argument("--output", type=Path, default=Path("results/project"),
                        help="workspace for project reports and verified experience")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="index the submitted source and load the RFC section")
    review = commands.add_parser("review", help="review submitted source and draft a local correction")
    for command in (index, review):
        command.add_argument("--source", type=Path, required=True, help="source file or source directory")
        command.add_argument("--rfc", type=Path, required=True, help="RFC text file")
        command.add_argument("--section", required=True, help="numbered section, such as 4.4.5")
        command.add_argument("--protocol", required=True, help="protocol used to match experiences")
    review.add_argument("--windows", type=int, choices=range(1, 9), default=3,
                        help="maximum source windows reviewed")
    review.add_argument("--top-k", type=int, choices=range(1, 11), default=DEFAULT_EXPERIENCE_LIMIT,
                        help="maximum experience summaries supplied to the repair agent")
    verify = commands.add_parser("verify", help="verify a candidate using JUnit reports from project tests")
    verify.add_argument("--run", type=Path, required=True, help="review directory printed by the review command")
    verify.add_argument("--tested-file", type=Path, required=True, help="source file from the tested candidate revision")
    verify.add_argument("--baseline-junit", type=Path, required=True, help="JUnit XML from the original revision")
    verify.add_argument("--candidate-junit", type=Path, required=True, help="JUnit XML from the corrected revision")
    verify.add_argument("--target-test", required=True, help="test expected to go from failure to pass, classname::name")
    revise = commands.add_parser("revise", help="propose another correction using failed regression evidence")
    revise.add_argument("--run", type=Path, required=True, help="directory of a review with failed regression evidence")
    revise.add_argument("--top-k", type=int, choices=range(1, 11), default=DEFAULT_EXPERIENCE_LIMIT)
    library = commands.add_parser("library", help="list verified experience records")
    library.add_argument("--count", action="store_true", help="print the number of archived cases")
    args = parser.parse_args(argv)

    workspace = args.output.resolve()
    try:
        if args.command == "library":
            path = workspace / "experience.sqlite3"
            store = ExperienceAgent(path, read_only=True) if path.is_file() else None
            if args.count:
                print(store.count() if store else 0)
            else:
                print(json.dumps(store.search(scope=None) if store else [], ensure_ascii=False, indent=2))
            return 0

        if args.command == "index":
            path, rfc, sources, windows = prepare_submission(args.source, args.rfc, args.section, args.protocol, workspace)
            result = {"path": str(path), "rule_id": rfc.rule_id, "source_files": len(sources), "indexed_windows": len(windows)}
        elif args.command == "review":
            agents = ModelAgents(ModelClient.from_env())
            result = review_submission(workspace, args.source, args.rfc, args.section, args.protocol,
                                       agents, window_limit=args.windows, top_k=args.top_k)
        elif args.command == "revise":
            result = revise_review(workspace, args.run, ModelAgents(ModelClient.from_env()), args.top_k)
        else:
            result = verify_review(workspace, args.run, args.tested_file, args.baseline_junit,
                                   args.candidate_junit, args.target_test)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result.get("status") == "verification_failed")
    except (ModelError, OSError, ParseError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
