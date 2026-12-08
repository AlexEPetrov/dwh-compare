"""CLI entrypoint."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import click

from dwh_compare import __version__
from dwh_compare.comparator import run_comparison
from dwh_compare.config import load_config, load_registry
from dwh_compare.db import connect
from dwh_compare.models import Period
from dwh_compare.report import print_report, read_report, write_json, write_json_summary
from dwh_compare.html_report import write_html


def _validate_outputs(*paths: str | None) -> None:
    resolved = [Path(path).resolve() for path in paths if path is not None]
    if len(resolved) != len(set(resolved)):
        raise ValueError("Report paths must be different")


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group()
@click.version_option(version=__version__, prog_name="dwh-compare")
def main() -> None:
    """Compare data between two PostgreSQL DWH instances."""


@main.command("run")
@click.option(
    "--config",
    "-c",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option(
    "--registry",
    "-r",
    "registry_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option(
    "--period",
    "-p",
    default="yesterday",
    show_default=True,
    help="yesterday | today | YYYY-MM-DD | YYYY-MM-DD:YYYY-MM-DD | all",
)
@click.option("--table", "-t", "tables", multiple=True)
@click.option("--schema", "-s", "schemas", multiple=True)
@click.option("--json-out", type=click.Path(dir_okay=False), default=None)
@click.option("--json-summary", type=click.Path(dir_okay=False), default=None)
@click.option("--html-out", type=click.Path(dir_okay=False), default=None, help="Standalone HTML report")
@click.option("--verbose", "-v", is_flag=True)
@click.option("--fail-on-diff/--no-fail-on-diff", default=True, show_default=True)
def run_cmd(
    config_path: str,
    registry_path: str,
    period: str,
    tables: tuple[str, ...],
    schemas: tuple[str, ...],
    json_out: str | None,
    json_summary: str | None,
    html_out: str | None,
    verbose: bool,
    fail_on_diff: bool,
) -> None:
    """Compare registered tables (MD5 of all columns except ignore list)."""
    _setup_logging(verbose)
    try:
        _validate_outputs(json_out, json_summary, html_out)
        config = load_config(config_path)
        registry = load_registry(registry_path)
        selected = registry.enabled_tables(only=list(tables) or None, schemas=list(schemas) or None)
        period_obj = None if period.strip().lower() == "all" else Period.parse(
            period, today=datetime.now(ZoneInfo(config.period_timezone)).date()
        )
    except (ValueError, OSError) as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(2)
    if not selected:
        click.echo("No enabled tables matched the selection.", err=True)
        sys.exit(2)

    try:
        with (
            connect(config.source_db, config.statement_timeout_ms) as source_conn,
            connect(config.target_db, config.statement_timeout_ms) as target_conn,
        ):
            report = run_comparison(source_conn, target_conn, selected, config, period_obj)
    except Exception as exc:
        logging.getLogger(__name__).exception("Comparison run failed")
        click.echo(f"Comparison error: {exc}", err=True)
        sys.exit(2)

    print_report(report)
    try:
        for path, writer, label in ((json_out, write_json, "JSON report"),
                                    (json_summary, write_json_summary, "JSON summary"),
                                    (html_out, write_html, "HTML report")):
            if path:
                writer(report, path)
                click.echo(f"{label}: {path}")
    except OSError as exc:
        click.echo(f"Report export error: {exc}", err=True)
        sys.exit(2)

    sys.exit(report.exit_code(fail_on_diff))


@main.command("tui")
@click.option("--config", "-c", "config_path", default="config/config.yaml",
              show_default=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--registry", "-r", "registry_path", default="config/registry.yaml",
              show_default=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--period", "-p", default="yesterday", show_default=True)
@click.option("--table", "-t", "tables", multiple=True)
@click.option("--schema", "-s", "schemas", multiple=True)
@click.option("--json-out", type=click.Path(dir_okay=False), default=None)
@click.option("--json-summary", type=click.Path(dir_okay=False), default=None)
@click.option("--html-out", type=click.Path(dir_okay=False), default=None, help="Standalone HTML report")
def tui_cmd(config_path, registry_path, period, tables, schemas, json_out, json_summary, html_out):
    """Choose tables and compare interactively in the terminal."""
    from dwh_compare.tui.app import CompareApp
    from dwh_compare.tui.session import parse_period
    try:
        _validate_outputs(json_out, json_summary, html_out)
        config = load_config(config_path)
        selected = load_registry(registry_path).enabled_tables(
            only=list(tables) or None, schemas=list(schemas) or None)
        parse_period(period, config.period_timezone)
        if not selected:
            raise ValueError("No enabled tables matched the selection")
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    CompareApp(config=config, entries=selected, period=period,
               json_out=json_out, json_summary=json_summary, html_out=html_out).run()


@main.command("view")
@click.argument("report_path", type=click.Path(exists=True, dir_okay=False))
def view_cmd(report_path):
    """Browse a saved full JSON report offline (no database connections)."""
    from dwh_compare.tui.app import CompareApp
    try:
        report = read_report(report_path)
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    CompareApp(report=report).run()


@main.command("report")
@click.argument("report_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--html-out", required=True, type=click.Path(dir_okay=False))
def report_cmd(report_path, html_out):
    """Convert a saved full JSON report to HTML without database connections."""
    try:
        _validate_outputs(report_path, html_out)
        write_html(read_report(report_path), html_out)
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"HTML report: {html_out}")


@main.command("list-tables")
@click.option(
    "--registry",
    "-r",
    "registry_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option("--all", "show_all", is_flag=True)
def list_tables_cmd(registry_path: str, show_all: bool) -> None:
    """Show tables from the registry."""
    try:
        registry = load_registry(registry_path)
    except (ValueError, OSError) as exc:
        click.echo(f"Configuration error: {exc}", err=True)
        sys.exit(2)
    for t in registry.tables:
        if not show_all and not t.enabled:
            continue
        flag = "on " if t.enabled else "off"
        date_col = t.date_column or ("(auto)" if t.auto_date_column else "(unset)")
        click.echo(f"[{flag}] {t.full_name:40} date={date_col} mode={t.mode}")


if __name__ == "__main__":
    main()
