import sys

import typer
from bcbench_core.ci import write_step_outputs

from bcbench.cli_options import EvaluationCategoryOption
from bcbench.config import get_config
from bcbench.types import EvaluationCategory

category_app = typer.Typer(help="Category-specific configuration helpers")


@category_app.command("list")
def list_categories() -> None:
    """Print all evaluation category names, one per line."""
    for category in EvaluationCategory:
        sys.stdout.write(f"{category.value}\n")


@category_app.command("bceval-config")
def bceval_config(category: EvaluationCategoryOption) -> None:
    """Emit the bc-eval evaluator list, core score and LM checklist judge model (empty if none) for a category as CI step outputs."""
    judge_model: str | None = category.judge_model if "lm_checklist" in category.evaluators else None
    # Always emitted, so pipelines can reference it unconditionally
    outputs: dict[str, str] = {
        "evaluators": ",".join(category.evaluators),
        "core_score": category.core_score,
        "judge_model": judge_model or "",
    }
    write_step_outputs(get_config().env.ci, outputs)
