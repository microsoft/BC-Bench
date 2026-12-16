import argparse
from pathlib import Path

from bcbench.analysis.review_suite_artifact import package_review_suite
from bcbench.dataset.review_suites import ReviewSuite
from bcbench.types import EvaluationCategory


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a pinned code-review suite to a new directory, without modifying the source dataset.")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Generate the selected dataset and its identity")
    export.add_argument("suite", help="Versioned selector, e.g. canary-v1")
    export.add_argument("output", type=Path, help="New directory for codereview.jsonl and review_suite.json")
    package = commands.add_parser("package", help="Validate a stock summary artifact and create an isolated comparison folder")
    package.add_argument("export", type=Path, help="Original export directory")
    package.add_argument("run", type=Path, help="Directory containing evaluation_summary.json and bceval_results.jsonl")
    package.add_argument("output", type=Path, help="New directory for comparison inputs")
    args = parser.parse_args()
    try:
        if args.command == "package":
            package_review_suite(args.export, args.run, args.output)
            print(f"Saved diagnostic results to {args.output}")
        else:
            suite = ReviewSuite.export(args.suite, EvaluationCategory.CODE_REVIEW.dataset_path(), args.output)
            print(f"{suite.name}: {len(suite.instance_ids)} cases, content SHA-256 {suite.content_sha256}")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
