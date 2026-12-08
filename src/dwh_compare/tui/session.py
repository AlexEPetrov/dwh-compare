"""TUI session helpers, independent of the terminal framework."""
from __future__ import annotations

from datetime import datetime
from threading import Event
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

from dwh_compare.models import AppConfig, Period, RunReport, TableEntry, TableResult
from dwh_compare.report import read_report  # Re-export for offline viewer consumers.


def parse_period(value: str, timezone: str) -> Period | None:
    return None if value.strip().lower() == "all" else Period.parse(
        value, today=datetime.now(ZoneInfo(timezone)).date())


def period_label(period: Period | None) -> str:
    if period is None:
        return "all"
    return str(period.start) if period.start == period.end else f"{period.start}:{period.end}"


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
