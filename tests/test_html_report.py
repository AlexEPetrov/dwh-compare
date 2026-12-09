"""HTML output uses the canonical report; no database needed for rendering."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import os
from pathlib import Path

import pytest

from dwh_compare.html_report import _group_missing, render_html, write_html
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
        results=[changed, clean, schema, duplicates, skipped, key_change_example(), multiset_example(), multiplicity_example(), mixed_change_example()])


def key_change_example():
    """Equal non-key values are evidence of a group, never a match."""
    def missing(status, contract, day, payload, count=1):
        return RowDiff(status=status, count=count, key={"contract": contract, "date": day},
                       columns=[ColumnDiff(column=k, **{"source" if status == "missing_in_target" else "target": v})
                                for k, v in payload.items()])

    gas = {"volume": "1000", "price": "450", "currency": "RUB", "note": None}
    oil = {"volume": "2000", "price": "710", "currency": "USD", "note": ""}
    return TableResult(table="mart.contracts", status="differ", mode="unique_key", schema_status="pass",
        data_status="fail", source_count=102, target_count=102, matched=99, values_differ=0,
        missing_in_target=3, missing_in_source=3, key_columns=["contract", "date"],
        compared_columns=list(gas), samples=[
            missing("missing_in_target", "C001", "2026-12-07", gas),
            missing("missing_in_source", "C001", "2026-12-08", gas),
            missing("missing_in_target", "C002", "2026-12-07", oil),
            missing("missing_in_target", "C003", "2026-12-07", oil),
            missing("missing_in_source", "C002", "2026-12-08", oil),
            missing("missing_in_source", "C003", "2026-12-08", oil),
        ])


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
    assert html.count('class="table-detail" open>') == 1
    assert '<details id="table-6" class="table-detail" open>' in html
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


def test_compact_groups_identical_complete_payload_without_pairing():
    r = key_change_example()
    original = r.model_dump_json()
    groups, rest = _group_missing(r)
    assert [len(g) for g in groups] == [2, 4]
    assert not rest
    # Counts are occurrences, not just the number of examples or inferred matches.
    r.samples[2].count = 7
    groups, rest = _group_missing(r)
    assert sum(s.count for s in groups[1] if s.status == "missing_in_target") == 8
    r.samples[2].count = 1
    report = sample_report()
    report.results = [r]
    html = render_html(report)
    assert r.model_dump_json() == original
    assert html.count("Same payload · 4 fields") == 2
    assert "1 Only SOURCE / 1 Only TARGET occurrences" in html
    assert "2 Only SOURCE / 2 Only TARGET occurrences" in html
    assert 'contract <span class="key-label">KEY</span>' in html
    assert 'date <span class="key-label">KEY</span> <span class="varying-label">≠</span>' in html
    assert "no row pairing or identity inferred" in html
    assert "Equal complete non-key values; keys vary." in html
    assert '<tr><td>Only SOURCE</td><td>3</td><td>3</td></tr>' in html
    assert '<tr><td>Only TARGET</td><td>3</td><td>3</td></tr>' in html
    assert html.count('<table class="missing similar-rows">') == 2
    assert html.count('<article class="filter-example"') == 8  # 2 groups + 6 original examples
    assert 'Detailed · original examples' in html


def test_groups_refuse_partial_empty_unkeyed_or_different_payloads():
    r = key_change_example()
    r.samples = r.samples[:2]
    # A forged/common digest must not create a group with unequal values.
    r.samples[0].source_hash = r.samples[1].target_hash = "same"
    r.samples[1].columns[-1].target = "NULL"
    assert _group_missing(r) == ([], r.samples)
    r.samples[1].columns[-1].target = ""
    assert _group_missing(r) == ([], r.samples)
    r.samples[1].columns[-1].target = None
    assert len(_group_missing(r)[0]) == 1
    r.samples[1].columns.pop()
    assert _group_missing(r) == ([], r.samples)
    r.samples[0].columns = r.samples[1].columns = []
    r.compared_columns = []
    assert _group_missing(r) == ([], r.samples)
    r = key_change_example()
    r.key_columns = []
    assert _group_missing(r) == ([], r.samples)


def test_groups_escaping_and_unequal_multiplicity():
    r = key_change_example()
    r.samples = r.samples[:2]
    r.samples[0].count = 9
    r.samples[0].key["date"] = '" onmouseover="bad'
    r.samples[0].columns[0].source = r.samples[1].columns[0].target = "<img src=x>"
    report = sample_report()
    report.results = [r]
    html = render_html(report)
    scan = Scan(html)
    assert "img" not in scan.tags
    assert "9 Only SOURCE / 1 Only TARGET occurrences" in html
    assert "<img src=x>" in "".join(scan.text)
    assert not any(x == "<img src=x>" for x in scan.tags)


def test_focus_first_issue_and_empty_warning():
    report = sample_report()
    report.results = [TableResult(table="empty", status="ok", data_status="pass", source_count=0, target_count=0),
                      TableResult(table="error", status="error", error="failed"),
                      TableResult(table="clean", status="ok", data_status="pass", source_count=1, target_count=1)]
    html = render_html(report)
    assert html.count('class="table-detail" open>') == 1
    assert '<details id="table-2" class="table-detail" open>' in html
    assert 'id="problems" checked' in html
    assert 'data-detail="table-1" data-problem="true"' in html
    assert 'data-detail="table-3" data-problem="false"' in html
    assert '<details class="run-meta">' in html
    assert 'Empty selection (0/0)' in html
    report.results = [report.results[-1]]
    assert 'id="problems" checked' not in render_html(report)


def multiset_example(source=None, target=None):
    if source is None:
        source = [("GAS", "1000", "450", None, 1)]
    if target is None:
        target = [("GAS", "1000", "455", None, 1)]
    columns = ["product", "volume", "price", "note"]
    samples = [RowDiff(status=status, count=row[-1], columns=[
        ColumnDiff(column=c, **{side: v}) for c, v in zip(columns, row[:-1])])
        for status, side, rows in (("missing_in_target", "source", source),
                                   ("missing_in_source", "target", target)) for row in rows]
    ns, nt = sum(r[-1] for r in source), sum(r[-1] for r in target)
    return TableResult(table="mart.prices_without_key", status="differ", mode="multiset",
        schema_status="pass", data_status="fail", source_count=ns, target_count=nt,
        matched=0, values_differ=0, missing_in_target=ns, missing_in_source=nt,
        compared_columns=columns, samples=samples)


def test_multiset_horizontal_similarity_highlights_only_varying_cells():
    r = multiset_example()
    report = sample_report()
    report.results = [r]
    original = report.model_dump_json()
    html = render_html(report)
    assert report.model_dump_json() == original
    assert 'Similar records · 1 differing field · 3 identical fields' in html
    assert 'Varying column: <code>price</code>' in html
    assert '<table class="missing similar-rows">' in html
    assert '<td class="varying-cell source-value"><code class="value">&quot;450&quot;</code></td>' in html
    assert '<td class="varying-cell target-value"><code class="value">&quot;455&quot;</code></td>' in html
    assert html.count('<td class="varying-cell ') == 2
    assert '<tr><td>Changed</td><td>0</td><td>0</td></tr>' in html
    assert '<tr><td>Only SOURCE</td><td>1</td><td>1</td></tr>' in html
    assert '<tr><td>Only TARGET</td><td>1</td><td>1</td></tr>' in html
    assert 'no row pairing or identity inferred' in html
    assert html.count('<table class="missing">') == 0
    assert 'Detailed · original examples' in html
    Scan(html)


def test_multiset_similarity_group_preserves_all_occurrences_and_null():
    from dwh_compare.html_report import _similar_missing
    r = multiset_example(source=[("GAS", "1000", None, "", 4), ("GAS", "1000", "460", "", 2)],
                         target=[("GAS", "1000", "NULL", "", 3), ("GAS", "1000", "465", "", 1)])
    groups, rest, note = _similar_missing(r, r.samples)
    assert groups == [(("price",), r.samples)] and not rest and not note
    report = sample_report()
    report.results = [r]
    html = render_html(report)
    assert '6 Only SOURCE / 4 Only TARGET occurrences' in html
    assert '<td class="varying-cell source-value"><span class="null">NULL</span></td>' in html
    assert '<td class="varying-cell target-value"><code class="value">&quot;NULL&quot;</code></td>' in html
    assert html.count('<td class="varying-cell ') == 4


def test_multiset_similarity_refuses_overlap_incomplete_and_equal_rows(monkeypatch):
    from dwh_compare import html_report
    group = html_report._similar_missing
    r = multiset_example(target=[("GAS", "1000", "455", None, 1), ("GAS", "2000", "450", None, 1)])
    groups, rest, note = group(r, r.samples)
    assert not groups and rest == r.samples and 'Overlapping' in note
    r = multiset_example()
    r.samples[1].columns.pop()
    assert group(r, r.samples) == ([], r.samples, "")
    r = multiset_example(target=[("GAS", "1000", "450", None, 1)])
    assert group(r, r.samples) == ([], r.samples, "")
    r = multiset_example(target=[("OIL", "1000", "455", None, 1)])
    assert group(r, r.samples) == ([], r.samples, "")
    r = multiset_example()
    monkeypatch.setattr(html_report, "_MAX_PROJECTION_CELLS", 1)
    groups, rest, note = group(r, r.samples)
    assert not groups and rest == r.samples and 'work limit' in note


def test_multiset_similarity_escapes_values_and_keeps_unrelated_examples():
    r = multiset_example(target=[("GAS", "1000", '<img src=x>', None, 1), ("OIL", "500", "900", "other", 1)])
    report = sample_report()
    report.results = [r]
    html = render_html(report)
    assert html.count('<table class="missing similar-rows">') == 1
    assert html.count('<table class="missing">') == 1
    assert 'Only TARGET · 1 saved occurrences' in html
    assert 'img' not in Scan(html).tags
    assert '&lt;img src=x&gt;' in html


def multiplicity_example():
    """Published example: three loads versus one, technical UUIDs excluded."""
    from dwh_compare.diff import build_index, compare_indexes, row_diff
    result = TableResult(table="mart.delivery_loads", status="error", mode="multiset",
        schema_status="pass", compared_columns=["contract", "product", "volume", "price"],
        ignored_columns=["rid", "rid_src"])
    pair = ('[]', 'same-payload')
    plan = compare_indexes(build_index([pair] * 3), build_index([pair]), result, 20)
    result.samples = [row_diff(item, [], result.compared_columns,
                               {pair: ["C001", "GAS", "1000", "450"]}, {})
                      for item in plan.samples]
    return result


def mixed_change_example():
    """Published compound-key example with one key and one payload difference."""
    r = key_change_example()
    r.table = "mart.contracts_mixed_change"
    r.samples = r.samples[:2]
    r.source_count = r.target_count = 1
    r.matched = 0
    r.missing_in_target = r.missing_in_source = 1
    r.samples[1].columns[1].target = "455"
    return r
