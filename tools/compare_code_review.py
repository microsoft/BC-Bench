import argparse
from pathlib import Path

from bcbench.analysis.code_review_comparison import compare

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare matched code review summary artifacts as Markdown.")
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        print(compare(args.manifest))
    except (OSError, ValueError) as error:
        parser.error(str(error))
