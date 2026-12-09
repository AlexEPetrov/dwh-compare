"""The HTML may group evidence, but cannot alter comparison-engine accounting."""
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
import json

import pytest

from dwh_compare.diff import build_index, compare_indexes, row_diff
from dwh_compare.html_report import _compact_samples, _similar_missing, render_html
from dwh_compare.models import RunReport, TableResult


KEYS = ["contract", "month", "product"]
PAYLOAD = ["volume", "price", "note"]
BASE = ("C001", "2026-11", "GAS", "1000", "450", None)


def changed_at(values, **changes):
    return tuple(changes.get(c, v) for c, v in zip(KEYS + PAYLOAD, values))


def result_for(source, target, *, keys=KEYS, payload=PAYLOAD, mode="unique_key", limit=20):
    """Real pure comparison path with canonical values, no DB or synthetic RowDiff logic."""
    records = {}
    def index(rows):
        indexed = []
        for values, count in rows:
            key = json.dumps(list(values[:len(keys)]), ensure_ascii=False)
            data = list(values[len(keys):])
            digest = json.dumps(data, ensure_ascii=False)  # exact identity token, not a collision test
            pair = (key, digest)
            records[pair] = data
            indexed.extend([pair] * count)
        return build_index(indexed)
    result = TableResult(table="mart.example", status="error", mode=mode, schema_status="pass",
                         key_columns=list(keys), compared_columns=list(payload))
    plan = compare_indexes(index(source), index(target), result, limit)
    result.samples = [row_diff(item, keys, payload, records, records) for item in plan.samples]
    return result


class Tables(HTMLParser):
    """Inspect the rendered cells and headers, not just CSS text or headings."""
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.table = self.row = self.cell = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self.table = {"classes": a.get("class", "").split(), "rows": []}
            self.tables.append(self.table)
        elif tag == "tr" and self.table is not None:
            self.row = []
            self.table["rows"].append(self.row)
        elif tag in ("td", "th") and self.row is not None:
            self.cell = {"text": "", "classes": a.get("class", "").split()}
            self.row.append(self.cell)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"] += data

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "tr":
            self.row = None
        elif tag == "table":
            self.table = None


def highlighted(table):
    headers, *rows = table["rows"]
    return [([h["text"].split()[0] for h, c in zip(headers, row) if "varying-cell" in c["classes"]],
             row[0]["text"]) for row in rows]


def assert_accounting_unchanged(result):
    report = RunReport(started_at=datetime(2026, 12, 9, tzinfo=timezone.utc), results=[result])
    before = report.model_dump_json()
    html = render_html(report)
    assert report.model_dump_json() == before
    assert render_html(RunReport.model_validate_json(before)) == html
    assert result.source_count == result.matched + result.values_differ + result.missing_in_target
    assert result.target_count == result.matched + result.values_differ + result.missing_in_source
    return _compact_samples(result)


@pytest.mark.parametrize("changes,expected,group", [
    ({"month": "2026-12"}, ["month"], "Same payload"),
    ({"month": "2026-12", "product": "OIL"}, ["month", "product"], "Same payload"),
    ({"contract": "C002", "month": "2026-12", "product": "OIL"}, KEYS, "Same payload"),
    ({"month": "2026-12", "price": "455"}, ["month", "price"], "Similar records"),
    ({"month": "2026-12", "note": "NULL"}, ["month", "note"], "Similar records"),
    ({"price": "455"}, ["price"], "Confirmed comparison-engine change"),
    ({"volume": "1200", "price": "455"}, ["volume", "price"], "Confirmed comparison-engine change"),
])
def test_compound_key_and_payload_matrix(changes, expected, group):
    r = result_for([(BASE, 1)], [(changed_at(BASE, **changes), 1)])
    compact = assert_accounting_unchanged(r)
    assert group in compact
    table, = [t for t in Tables(compact).tables if "similar-rows" in t["classes"]]
    assert highlighted(table) == [(expected, "SOURCE"), (expected, "TARGET")]
    assert [c["text"].split()[0] for c in table["rows"][0] if "KEY" in c["text"]] == KEYS
    for row in table["rows"][1:]:
        assert all(row[0]["text"].lower() + "-value" in c["classes"]
                   for c in row if "varying-cell" in c["classes"])
    if any(k in changes for k in KEYS):
        assert (r.missing_in_target, r.missing_in_source, r.values_differ) == (1, 1, 0)
        assert "no row pairing or identity inferred" in compact
        assert len(table["rows"][0]) == 4 + len(KEYS + PAYLOAD)
    else:
        assert (r.missing_in_target, r.missing_in_source, r.values_differ) == (0, 0, 1)
        assert "Unchanged payload was not saved" in compact
        assert len(table["rows"][0]) == 2 + len(KEYS) + len(expected)


def test_key_only_compound_table():
    r = result_for([(BASE[:3], 1)], [(('C001', '2026-12', 'GAS'), 1)], payload=[])
    compact = assert_accounting_unchanged(r)
    table, = Tables(compact).tables
    assert highlighted(table) == [(["month"], "SOURCE"), (["month"], "TARGET")]


def test_grouped_key_multiple_fields_and_unequal_residual_counts():
    r = result_for([(BASE, 3), (changed_at(BASE, price="460"), 2)],
                   [(changed_at(BASE, price="455", volume="2000"), 2)], mode="grouped_key")
    compact = assert_accounting_unchanged(r)
    assert "Same grouped key" in compact and "5 Only SOURCE / 2 Only TARGET" in compact
    table, = Tables(compact).tables
    assert highlighted(table) == [(["volume", "price"], "SOURCE"), (["volume", "price"], "SOURCE"),
                                  (["volume", "price"], "TARGET")]
    assert sorted(int(row[1]["text"]) for row in table["rows"][1:]) == [2, 2, 3]
    assert "no row pairing or identity inferred" in compact


def test_grouped_key_shared_fingerprint_first_then_other_groups():
    other = changed_at(BASE, contract="C002")
    r = result_for([(BASE, 3), (other, 1)], [(BASE, 1), (changed_at(other, price="455"), 1)], mode="grouped_key")
    compact = assert_accounting_unchanged(r)
    tables = Tables(compact).tables
    assert Counter(c for t in tables for c in t["classes"] if c != "missing") == {"multiplicity-rows": 1, "similar-rows": 1}
    assert "2 Only SOURCE occurrences · 1 matched" in compact
    assert r.matched == 1


def test_mixed_key_payload_many_to_many_no_pairing_and_counts():
    r = result_for([(BASE, 3), (changed_at(BASE, month="2026-10", price="460"), 1)],
                   [(changed_at(BASE, month="2026-12", price="455"), 2),
                    (changed_at(BASE, month="2027-01", price="465"), 1)], mode="grouped_key")
    compact = assert_accounting_unchanged(r)
    table, = Tables(compact).tables
    assert highlighted(table) == [(["month", "price"], side) for side in ("SOURCE", "SOURCE", "TARGET", "TARGET")]
    assert "4 Only SOURCE / 3 Only TARGET" in compact
    assert "no row pairing or identity inferred" in compact


def test_overlapping_mixed_groups_not_assigned_arbitrarily():
    r = result_for([(BASE, 1)], [(changed_at(BASE, month="2026-12", price="455"), 1),
                                (changed_at(BASE, product="OIL", volume="2000"), 1)])
    groups, rest, note = _similar_missing(r, r.samples)
    assert not groups and rest == r.samples and "Overlapping" in note
    compact = assert_accounting_unchanged(r)
    assert "Overlapping" in compact
    assert not any("similar-rows" in t["classes"] for t in Tables(compact).tables)


def test_ambiguous_stronger_projection_not_reassigned_to_weaker_group():
    r = result_for([(BASE, 1)], [(changed_at(BASE, month="2026-12"), 1),
                                (changed_at(BASE, contract="C003"), 1),
                                (changed_at(BASE, product="OIL", volume="2000"), 1)])
    groups, rest, note = _similar_missing(r, r.samples)
    assert not groups and rest == r.samples and "Overlapping" in note


def test_no_anchor_for_mixed_or_two_unkeyed_fields():
    r = result_for([(('C001', '450', 'GAS'), 1)], [(('C002', '455', 'GAS'), 1)], keys=['contract'], payload=['price', 'product'])
    assert not _similar_missing(r, r.samples)[0]
    r = result_for([(('C001', '450', 'GAS'), 1)], [(('C002', '455', 'GAS'), 1)], keys=[], payload=['contract', 'price', 'product'], mode='multiset')
    assert not _similar_missing(r, r.samples)[0]


def test_partial_payload_and_budget_keep_original_samples(monkeypatch):
    from dwh_compare import html_report
    r = result_for([(BASE, 1)], [(changed_at(BASE, month="2026-12", price="455"), 1)])
    monkeypatch.setattr(html_report, '_MAX_PROJECTION_CELLS', 80)  # one-field stage fits; two-field stage does not
    groups, rest, note = _similar_missing(r, r.samples)
    assert not groups and rest == r.samples and "Two-field diagnostics skipped" in note
    r.samples[0].columns.pop()
    compact = _compact_samples(r)
    assert 'Not saved' in compact and 'similar-rows' not in compact


def test_legacy_unknown_values_are_not_reconstructed():
    r = result_for([(BASE, 1)], [(changed_at(BASE, price="455"), 1)])
    r.samples[0].columns = []
    compact = _compact_samples(r)
    table, = Tables(compact).tables
    assert highlighted(table) == [([], "SOURCE"), ([], "TARGET")]
    assert "price" not in compact and "Unchanged payload was not saved" in compact
