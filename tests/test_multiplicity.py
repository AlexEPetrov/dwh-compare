"""Exact fingerprint counts survive the comparison -> JSON -> HTML path."""
from datetime import datetime, timezone

import pytest

from dwh_compare.diff import build_index, compare_indexes, resolve_key_and_payload, row_diff
from dwh_compare.html_report import render_html
from dwh_compare.models import DEFAULT_IGNORE_COLUMNS, RunReport, TableEntry, TableResult


def make_result(ns, nt, *, mode="multiset", limit=20):
    keys = ["contract"] if mode == "grouped_key" else []
    columns = ["price", "note"] if keys else ["contract", "price", "note"]
    key = '["C001"]' if keys else '[]'
    src = build_index([(key, "same")] * ns)
    tgt = build_index([(key, "same")] * nt)
    result = TableResult(table="mart.delivery", status="error", mode=mode,
                         schema_status="pass", compared_columns=columns, key_columns=keys,
                         ignored_columns=["rid", "rid_src"])
    plan = compare_indexes(src, tgt, result, limit)
    payload = ["450", None] if keys else ["C001", "450", None]
    result.samples = [row_diff(item, keys, columns,
                              {item.source_pair: payload} if item.source_pair else {},
                              {item.target_pair: payload} if item.target_pair else {})
                      for item in plan.samples]
    return result


def as_report(result):
    return RunReport(started_at=datetime(2026, 12, 9, tzinfo=timezone.utc), results=[result])


@pytest.mark.parametrize("ns,nt", [(3, 1), (1, 3), (5, 2), (0, 4), (4, 0)])
@pytest.mark.parametrize("mode", ["multiset", "grouped_key"])
def test_exact_totals_and_html(ns, nt, mode):
    result = make_result(ns, nt, mode=mode)
    sample, = result.samples
    assert (sample.source_occurrences, sample.target_occurrences, sample.count) == (ns, nt, abs(ns - nt))
    assert sample.status == ("missing_in_target" if ns > nt else "missing_in_source")
    assert (result.source_count, result.target_count, result.matched, result.values_differ) == (ns, nt, min(ns, nt), 0)
    assert (result.missing_in_target, result.missing_in_source) == (max(ns-nt, 0), max(nt-ns, 0))
    assert (sample.source_hash is not None) == (ns > nt)  # residual payload fetch unchanged
    assert (sample.target_hash is not None) == (nt > ns)
    report = as_report(result)
    original = report.model_dump_json()
    html = render_html(report)
    assert report.status == "FAIL" and report.exit_code() == 1
    assert report.model_dump_json() == original
    assert render_html(RunReport.model_validate_json(original)) == html
    assert html.count('<table class="missing multiplicity-rows">') == 1
    assert f'<td>SOURCE</td><td class="count-cell source-value">{ns}</td>' in html
    assert f'<td>TARGET</td><td class="count-cell target-value">{nt}</td>' in html
    assert f'{abs(ns-nt)} Only {"SOURCE" if ns > nt else "TARGET"} occurrences · {min(ns, nt)} matched' in html
    assert f'Fingerprint totals: SOURCE {ns} / TARGET {nt}' in html
    assert html.count('<table class="missing">') == 0
    assert '<span class="null">NULL</span>' in html
    if min(ns, nt) == 0:
        empty_side = 'SOURCE' if ns == 0 else 'TARGET'
        assert f'<td>{empty_side}</td><td class="count-cell {empty_side.lower()}-value">0</td><td><span class="absent">Absent row</span></td>' in html


def test_ignored_uuid_columns_and_automatic_multiset_fallback():
    entry = TableEntry(schema="mart", table="delivery", ignore_columns=["rid_src"])
    keys, columns = resolve_key_and_payload(["rid", "rid_src", "contract", "price"], entry,
                                            list(DEFAULT_IGNORE_COLUMNS), ["rid"])
    assert keys == [] and columns == ["contract", "price"]


def test_legacy_partial_and_inconsistent_evidence_falls_back():
    result = make_result(3, 1)
    raw = as_report(result).model_dump(mode="json")
    saved = raw["results"][0]["samples"][0]
    saved.pop("source_occurrences")
    saved.pop("target_occurrences")
    legacy = RunReport.model_validate(raw)
    assert legacy.results[0].samples[0].source_occurrences is None
    html = render_html(legacy)
    assert '<table class="missing multiplicity-rows">' not in html
    assert 'Only SOURCE · 2 saved occurrences' in html
    result.samples[0].target_occurrences = 2  # inconsistent with residual 2
    assert '<table class="missing multiplicity-rows">' not in render_html(as_report(result))
    result.samples[0].target_occurrences = 1
    result.samples[0].columns.pop()
    assert '<table class="missing multiplicity-rows">' not in render_html(as_report(result))


def test_equal_counts_and_sample_limit_unchanged():
    equal = make_result(3, 3)
    assert equal.status == "ok" and equal.matched == 3 and not equal.samples
    limited = make_result(5, 2, limit=0)
    assert limited.matched == 2 and limited.missing_in_target == 3 and not limited.samples
    assert '<table class="missing multiplicity-rows">' not in render_html(as_report(limited))


def test_per_fingerprint_not_table_totals_and_similarity_preserved():
    src = build_index([('[]', 'a')] * 3 + [('[]', 'b')] * 4 + [('[]', 'c')])
    tgt = build_index([('[]', 'a')] + [('[]', 'd')] * 2 + [('[]', 'c')])
    result = TableResult(table="t", status="error", mode="multiset", compared_columns=["product", "price"])
    plan = compare_indexes(src, tgt, result, 20)
    data = {('[]', 'a'): ['GAS', '450'], ('[]', 'b'): ['OIL', '100'], ('[]', 'd'): ['OIL', '101']}
    result.samples = [row_diff(item, [], result.compared_columns, data, data) for item in plan.samples]
    assert {(s.source_hash or s.target_hash): (s.source_occurrences, s.target_occurrences) for s in result.samples} == {
        'a': (3, 1), 'b': (4, 0), 'd': (0, 2)}
    html = render_html(as_report(result))
    assert html.count('<table class="missing multiplicity-rows">') == 1
    assert html.count('<table class="missing similar-rows">') == 1
    assert '<th scope="col">Residual count</th><th scope="col">SOURCE total</th><th scope="col">TARGET total</th>' in html
    assert '<tr><td>SOURCE</td><td>4</td><td>4</td><td>0</td>' in html
    assert '<tr><td>TARGET</td><td>2</td><td>0</td><td>2</td>' in html
    assert '<td class="varying-cell source-value">' in html and '<td class="varying-cell target-value">' in html
    assert '<tr><td>Only SOURCE</td><td>6</td><td>6</td></tr>' in html
    assert '<tr><td>Only TARGET</td><td>2</td><td>2</td></tr>' in html


def test_unique_key_changed_is_not_multiplicity():
    src = build_index([('["k"]', 'a')])
    tgt = build_index([('["k"]', 'b')])
    result = TableResult(table="t", status="error", mode="unique_key", key_columns=["k"])
    plan = compare_indexes(src, tgt, result, 20)
    item, = plan.samples
    diff = row_diff(item, ["k"], ["v"], {item.source_pair: ['1']}, {item.target_pair: ['2']})
    assert diff.status == "values_differ"
    assert diff.source_occurrences is diff.target_occurrences is None
