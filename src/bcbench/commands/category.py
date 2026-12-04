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
    """Emit the bc-eval evaluator list and core score for a category as CI step outputs."""
    outputs: dict[str, str] = {
        "evaluators": ",".join(category.evaluators),
        "core_score": category.core_score,
    }
    if ("lm_checklist" in category.evaluators) and (category.judge_model is not None):
        outputs["judge_model"] = category.judge_model
    write_step_outputs(get_config().env.ci, outputs)
