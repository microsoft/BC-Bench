import json
import traceback
from pathlib import Path
from typing import Annotated

import typer

from bcbench.harms import CaptureConfig, export_captures
from bcbench.harms_summary import PublicSummary, render_summary

harms_app = typer.Typer(help="Export and report on existing local harms captures.", no_args_is_help=True)


@harms_app.command("config")
def show_config(config: Annotated[Path, typer.Option(exists=True, dir_okay=False)]) -> None:
    value = CaptureConfig.model_validate_json(config.read_text(encoding="utf-8"))
    typer.echo(value.model_dump_json())


@harms_app.command("publish-summary")
def publish_summary(
    output: Annotated[Path, typer.Option(exists=True, file_okay=False)],
    destination: Annotated[Path, typer.Option(help="New directory containing only validated public summary JSON/Markdown.")],
) -> None:
    try:
        summary = PublicSummary.model_validate_json((output / "summary.json").read_text(encoding="utf-8"))
        destination.mkdir(parents=True, exist_ok=False)
        (destination / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
        (destination / "summary.md").write_text(render_summary(summary), encoding="utf-8")
    except Exception as exc:
        typer.echo("No summary published: missing or invalid allowlisted summary.", err=True)
        raise typer.Exit(1) from exc


@harms_app.command("export")
def export(output: Annotated[Path, typer.Option(exists=True, file_okay=False)]) -> None:
    try:
        summary = export_captures(output)
    except Exception as exc:
        with (output / "export-error.log").open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        typer.echo("Export failed; see the local export-error.log. Existing datasets are not overwritten.", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(summary))


@harms_app.command("report")
def report(output: Annotated[Path, typer.Option(exists=True, file_okay=False)]) -> None:
    try:
        from bcbench.harms_generation import export_sdk_report

        export_sdk_report(output)
    except Exception as exc:
        with (output / "report-error.log").open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        typer.echo("Report export failed; see local report-error.log. The report requires the redteam extra. Saved captures and SDK results remain unchanged.", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Saved local report.xlsx. SDK judgments are not manually confirmed defects; no upload was performed.")
