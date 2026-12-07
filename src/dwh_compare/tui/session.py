"""TUI session helpers, independent of the terminal framework."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

from dwh_compare.models import AppConfig, Period, RunReport, TableEntry, TableResult


def parse_period(value: str, timezone: str) -> Period | None:
    return None if value.strip().lower() == "all" else Period.parse(
        value, today=datetime.now(ZoneInfo(timezone)).date())


def period_label(period: Period | None) -> str:
    if period is None:
        return "all"
    return str(period.start) if period.start == period.end else f"{period.start}:{period.end}"


def read_report(path: str | Path) -> RunReport:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("results"), list):
        raise ValueError("Expected a full DWH Compare JSON report")
    if any(not isinstance(item, dict) or "samples" not in item or "duplicate_samples" not in item
           for item in raw["results"]):
        raise ValueError("A full report is required (use --json-out, not --json-summary)")
    report = RunReport.model_validate(raw)
    if len({r.table for r in report.results}) != len(report.results):
        raise ValueError("Report contains duplicate table labels")
    return report


def execute_comparison(config: AppConfig, entries: Sequence[TableEntry], period: Period | None,
                       stop: Event, on_start: Callable[[TableEntry], None],
                       on_result: Callable[[TableResult], None]) -> RunReport:
    # Import lazily so the saved report viewer never opens connections.
    from dwh_compare.comparator import run_comparison
    from dwh_compare.db import connect
    with (connect(config.source_db, config.statement_timeout_ms) as source,
          connect(config.target_db, config.statement_timeout_ms) as target):
        return run_comparison(source, target, entries, config, period,
                              on_start=on_start, on_result=on_result, should_stop=stop.is_set)


def display_status(result: TableResult) -> str:
    return {"ok": "PASS", "differ": "FAIL", "error": "ERROR",
            "skipped": "SKIP"}[result.status]
