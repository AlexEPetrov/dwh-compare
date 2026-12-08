"""Compare registered tables in consistent per-database snapshots."""
from __future__ import annotations

import logging
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
from time import monotonic
from typing import Callable, Sequence

from psycopg2.extensions import connection as PgConnection

from dwh_compare.db import (
    fetch_payloads, list_column_specs, list_primary_key, load_index, snapshot_info,
    table_savepoint,
)
from dwh_compare.diff import compare_indexes, pick_date_column, resolve_key_and_payload, row_diff
from dwh_compare.diff import schema_diffs, unsupported_columns
from dwh_compare.models import DEFAULT_DATE_CANDIDATES, AppConfig, Period, RunReport, TableEntry, TableResult

logger = logging.getLogger(__name__)


def compare_table(source_conn: PgConnection, target_conn: PgConnection, entry: TableEntry,
                  config: AppConfig, period: Period | None) -> TableResult:
    result = TableResult(table=entry.display_name, status="error", where=entry.where,
                         source_object=entry.full_name, target_object=entry.target_full_name)
    started = monotonic()
    try:
        with ExitStack() as stack:
            stack.enter_context(table_savepoint(source_conn))
            if target_conn is not source_conn:
                stack.enter_context(table_savepoint(target_conn))
            _compare_table(source_conn, target_conn, entry, config, period, result)
    except Exception as exc:
        logger.exception("Failed comparing %s → %s", entry.full_name, entry.target_full_name)
        result.status = "error"
        result.data_status = "not_checked"
        result.error = str(exc)
    finally:
        result.duration_seconds = round(monotonic() - started, 3)
    return result


def _compare_table(source_conn: PgConnection, target_conn: PgConnection, entry: TableEntry,
                   config: AppConfig, period: Period | None, result: TableResult) -> None:
    target_entry = entry.for_target()
    source = list_column_specs(source_conn, entry)
    target = list_column_specs(target_conn, target_entry)
    if not source:
        raise ValueError(f"Table not found or no columns visible on source: {entry.full_name}")
    if not target:
        raise ValueError(f"Table not found or no columns visible on target: {entry.target_full_name}")
    src_pk = list_primary_key(source_conn, entry)
    tgt_pk = list_primary_key(target_conn, target_entry)
    ignored = entry.effective_ignore(config.ignore_columns)
    result.ignored_columns = sorted(c for c in source.keys() | target.keys() if c.lower() in ignored)
    raw_keys = [] if entry.mode == "multiset" else (entry.keys if entry.keys is not None else src_pk)
    # An entirely ignored automatic PK already falls back to multiset; do not
    # treat it as required. Never remove part of a key due to type support.
    active_keys = list(raw_keys)
    if entry.mode == "auto" and entry.keys is None and all(k.lower() in ignored for k in raw_keys):
        active_keys = []
    required = list(entry.keys or [])
    if entry.date_column:
        required.append(entry.date_column)
    active_date = entry.date_column if period is not None else None
    if period is not None and not active_date and entry.auto_date_column:
        candidates = [c for c in DEFAULT_DATE_CANDIDATES if c in source]
        if len(candidates) == 1:
            active_date = candidates[0]
    type_required = set(active_keys) | ({active_date} if active_date else set())
    skipped = unsupported_columns(source, target, ignored, type_required)
    result.skipped_columns = sorted(skipped)
    result.warnings = list(skipped.values())
    for warning in result.warnings:
        logger.warning("%s: %s", entry.full_name, warning)
    # Unsupported payload is omitted symmetrically, including its schema
    # definition. Supported columns and PK definitions are still checked.
    checked_source = {c: spec for c, spec in source.items() if c not in skipped}
    checked_target = {c: spec for c, spec in target.items() if c not in skipped}
    result.schema_diffs = schema_diffs(checked_source, checked_target, ignored, src_pk, tgt_pk, required)
    result.schema_status = "fail" if result.schema_diffs else "pass"
    if result.schema_diffs:
        result.status = "differ"
        result.error = "Schema differs; data comparison not executed"
        return

    # A typo in an include override must not silently remove coverage.
    missing_includes = {c.lower() for c in entry.include_columns} - {c.lower() for c in source}
    if missing_includes:
        raise ValueError(f"Unknown include_columns: {sorted(missing_includes)}")
    blocked = sorted(type_required & skipped.keys())
    if blocked:
        result.status = "skipped"
        result.key_columns = active_keys
        result.date_column = active_date
        result.error = f"Unsupported required key or period column(s): {blocked}; cannot compare without changing scope"
        return
    if skipped and not active_keys and not any(c.lower() not in ignored and c not in skipped for c in source):
        result.status = "skipped"
        result.error = "No comparable columns remain after skipping unsupported types"
        return
    keys, payload = resolve_key_and_payload(list(source), entry, config.ignore_columns, raw_keys)
    payload = [c for c in payload if c not in skipped]
    date_col = pick_date_column(entry, list(source)) if period is not None or entry.date_column else None
    result.mode = entry.mode if entry.mode != "auto" else ("unique_key" if keys else "multiset")
    result.key_columns = keys
    result.compared_columns = payload
    result.date_column = date_col
    if period is not None and date_col is None:
        result.status = "skipped"
        result.error = "No explicit date column (set date_column, opt in to auto_date_column, or use -p all)"
        return
    if date_col and date_col not in skipped and (date_col not in target or source[date_col] != target[date_col]):
        raise ValueError(f"Incompatible date column on source/target: {date_col}")
    logger.info("Comparing %s → %s mode=%s keys=%s payload=%d date=%s",
                entry.full_name, entry.target_full_name, result.mode, keys, len(payload), date_col)
    def args(physical_entry, specs):
        return (physical_entry, keys, payload, specs, period, date_col, config.period_timezone, config.fetch_size)
    src = load_index(source_conn, *args(entry, source))
    tgt = load_index(target_conn, *args(target_entry, target))
    plan = compare_indexes(src, tgt, result, config.sample_limit)
    if result.data_status == "invalid_key":
        return
    # Full per-column counts for changed unique-key rows, plus bounded examples for all categories.
    requests = set(plan.samples) | set(plan.changed)
    src_pairs = {r.source_pair for r in requests if r.source_pair is not None}
    tgt_pairs = {r.target_pair for r in requests if r.target_pair is not None}
    src_rows = fetch_payloads(source_conn, *args(entry, source), src_pairs)
    tgt_rows = fetch_payloads(target_conn, *args(target_entry, target), tgt_pairs)
    if result.mode == "unique_key":
        counts = Counter({c: 0 for c in payload})
        for request in plan.changed:
            diff = row_diff(request, keys, payload, src_rows, tgt_rows)
            counts.update(c.column for c in diff.columns)
        result.column_diff_counts = dict(counts)
    result.samples = [row_diff(request, keys, payload, src_rows, tgt_rows) for request in plan.samples]


def run_comparison(source_conn: PgConnection, target_conn: PgConnection, tables: Sequence[TableEntry],
                   config: AppConfig, period: Period | None, *,
                   on_start: Callable[[TableEntry], None] | None = None,
                   on_result: Callable[[TableResult], None] | None = None,
                   should_stop: Callable[[], bool] | None = None) -> RunReport:
    """One shared snapshot or a snapshot pair per run; notify observers of results."""
    started_at = datetime.now(timezone.utc)
    shared = source_conn is target_conn
    source_snapshot = snapshot_info(source_conn)
    report = RunReport(started_at=started_at, period=period,
                       period_timezone=config.period_timezone, shared_snapshot=shared,
                       source_snapshot=source_snapshot,
                       target_snapshot=source_snapshot if shared else snapshot_info(target_conn))
    for entry in tables:
        if should_stop is not None and should_stop():
            result = TableResult(table=entry.display_name, status="skipped",
                                 error="Cancelled before table comparison", where=entry.where,
                                 source_object=entry.full_name, target_object=entry.target_full_name)
        else:
            if on_start is not None:
                on_start(entry)
            result = compare_table(source_conn, target_conn, entry, config, period)
        report.results.append(result)
        if on_result is not None:
            on_result(result)
    report.finished_at = datetime.now(timezone.utc)
    return report
