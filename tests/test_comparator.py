import json
from dwh_compare.diff import build_index, compare_indexes, row_diff
from dwh_compare.models import TableResult


def idx(*rows):
    return build_index((json.dumps([key]), digest) for key, digest in rows)


def test_maps_ok():
    m = idx(("1", "h1"), ("2", "h2"))
    r = TableResult(table="t", status="error", mode="unique_key", key_columns=["id"])
    plan = compare_indexes(m, m, r, 10)
    assert r.status == "ok" and r.matched == r.source_count == r.target_count == 2
    assert not plan.samples and not plan.changed


def test_maps_differ_and_sample_limit_per_category():
    src = idx(("1", "aaa"), ("2", "bbb"))
    tgt = idx(("1", "aXX"), ("3", "ccc"))
    r = TableResult(table="t", status="error", mode="unique_key", key_columns=["id"])
    plan = compare_indexes(src, tgt, r, 1)
    assert (r.status, r.values_differ, r.missing_in_target, r.missing_in_source) == ("differ", 1, 1, 1)
    assert {s.status for s in plan.samples} == {"values_differ", "missing_in_target", "missing_in_source"}
    assert len(plan.changed) == 1
    item = plan.changed[0]
    d = row_diff(item, ["id"], ["amount", "status"],
                 {item.source_pair: ["10", "ok"]}, {item.target_pair: ["11", "ok"]})
    assert [c.column for c in d.columns] == ["amount"]


def test_duplicate_keys_never_disappear():
    src = idx(("1", "aaa"))
    tgt = idx(("1", "zzz"), ("1", "aaa"))
    r = TableResult(table="t", status="error", mode="unique_key", key_columns=["id"])
    compare_indexes(src, tgt, r, 10)
    assert (r.status, r.data_status) == ("differ", "invalid_key")
    assert (r.source_count, r.target_count, r.target_duplicate_rows) == (1, 2, 1)
    assert r.matched is None


def test_grouped_multiset_retains_multiplicity_and_no_arbitrary_pairing():
    src = idx(("1", "aaa"), ("1", "aaa"), ("1", "bbb"))
    tgt = idx(("1", "aaa"), ("1", "ccc"))
    r = TableResult(table="t", status="error", mode="grouped_key", key_columns=["id"])
    plan = compare_indexes(src, tgt, r, 10)
    assert (r.matched, r.missing_in_target, r.missing_in_source, r.values_differ) == (1, 2, 1, 0)
    assert not plan.changed and r.source_duplicate_rows == 2


def test_multiset_empty_key_and_null_values():
    src = build_index([("[]", "a"), ("[]", "a")])
    tgt = build_index([("[]", "a")])
    r = TableResult(table="t", status="error", mode="multiset")
    plan = compare_indexes(src, tgt, r, 10)
    assert (r.source_count, r.target_count, r.matched, r.missing_in_target) == (2, 1, 1, 1)
    assert not r.source_duplicate_keys
    item = plan.samples[0]
    d = row_diff(item, [], ["v"], {item.source_pair: [None]}, {})
    assert d.columns[0].source is None and d.status == "missing_in_target"


def test_nullable_key_and_zero_sample_limit():
    src = idx((None, "a"), ("1", "b"))
    tgt = idx((None, "c"), ("1", "b"))
    r = TableResult(table="t", status="error", mode="unique_key", key_columns=["id"])
    plan = compare_indexes(src, tgt, r, 0)
    assert r.values_differ == 1 and not plan.samples and len(plan.changed) == 1
