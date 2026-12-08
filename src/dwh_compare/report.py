"""Human-readable and machine-readable reports; unchecked metrics remain null."""
from __future__ import annotations

import json
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from dwh_compare.models import RunReport, TableResult

console = Console()


def _metric(value: int | None) -> str:
    return "—" if value is None else str(value)


def print_report(report: RunReport) -> None:
    summary = report.summary
    period_s = f"{report.period.start} .. {report.period.end}" if report.period else "full table"
    console.rule("[bold]DWH Compare Report")
    console.print(f"Period: {period_s} ({report.period_timezone})", markup=False)
    console.print(f"Data coverage: {summary['data_checked']}/{summary['tables']}; "
                  f"ok={summary['ok']} differ={summary['differ']} error={summary['error']} skipped={summary['skipped']}",
                  markup=False)
    for label, snap in (("Source", report.source_snapshot), ("Target", report.target_snapshot)):
        if snap:
            console.print(f"{label}: {snap['database']} snapshot={snap['snapshot']} "
                          f"at {snap['transaction_time']}", markup=False)
    if report.shared_snapshot is True:
        console.print("SOURCE and TARGET share one read-only snapshot.", markup=False)
    overview = Table(show_header=True, header_style="bold")
    for name in ("Table", "Status", "Mode", "Schema", "Data"):
        overview.add_column(name)
    for name in ("Src", "Tgt", "Match", "Only src", "Only tgt", "≠ rows"):
        overview.add_column(name, justify="right")
    for r in report.results:
        style = {"ok": "green", "differ": "yellow", "error": "red", "skipped": "dim"}[r.status]
        overview.add_row(Text(r.table), Text(r.status, style=style), r.mode or "—", r.schema_status, r.data_status,
                         *(_metric(v) for v in (r.source_count, r.target_count, r.matched,
                                                r.missing_in_target, r.missing_in_source, r.values_differ)))
    console.print(overview)
    for r in report.results:
        if r.source_object and r.target_object and (r.source_object != r.target_object or r.table != r.source_object):
            console.print(f"{r.table}: SOURCE {r.source_object} → TARGET {r.target_object}", markup=False)
        for warning in r.warnings:
            console.print(f"WARNING {r.table}: {warning}", markup=False, style="yellow")
        if r.error:
            console.print(f"{r.status.upper()} {r.table}: {r.error}", markup=False)
        for item in r.schema_diffs:
            console.print(f"  schema {item.kind} {item.column or ''}: source={item.source!r} target={item.target!r}", markup=False)
        if r.source_duplicate_keys or r.target_duplicate_keys:
            console.print(f"  duplicate keys: source={r.source_duplicate_keys} target={r.target_duplicate_keys}; "
                          f"extra occurrences: {r.source_duplicate_rows}/{r.target_duplicate_rows}", markup=False)
            for sample in r.duplicate_samples:
                console.print(f"    {sample.key!r}: {sample.source_count}/{sample.target_count}", markup=False)
        if r.column_diff_counts:
            changed = sorted(((c, n) for c, n in r.column_diff_counts.items() if n), key=lambda x: (-x[1], x[0]))
            if changed:
                console.print(f"  Changed columns (all changed unique-key rows): {changed}", markup=False)
        if r.samples:
            _print_samples(r)
    style = {"PASS": "green", "FAIL": "red", "ERROR": "red", "INCOMPLETE": "yellow"}[report.status]
    console.print(Text(f"RESULT: {report.status}", style=f"bold {style}"))


def _print_samples(result: TableResult) -> None:
    console.print(f"Diffs {result.table}:", markup=False)
    for sample in result.samples:
        key_s = ", ".join(f"{k}={v!r}" for k, v in sample.key.items())
        console.print(f"  • {sample.status} ×{sample.count} {key_s}", markup=False)
        for col in sample.columns:
            source = repr(col.source) if sample.status != "missing_in_source" else "<absent row>"
            target = repr(col.target) if sample.status != "missing_in_target" else "<absent row>"
            console.print(f"      {col.column}: source={source} target={target}", markup=False)


def write_json(report: RunReport, path: str | Path) -> None:
    Path(path).write_text(report.model_dump_json(indent=2), encoding="utf-8")


def write_json_summary(report: RunReport, path: str | Path) -> None:
    payload = report.model_dump(mode="json", exclude={"results"})
    payload["results"] = []
    for r in report.results:
        item = r.model_dump(mode="json", exclude={"samples", "duplicate_samples"})
        item["sample_count"] = len(r.samples)
        item["duplicate_sample_count"] = len(r.duplicate_samples)
        payload["results"].append(item)
    Path(path).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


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
