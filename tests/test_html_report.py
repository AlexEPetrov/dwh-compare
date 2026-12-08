"""HTML output uses the canonical report; no database needed for rendering."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import os
from pathlib import Path

import pytest

from dwh_compare.html_report import render_html, write_html
from dwh_compare.models import ColumnDiff, DuplicateKey, Period, RowDiff, RunReport, SchemaDiff, TableResult
from dwh_compare.report import read_report, write_json, write_json_summary


def sample_report():
    now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    changed = TableResult(table="mart.orders", status="differ", mode="unique_key",
        schema_status="pass", data_status="fail", source_count=5, target_count=5, matched=1,
        values_differ=3, missing_in_source=1, missing_in_target=1,
        key_columns=["order_nk"], compared_columns=["price", "currency", "note"],
        ignored_columns=["id"], skipped_columns=["location"], warnings=["Unsupported type: point"],
        column_diff_counts={"price": 2, "currency": 1, "note": 1}, date_column="created_at",
        where="active = true", duration_seconds=0.23, samples=[
            RowDiff(status="values_differ", key={"order_nk": "1024"}, columns=[
                ColumnDiff(column="price", source="1500.00", target="1510.00"),
                ColumnDiff(column="note", source=None, target="NULL")]),
            RowDiff(status="missing_in_target", key={"order_nk": "1025"}, columns=[
                ColumnDiff(column="note", source="", target=None)]),
            RowDiff(status="missing_in_source", key={"order_nk": "1026"}, columns=[
                ColumnDiff(column="note", source=None, target="<script>alert(1)</script>")]),
        ])
    clean = TableResult(table="mart.customers", status="ok", mode="unique_key",
        schema_status="pass", data_status="pass", source_count=10, target_count=10, matched=10,
        values_differ=0, missing_in_source=0, missing_in_target=0)
    schema = TableResult(table="mart.schema_change", status="differ", schema_status="fail",
        schema_diffs=[SchemaDiff(kind="column_definition", column="amount",
            source={"formatted_type": "numeric(10,2)"}, target={"formatted_type": "numeric(12,3)"})])
    duplicates = TableResult(table="mart.duplicates", status="differ", mode="unique_key",
        schema_status="pass", data_status="invalid_key", source_count=2, target_count=1,
        source_duplicate_keys=1, source_duplicate_rows=1,
        duplicate_samples=[DuplicateKey(key={"contract": "C001"}, source_count=2, target_count=1)],
        error="Business key is not unique")
    skipped = TableResult(table="mart.not_checked", status="skipped", error="No explicit date column")
    return RunReport(started_at=now, finished_at=now, period=Period.parse("2026-12-07"),
        source_snapshot={"database": "dwh_prod", "snapshot": "1:1:", "transaction_time": now.isoformat()},
        target_snapshot={"database": "dwh_test", "snapshot": "2:2:", "transaction_time": now.isoformat()},
        results=[changed, clean, schema, duplicates, skipped])


class Scan(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tags, self.ids, self.text, self.links = [], [], [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append(tag)
        if "id" in a:
            self.ids.append(a["id"])
        if "href" in a:
            self.links.append(a["href"])
        assert "src" not in a
        assert not any(k.startswith("on") for k in a)

    def handle_data(self, data):
        self.text.append(data)


def test_html_full_report_and_example_artifact(tmp_path):
    report = sample_report()
    original = report.model_dump_json()
    output = tmp_path / "report.html"
    write_html(report, output)
    html = output.read_text(encoding="utf-8")
    assert report.model_dump_json() == original
    assert html == render_html(report)
    scan = Scan(html)
    assert scan.tags.count("script") == 1
    assert len(scan.ids) == len(set(scan.ids))
    assert all(link.startswith("#") and link[1:] in scan.ids for link in scan.links)
    for token in ("mart.orders", "mart.customers", "INCOMPLETE", "1510.00", "C001", "active = true",
                  "numeric(12,3)", "Unsupported type: point", "No explicit date column", "Saved examples only",
                  "<script>alert(1)</script>", "dwh_prod", "dwh_test", "2026-12-07"):
        assert token in "".join(scan.text)
    assert '<span class="null">NULL</span>' in html
    assert '<code class="value">&quot;NULL&quot;</code>' in html
    assert '<code class="value">&quot;&quot;</code>' in html
    assert '<span class="absent">Absent row</span>' in html
    assert '<tr><td>Changed</td><td>1</td><td>3</td></tr>' in html
    assert '<tr><td>Only SOURCE</td><td>1</td><td>1</td></tr>' in html
    assert '<script>alert(1)</script>' not in html
    assert 'unsafe-inline' not in html
    assert '<details id="table-1" class="table-detail" open>' in html
    assert '<details id="table-2" class="table-detail">' in html
    # Existing CI uploads this directory; publish only this synthetic report.
    if artifact_dir := os.getenv("DWH_COMPARE_E2E_ARTIFACTS"):
        path = Path(artifact_dir) / "comparison-report.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        write_html(report, path)


def test_html_unchecked_empty_and_escaped_metadata():
    report = sample_report()
    report.results = [TableResult(table='bad"><img src=x>', status="error", error="<iframe>"),
        TableResult(table="empty", status="ok", schema_status="pass", data_status="pass",
                    source_count=0, target_count=0, matched=0, values_differ=0,
                    missing_in_source=0, missing_in_target=0)]
    report.source_snapshot = {"database": "<svg onload=alert(1)>", "password": "never export"}
    html = render_html(report)
    scan = Scan(html)
    assert not {"img", "svg", "iframe"} & set(scan.tags)
    assert "never export" not in html
    assert 'No rows matched the comparison scope (0/0)' in html
    assert '<td>—</td>' in html
    assert '<span class="badge error">ERROR</span>' in html
    report.results = []
    assert '<span class="badge incomplete">INCOMPLETE</span>' in render_html(report)


def test_grouped_samples_preserve_multiplicity():
    r = TableResult(table="grouped", status="differ", mode="grouped_key", data_status="fail",
        source_count=4, target_count=1, matched=1, values_differ=0, missing_in_target=3, missing_in_source=0,
        samples=[RowDiff(status="missing_in_target", key={"k": "a"}, count=2,
                        columns=[ColumnDiff(column="value", source="10")])])
    report = sample_report()
    report.results = [r]
    html = render_html(report)
    assert '<tr><td>Only SOURCE</td><td>2</td><td>3</td></tr>' in html
    assert 'Row differences (examples: 1)' in html
    assert 'Column-level totals are not available' in html


def test_full_json_roundtrip_and_summary_rejection(tmp_path):
    report = sample_report()
    full, summary = tmp_path / "report.json", tmp_path / "summary.json"
    write_json(report, full)
    write_json_summary(report, summary)
    assert render_html(read_report(full)) == render_html(report)
    with pytest.raises(ValueError, match="full report"):
        read_report(summary)


def test_cli_offline_export_and_run(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from click.testing import CliRunner
    from dwh_compare import cli
    report = sample_report()
    full, summary = tmp_path / "report.json", tmp_path / "summary.json"
    html = tmp_path / "out.html"
    write_json(report, full)
    write_json_summary(report, summary)
    def forbidden(*args, **kwargs):
        pytest.fail("Offline report must not connect to a database")
    monkeypatch.setattr(cli, "connect_pair", forbidden)
    runner = CliRunner()
    result = runner.invoke(cli.main, ["report", str(full), "--html-out", str(html)])
    assert result.exit_code == 0, result.output
    assert html.read_text(encoding="utf-8") == render_html(report)
    result = runner.invoke(cli.main, ["report", str(summary), "--html-out", str(html)])
    assert result.exit_code != 0 and "full report" in result.output
    result = runner.invoke(cli.main, ["report", str(full), "--html-out", str(full)])
    assert result.exit_code != 0 and read_report(full).status == report.status
    config, registry = tmp_path / "config.yaml", tmp_path / "registry.yaml"
    config.write_text("server: {user: readonly}\nsource_database: prod\ntarget_database: test\n")
    registry.write_text("tables: [{schema: mart, table: orders}]\n")
    monkeypatch.setattr(cli, "connect_pair", lambda *_: nullcontext((object(), object())))
    monkeypatch.setattr(cli, "run_comparison", lambda *_: report)
    result = runner.invoke(cli.main, ["run", "-c", str(config), "-r", str(registry), "-p", "all",
                                     "--json-out", str(full), "--html-out", str(html)])
    assert result.exit_code == report.exit_code(), result.output
    assert html.read_text(encoding="utf-8") == render_html(read_report(full))
