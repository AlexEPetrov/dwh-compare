"""Standalone, offline HTML presentation of the existing comparison report."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from typing import Any

from dwh_compare.models import RowDiff, RunReport, TableResult


_STATUS = {"ok": "PASS", "differ": "FAIL", "error": "ERROR", "skipped": "SKIP"}
_KINDS = {"values_differ": "Changed", "missing_in_target": "Only SOURCE",
          "missing_in_source": "Only TARGET"}


def _text(value: Any) -> str:
    return escape(str(value), quote=True)


def _metric(value: Any) -> str:
    return "—" if value is None else _text(value)


def _value(value: Any, absent: bool = False) -> str:
    if absent:
        return '<span class="absent">Absent row</span>'
    if value is None:
        return '<span class="null">NULL</span>'
    if isinstance(value, str):
        # Quotes distinguish strings such as "NULL" from SQL NULL and expose empty strings.
        return '<code class="value">' + _text(json.dumps(value, ensure_ascii=False)) + '</code>'
    return '<code class="value">' + _text(json.dumps(value, ensure_ascii=False, default=str)) + '</code>'


def _key(key: dict) -> str:
    return ", ".join(f"{_text(k)} = {_value(v)}" for k, v in key.items()) or "(multiset)"


def _badge(status: str) -> str:
    return f'<span class="badge {_text(status.lower())}">{_text(status)}</span>'


def _table(headers: tuple[str, ...], rows: list[str], *, attrs: str = "") -> str:
    # Only caller-authored markup is passed here; all data enters through _text/_value.
    return (f'<div class="scroll"><table {attrs}><thead><tr>' +
            ''.join(f'<th scope="col">{h}</th>' for h in headers) +
            '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>')


def _row(*cells: str) -> str:
    return '<tr>' + ''.join(f'<td>{c}</td>' for c in cells) + '</tr>'


def _dl(items) -> str:
    return '<dl>' + ''.join(f'<dt>{_text(k)}</dt><dd>{v}</dd>' for k, v in items) + '</dl>'


def _list(values: list[str]) -> str:
    return ', '.join(f'<code>{_text(v)}</code>' for v in values) or '—'


def _details(title: str, body: str, *, opened: bool = False) -> str:
    return f'<details{" open" if opened else ""}><summary>{_text(title)}</summary>{body}</details>'


def _missing_values(sample: RowDiff, result: TableResult) -> dict[str, Any] | None:
    """Complete canonical key + payload, never fabricate unsaved values."""
    keys, columns = result.key_columns, result.compared_columns
    if (sample.status not in ("missing_in_target", "missing_in_source") or sample.count <= 0
            or set(sample.key) != set(keys) or len(set(keys + columns)) != len(keys + columns)):
        return None
    side = "source" if sample.status == "missing_in_target" else "target"
    values = {c.column: getattr(c, side) for c in sample.columns}
    if (len(values) != len(sample.columns) or set(values) != set(columns)
            or not (values or sample.key)
            or any(v is not None and not isinstance(v, str) for v in (*sample.key.values(), *values.values()))):
        return None
    return {**sample.key, **values}


def _signature(values: dict[str, Any]) -> str:
    # The report stores canonical strings and true NULL. JSON framing avoids
    # separator ambiguities and distinguishes NULL from "NULL" and "".
    return json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sample_attrs(samples: list[RowDiff]) -> str:
    keys = " ".join(json.dumps(s.key, ensure_ascii=False) for s in samples)
    kinds = " ".join(sorted({s.status for s in samples}))
    return f'class="filter-example" data-key="{_text(keys)}" data-kind="{_text(kinds)}"'


def _group_by_fields(result: TableResult, samples: list[RowDiff], fields: list[str]):
    """Group equal projections, rejecting cross-side identical full rows."""
    buckets = defaultdict(list)
    if not fields:
        return [], samples
    for i, sample in enumerate(samples):
        values = _missing_values(sample, result)
        if values is not None:
            buckets[tuple(values[c] for c in fields)].append((i, _signature(values)))
    groups, grouped = [], set()
    for bucket in buckets.values():
        src = {sig for i, sig in bucket if samples[i].status == "missing_in_target"}
        tgt = {sig for i, sig in bucket if samples[i].status == "missing_in_source"}
        if src and tgt and not src & tgt:
            groups.append([samples[i] for i, _ in bucket])
            grouped.update(i for i, _ in bucket)
    return groups, [s for i, s in enumerate(samples) if i not in grouped]


def _group_missing(result: TableResult, samples: list[RowDiff] | None = None) -> tuple[list[list[RowDiff]], list[RowDiff]]:
    samples = result.samples if samples is None else samples
    if not result.key_columns:
        return [], samples
    return _group_by_fields(result, samples, result.compared_columns)


# Bound projection work even when sample_limit is unlimited. The exact report
# and original examples remain available if diagnostic grouping is skipped.
_MAX_PROJECTION_CELLS = 2_000_000


def _similar_missing(result: TableResult, samples: list[RowDiff]) -> tuple[
        list[tuple[tuple[str, ...], list[RowDiff]]], list[RowDiff], str]:
    """Diagnostic exact projections over all checked fields, including keys.

    First omit one field; then, only on unclaimed/unambiguous rows, omit one
    key and one payload field while retaining at least one key component.
    Never choose individual pairs, or resolve competing projections by order.
    """
    keys = result.key_columns
    columns = keys + result.compared_columns
    width = len(columns)
    if width < 2 or len(set(columns)) != width:
        return [], samples, ""
    records = {}
    for i, sample in enumerate(samples):
        values = _missing_values(sample, result)
        if values is not None:
            records[i] = tuple(values[c] for c in columns)
    groups, grouped, blocked = [], set(), set()
    notes = []
    budget = _MAX_PROJECTION_CELLS

    def stage(omissions):
        nonlocal budget
        active = {i: v for i, v in records.items() if i not in grouped and i not in blocked}
        work = len(active) * width * len(omissions)
        if work > budget:
            notes.append("Similar-record diagnostics skipped: saved examples exceed the work limit.")
            return False
        budget -= work
        candidates = []
        participation = Counter()
        for omitted in omissions:
            buckets = defaultdict(list)
            for i, values in active.items():
                buckets[tuple(v for p, v in enumerate(values) if p not in omitted)].append(i)
            for indices in buckets.values():
                src = [i for i in indices if samples[i].status == "missing_in_target"]
                tgt = [i for i in indices if samples[i].status == "missing_in_source"]
                if not src or not tgt:
                    continue
                # Each omitted column must separate the two sides. This also
                # rejects identical full rows and mixed groups with weaker evidence.
                if any({active[i][p] for i in src} & {active[i][p] for i in tgt} for p in omitted):
                    continue
                candidates.append((omitted, indices))
                participation.update(indices)
        for omitted, indices in candidates:
            if any(participation[i] != 1 for i in indices):
                blocked.update(indices)
            else:
                groups.append((tuple(columns[p] for p in omitted), [samples[i] for i in indices]))
                grouped.update(indices)
        if blocked:
            notes.append("Overlapping similar-record candidates left ungrouped; no arbitrary pairing.")
        return True

    one_field_complete = stage([(p,) for p in range(width)])
    # A shared key component is required for the weaker two-field diagnostic.
    # Pure unkeyed two-field differences are deliberately not inferred.
    if one_field_complete and len(keys) >= 2 and result.compared_columns:
        n = len(keys) * len(result.compared_columns)
        active_count = len(records.keys() - grouped - blocked)
        if active_count and active_count * width * n > budget:
            notes.append("Two-field diagnostics skipped: saved examples exceed the work limit.")
        elif active_count:
            stage([(k, p) for k in range(len(keys)) for p in range(len(keys), width)])
    return groups, [s for i, s in enumerate(samples) if i not in grouped], " ".join(dict.fromkeys(notes))


def _field_header(name: str, result: TableResult, varying: set[str]) -> str:
    return (_text(name) + (' <span class="key-label">KEY</span>' if name in result.key_columns else '')
            + (' <span class="varying-label">≠</span>' if name in varying else ''))


def _horizontal(result: TableResult, columns: list[str], varying: set[str], count_headers,
                rows, *, css: str) -> str:
    """One horizontal renderer for confirmed changes, diagnostic groups and counts.

    rows: (side, already escaped count cells, canonical values, absent row).
    """
    rendered = []
    for side, counts, values, absent in rows:
        cells = f'<td>{side}</td>' + counts
        for name in columns:
            attrs = f' class="varying-cell {side.lower()}-value"' if name in varying else ''
            value = (_value(values[name], absent=absent) if name in values else
                     '<span class="muted">Not saved</span>')
            cells += f'<td{attrs}>{value}</td>'
        rendered.append('<tr>' + cells + '</tr>')
    return _table(("Side", *count_headers, *(_field_header(c, result, varying) for c in columns)),
                  rendered, attrs=f'class="missing {css}"')


def _diagnostic_group(samples: list[RowDiff], result: TableResult, *, title: str, explanation: str) -> str:
    source = sum(s.count for s in samples if s.status == "missing_in_target")
    target = sum(s.count for s in samples if s.status == "missing_in_source")
    columns = result.key_columns + result.compared_columns
    rows = []
    show_totals = any(_occurrences(s) is not None for s in samples)
    all_values = []
    for sample in sorted(samples, key=lambda s: s.status != "missing_in_target"):
        values = _missing_values(sample, result)
        assert values is not None
        all_values.append(values)
        side = "SOURCE" if sample.status == "missing_in_target" else "TARGET"
        counts = f'<td>{_metric(sample.count)}</td>'
        if show_totals:
            ns, nt = _occurrences(sample) or (None, None)
            counts += f'<td>{_metric(ns)}</td><td>{_metric(nt)}</td>'
        rows.append((side, counts, values, False))
    varying = {c for c in columns if len({v[c] for v in all_values}) > 1}
    count_headers = ("Residual count", "SOURCE total", "TARGET total") if show_totals else ("Count",)
    field_label = "Varying column" if len(varying) == 1 else "Varying columns"
    fields = ', '.join(f'<code>{_text(c)}</code>' for c in columns if c in varying)
    return (f'<article {_sample_attrs(samples)}><div class="group-title">'
            f'<strong>{_text(title)}</strong> '
            f'<span class="muted">{source} Only SOURCE / {target} Only TARGET occurrences</span></div>'
            f'<p class="muted">{field_label}: {fields}</p>'
            + _horizontal(result, columns, varying, count_headers, rows, css="similar-rows")
            + f'<p class="muted group-note">{_text(explanation)} '
              'Diagnostic grouping in saved examples only; no row pairing or identity inferred. '
              'Counts and comparison status are unchanged.</p></article>')


def _occurrences(sample: RowDiff) -> tuple[int, int] | None:
    """Full fingerprint counts, only if consistent with the stored residual."""
    ns, nt = sample.source_occurrences, sample.target_occurrences
    if ns is None or nt is None or min(ns, nt) < 0 or sample.count <= 0:
        return None
    if ((sample.status == "missing_in_target" and ns - nt == sample.count) or
            (sample.status == "missing_in_source" and nt - ns == sample.count)):
        return ns, nt
    return None


def _multiplicity_payload(sample: RowDiff, result: TableResult) -> dict[str, Any] | None:
    if result.mode not in ("multiset", "grouped_key"):
        return None
    counts = _occurrences(sample)
    if counts is None or max(counts) < 2:
        return None
    return _missing_values(sample, result)


def _split_multiplicity(result: TableResult, samples: list[RowDiff], *, shared_only: bool):
    groups, rest = [], []
    for sample in samples:
        values = _multiplicity_payload(sample, result)
        counts = _occurrences(sample)
        if values is not None and counts is not None and (not shared_only or min(counts) > 0):
            groups.append((sample, values, counts))
        else:
            rest.append(sample)
    return groups, rest


def _multiplicity_group(sample: RowDiff, values: dict[str, Any], counts: tuple[int, int], result: TableResult) -> str:
    ns, nt = counts
    columns = [*result.key_columns, *result.compared_columns]
    rows = [(side, f'<td class="count-cell {side.lower()}-value">{total}</td>', values, total == 0)
            for side, total in (("SOURCE", ns), ("TARGET", nt))]
    return (f'<article {_sample_attrs([sample])}><div class="group-title">'
            '<strong>Multiplicity mismatch</strong> '
            f'<span class="muted">{sample.count} {_KINDS[sample.status]} occurrences · {min(ns, nt)} matched</span></div>'
            + _horizontal(result, columns, set(), ('Total count <span class="varying-label">≠</span>',),
                          rows, css="multiplicity-rows")
            + '<p class="muted group-note">Total counts for the same comparison fingerprint within the selected scope; '
              'values shown from the saved excess-side example. Ignored fields are not compared.</p></article>')


def _similar_group(varying: tuple[str, ...], samples: list[RowDiff], result: TableResult) -> str:
    n = len(varying)
    common = len(result.key_columns) + len(result.compared_columns) - n
    title = f"Similar records · {n} differing {'field' if n == 1 else 'fields'} · {common} identical fields"
    return _diagnostic_group(samples, result, title=title,
                             explanation="Equal checked values outside the varying fields.")


def _changed_group(sample: RowDiff, result: TableResult) -> str:
    # Changed samples store only differing fields, not the unchanged payload.
    # Do not reconstruct it, even if other examples have the same key.
    columns = list(dict.fromkeys([*result.key_columns, *sample.key, *(c.column for c in sample.columns)]))
    varying = {c.column for c in sample.columns if c.source != c.target}
    rows = [(side.upper(), f'<td>{_metric(sample.count)}</td>',
             {**sample.key, **{c.column: getattr(c, side) for c in sample.columns}}, False)
            for side in ("source", "target")]
    return (f'<article {_sample_attrs([sample])}><div class="group-title"><strong>Changed fields</strong> '
            f'<span class="muted">{sample.count} changed occurrences</span></div>'
            + (_horizontal(result, columns, varying, ("Count",), rows, css="similar-rows confirmed-rows")
               if columns else '<p>No field details saved.</p>')
            + '<p class="muted group-note">Confirmed comparison-engine change; only keys and saved field details '
              'are shown. Unchanged payload was not saved.</p></article>')


def _missing_table(samples: list[RowDiff], result: TableResult, status: str) -> str:
    if not samples:
        return ''
    keys = list(dict.fromkeys([*result.key_columns, *(k for s in samples for k in s.key)]))
    columns = list(dict.fromkeys([*result.compared_columns, *(c.column for s in samples for c in s.columns)]))
    rows = []
    for sample in samples:
        vals = {c.column: c.source if status == "missing_in_target" else c.target for c in sample.columns}
        def cell(mapping, name):
            return _value(mapping[name]) if name in mapping else '<span class="muted">Not saved</span>'
        rows.append(f'<tr {_sample_attrs([sample])}>' + ''.join(f'<td>{v}</td>' for v in (
            _metric(sample.count), *(cell(sample.key, k) for k in keys), *(cell(vals, k) for k in columns))) + '</tr>')
    return (f'<h4>{_KINDS[status]} · {sum(s.count for s in samples)} saved occurrences</h4>' +
            _table(("Count", *(_field_header(k, result, set()) for k in keys + columns)), rows, attrs='class="missing"'))


def _compact_samples(result: TableResult) -> str:
    # A shared fingerprint with unequal counts is stronger evidence than similarity.
    multiplicity, rest = _split_multiplicity(result, result.samples, shared_only=True)
    # For repeated business keys, preserve the whole key group rather than
    # invent individual matches or allow weaker cross-key similarities first.
    same_key, rest = (_group_by_fields(result, rest, result.key_columns)
                      if result.mode == "grouped_key" else ([], rest))
    groups, rest = _group_missing(result, rest)
    similar, rest, similarity_note = _similar_missing(result, rest)
    absent, rest = _split_multiplicity(result, rest, shared_only=False)
    multiplicity.extend(absent)
    changed = [s for s in rest if s.status == "values_differ"]
    body = []
    if changed:
        body.append('<h4>Changed fields</h4>' + ''.join(_changed_group(s, result) for s in changed))
    if multiplicity:
        body.append('<h4>Multiplicity differences</h4>' +
                    ''.join(_multiplicity_group(sample, values, counts, result)
                            for sample, values, counts in multiplicity))
    if same_key:
        body.append('<h4>Missing records with the same grouped key</h4>' + ''.join(
            _diagnostic_group(g, result, title="Same grouped key", explanation="Equal business key; payloads vary.")
            for g in same_key))
    if groups:
        body.append('<h4>Missing records with identical non-key values</h4>' + ''.join(
            _diagnostic_group(g, result, title=f"Same payload · {len(result.compared_columns)} fields",
                              explanation="Equal complete non-key values; keys vary.") for g in groups))
    if similar:
        body.append('<h4>Similar missing records (diagnostic)</h4>' +
                    ''.join(_similar_group(columns, samples, result) for columns, samples in similar))
    if similarity_note:
        body.append(f'<p class="muted">{_text(similarity_note)}</p>')
    for status in ("missing_in_target", "missing_in_source"):
        body.append(_missing_table([s for s in rest if s.status == status], result, status))
    return ''.join(body)


def _samples(result: TableResult) -> str:
    counts = Counter()
    for sample in result.samples:
        counts[sample.status] += sample.count
    totals = {"values_differ": result.values_differ, "missing_in_target": result.missing_in_target,
              "missing_in_source": result.missing_in_source}
    coverage = _table(("Category", "Occurrences shown", "Total occurrences"), [
        _row(_KINDS[k], str(counts[k]), _metric(totals[k])) for k in _KINDS])
    body = ('<p class="muted">Saved examples only; this is not necessarily the full diff. '
            'Multiplicity is counted separately from the number of examples.</p>' + coverage)
    if not result.samples:
        return body + '<p class="muted">No row examples were saved.</p>'
    body += ('<div class="toolbar example-controls"><label>Filter keys <input type="search" class="key-filter" '
             'placeholder="Key name or value"></label><label>Kind <select class="kind-filter">'
             '<option value="">All</option><option value="values_differ">Changed</option>'
             '<option value="missing_in_target">Only SOURCE</option><option value="missing_in_source">Only TARGET</option>'
             '</select></label><span class="muted">Groups stay intact; coverage above is unfiltered.</span></div>')
    raw = []
    for i, sample in enumerate(result.samples, 1):
        rows = [_row(_text(col.column), _value(col.source, sample.status == "missing_in_source"),
                     _value(col.target, sample.status == "missing_in_target")) for col in sample.columns]
        counts = _occurrences(sample)
        count_note = (f'<p class="muted">Fingerprint totals: SOURCE {counts[0]} / TARGET {counts[1]}; '
                      'the original example below shows only the unmatched occurrence(s).</p>' if counts is not None else '')
        raw.append(f'<article {_sample_attrs([sample])}><h4>{i}. {_KINDS[sample.status]} · ×{_text(sample.count)}</h4>'
                   f'<p class="key">Key: {_key(sample.key)}</p>' + count_note +
                   _table(("Column", "SOURCE", "TARGET"), rows, attrs='class="diff"') + '</article>')
    return (body + '<div class="compact-view">' + _compact_samples(result) +
            '</div><details class="raw-view"><summary>Detailed · original examples</summary>' + ''.join(raw) + '</details>')


def _empty(result: TableResult) -> bool:
    return result.data_status == "pass" and result.source_count == result.target_count == 0


def _problem(result: TableResult) -> bool:
    return result.status != "ok" or bool(result.warnings) or _empty(result)


def _reason(result: TableResult) -> str:
    if result.status in ("error", "skipped"):
        return (result.error or _STATUS[result.status])[:180] + (" …" if len(result.error or "") > 180 else "")
    if result.schema_status == "fail":
        cols = ', '.join(dict.fromkeys(d.column or d.kind for d in result.schema_diffs))
        return f"Schema differs ({len(result.schema_diffs)})" + (f": {cols}" if cols else '')
    if result.data_status == "invalid_key":
        return f"Non-unique key · SOURCE {result.source_duplicate_keys}, TARGET {result.target_duplicate_keys}"
    reasons = [f"{n} {name}" for name, n in (("changed", result.values_differ),
               ("Only SOURCE", result.missing_in_target), ("Only TARGET", result.missing_in_source)) if n]
    if result.column_diff_counts:
        cols = sorted(((c, n) for c, n in result.column_diff_counts.items() if n), key=lambda p: (-p[1], p[0]))
        if cols:
            reasons.append("fields: " + ', '.join(c for c, _ in cols[:3]) + (" …" if len(cols) > 3 else ""))
    if result.warnings:
        reasons.append(f"{len(result.warnings)} warning(s)")
    if _empty(result):
        reasons.append("Empty selection (0/0)")
    return " · ".join(reasons) or (result.error or ("No differences" if result.status == "ok" else _STATUS[result.status]))


def _detail(result: TableResult, i: int, *, opened: bool = False) -> str:
    status = _STATUS[result.status]
    summary = _dl((
        ("SOURCE object", _metric(result.source_object)), ("TARGET object", _metric(result.target_object)),
        ("Mode", _metric(result.mode)), ("Schema", _text(result.schema_status)),
        ("Data", _text(result.data_status)), ("Duration (s)", _metric(result.duration_seconds)),
        ("SOURCE rows", _metric(result.source_count)), ("TARGET rows", _metric(result.target_count)),
        ("Exact matches", _metric(result.matched)),
    ))
    notes = ''
    if result.error:
        notes += f'<p class="notice error"><strong>Error:</strong> {_text(result.error)}</p>'
    for warning in result.warnings:
        notes += f'<p class="notice warning"><strong>Warning:</strong> {_text(warning)}</p>'
    if result.data_status == 'pass' and result.source_count == result.target_count == 0:
        notes += '<p class="notice warning">No rows matched the comparison scope (0/0).</p>'
    stats = result.column_diff_counts
    if stats is None:
        changes = '<p class="muted">Column-level totals are not available for this result.</p>'
    else:
        changed = sorted(((c, n) for c, n in stats.items() if n), key=lambda p: (-p[1], p[0]))
        changes = _table(("Column", "Changed rows"), [_row(_text(c), _text(n)) for c, n in changed]) if changed else '<p>No changed columns.</p>'
    schema = _table(("Kind", "Column", "SOURCE", "TARGET"), [
        _row(_text(d.kind), _metric(d.column), _value(d.source), _value(d.target)) for d in result.schema_diffs
    ]) if result.schema_diffs else f'<p>Schema status: {_text(result.schema_status)}. No schema differences recorded.</p>'
    duplicates = _dl((
        ("SOURCE duplicate keys", _metric(result.source_duplicate_keys)),
        ("TARGET duplicate keys", _metric(result.target_duplicate_keys)),
        ("SOURCE extra occurrences", _metric(result.source_duplicate_rows)),
        ("TARGET extra occurrences", _metric(result.target_duplicate_rows)),
        ("Saved duplicate-key examples", _text(len(result.duplicate_samples))),
    ))
    if result.duplicate_samples:
        duplicates += _table(("Key", "SOURCE count", "TARGET count"), [
            _row(_key(d.key), _metric(d.source_count), _metric(d.target_count)) for d in result.duplicate_samples])
    scope = _dl((
        ("Date column", _metric(result.date_column)), ("Additional filter (WHERE)", _metric(result.where)),
        ("Keys", _list(result.key_columns)), (f"Compared columns ({len(result.compared_columns)})", _list(result.compared_columns)),
        (f"Ignored columns ({len(result.ignored_columns)})", _list(result.ignored_columns)),
        (f"Skipped columns ({len(result.skipped_columns)})", _list(result.skipped_columns)),
    ))
    row_section = _details(f"Row differences (examples: {len(result.samples)})", _samples(result),
                           opened=bool(result.samples) or result.data_status == "fail")
    schema_section = _details(f"Schema differences ({len(result.schema_diffs)})", schema, opened=bool(result.schema_diffs))
    dup_section = _details("Duplicate keys", duplicates, opened=bool(result.source_duplicate_keys or result.target_duplicate_keys))
    changed_section = _details("Changed columns", changes, opened=bool(stats and any(stats.values())))
    sections = [changed_section, row_section, schema_section, dup_section]
    if result.schema_status == "fail":
        sections = [schema_section, changed_section, row_section, dup_section]
    elif result.data_status == "invalid_key":
        sections = [dup_section, schema_section, changed_section, row_section]
    return (f'<details id="table-{i}" class="table-detail"{" open" if opened else ""}>'
            f'<summary>{_badge(status)} <strong>{_text(result.table)}</strong>'
            f'{" · warnings" if result.warnings else ""}</summary><div class="detail-body">'
            + notes + '<p class="reason">' + _text(_reason(result)) + '</p>' + ''.join(sections)
            + _details("Comparison scope and table metrics", summary + scope) + '</div></details>')


_STYLE = """
:root{color-scheme:light;--ink:#172033;--line:#dce3eb;--muted:#526176;--accent:#145da0}
*{box-sizing:border-box}body{margin:0;background:#f3f6fa;color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:1440px;margin:auto;padding:28px}h1,h2,h3,h4{line-height:1.25}h1{margin:0 0 8px;font-size:30px}h2{margin:24px 0 12px}h4{margin:0 0 8px}a{color:var(--accent)}
header,.panel,.table-detail{background:white;border:1px solid var(--line);border-radius:10px;padding:20px;margin-bottom:14px}
.muted{color:var(--muted)}.badge{display:inline-block;font-size:12px;font-weight:750;border-radius:6px;padding:3px 9px;background:#e5eaf0;white-space:nowrap}
.pass{background:#d8f3e3;color:#12613b}.fail,.error{background:#fce2e2;color:#982a2a}.skip,.incomplete,.warning{background:#fff1d3;color:#78520a}
dl{display:grid;grid-template-columns:minmax(130px,210px) minmax(0,1fr);gap:5px 12px;margin:10px 0}dt{font-weight:650;color:var(--muted)}dd{margin:0;overflow-wrap:anywhere;white-space:pre-wrap}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{background:#edf2f7;font-size:13px}tbody tr:nth-child(even){background:#fafbfd}th button{font:inherit;font-weight:700;border:0;background:transparent;color:inherit;cursor:pointer;text-align:left;padding:0}tbody td{min-width:45px}
.toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:12px 0}input[type=search]{padding:8px;border:1px solid #aebdcd;border-radius:5px;font:inherit;min-width:220px}button{font:inherit;cursor:pointer}summary{cursor:pointer;font-weight:650;overflow-wrap:anywhere}details details{border-top:1px solid var(--line);margin:14px 0;padding-top:10px}.detail-body{padding-top:8px}.sample{border:1px solid var(--line);padding:12px;border-radius:6px;margin:12px 0}.key{overflow-wrap:anywhere}.diff td:nth-child(2){background:#fff3f3}.diff td:nth-child(3){background:#ecf8f0}.diff td{width:40%}.diff td:first-child{width:20%}.value{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.92em}.null,.absent{font-style:italic;color:var(--muted)}.notice{padding:10px;border-radius:5px;overflow-wrap:anywhere;white-space:pre-wrap}.snapshot{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px}.snapshot h3{margin:8px 0}.snapshot dl{grid-template-columns:110px minmax(0,1fr)}
[hidden]{display:none!important}footer{font-size:13px;color:var(--muted)}
@media(max-width:640px){main{padding:12px}header,.panel,.table-detail{padding:12px}dl{grid-template-columns:1fr;gap:2px}dd{margin-bottom:8px}}
@media print{body{background:white;font-size:10pt}main{max-width:none;padding:0}header,.panel,.table-detail{padding:8px;border-color:#bbb}.toolbar,footer a{display:none!important}.scroll{overflow:visible}thead{display:table-header-group}tr,h2,h3,h4,summary{break-inside:avoid}summary{break-after:avoid}table{table-layout:fixed}th,td{padding:4px;min-width:0}th{font-size:9pt}.value{font-size:9pt}.table-detail[hidden]{display:block!important}tr[hidden]{display:table-row!important}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
header{padding:16px 20px}.headline{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.headline h1{font-size:25px;margin:0}.run-line{margin:8px 0;color:var(--muted)}.run-counts{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0}.run-counts .badge{font-size:13px}.run-meta{margin-top:10px;color:var(--muted)}.run-meta summary{font-size:13px}.reason{font-weight:650;font-size:16px}.problem-reason{font-size:13px;color:var(--muted)}.overview-link[aria-current=true]{font-weight:750;text-decoration:underline}.overview-link{display:inline-block;overflow-wrap:anywhere}.detail-nav{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:12px 0}.detail-nav h2{margin:0;flex:1}.toolbar select,.detail-nav button,.toolbar button{border:1px solid #aebdcd;border-radius:5px;background:white;padding:6px 10px;color:var(--ink)}.compact-view article,.raw-view article{margin:10px 0;padding:10px;border:1px solid var(--line);border-radius:6px}.group-title{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.group-note{font-size:12px;margin:6px 0}.compact-view h4{margin:16px 0 6px}.missing{width:max-content;min-width:100%}.missing td{max-width:300px;min-width:80px}.similar-rows .varying-cell{font-weight:750;box-shadow:inset 0 -2px #b7791f}.similar-rows .source-value,.multiplicity-rows .source-value{background:#fce2e2;color:#982a2a}.similar-rows .target-value,.multiplicity-rows .target-value{background:#d8f3e3;color:#12613b}.multiplicity-rows .count-cell{font-weight:750;box-shadow:inset 0 -2px #b7791f}.key-label{font-size:10px;color:var(--muted);border:1px solid var(--line);border-radius:3px;padding:1px 3px;white-space:nowrap}.varying-label{color:#78520a;font-weight:750}.detailed .compact-view{display:none}.raw-view{margin-top:14px}.table-detail{scroll-margin-top:12px}.table-detail summary strong{font-size:16px}.table-detail:not([open]){padding:10px 16px}.table-detail .value{font-size:.92em}#overview td:first-child{min-width:190px}#overview td:nth-child(2){min-width:78px}#overview td:nth-child(n+4){text-align:right}.empty-filter{padding:12px}.table-detail .detail-body>details:not([open]){margin:8px 0}.raw-view:not([open]){padding-top:8px}
@media(max-width:700px){#overview thead{display:none}#overview tbody,#overview tr,#overview td{display:block}#overview tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:2px;border-bottom:1px solid var(--line);padding:8px 0}#overview td{border:0;padding:4px;min-width:0!important;text-align:left!important}#overview td:nth-child(-n+3){grid-column:1/-1}#overview td:nth-child(n+4)::before{content:attr(data-label);display:block;font-size:11px;color:var(--muted)}.toolbar input[type=search]{min-width:0;width:100%}.detail-nav h2{flex-basis:100%}.headline h1{font-size:21px}}
@media print{.detail-nav button,.run-meta>summary,.raw-view>summary{display:none!important}.filter-example[hidden]{display:table-row!important}article.filter-example[hidden]{display:block!important}.missing{width:100%;min-width:0}.missing td{min-width:0;max-width:none}.raw-view:not([open]){display:none!important}body:not(.detailed) .raw-view{display:none!important}.table-detail:not([open]){padding:8px}.table-detail{break-inside:auto}.table-detail .scroll{overflow:visible}#overview thead{display:table-header-group}#overview tbody{display:table-row-group}#overview tr{display:table-row}#overview td{display:table-cell}#overview td::before{content:none!important}}

"""
_SCRIPT = """
const search=document.getElementById('search'), problems=document.getElementById('problems');
const rows=document.querySelector('#overview tbody'), details=Array.from(document.querySelectorAll('.table-detail'));
const mode=document.getElementById('mode');
let selected=null, printState=null;
function visible(){return Array.from(rows.rows).filter(r=>!r.hidden);}
function choose(id, scroll=false){
 const d=document.getElementById(id); if(!d||d.hidden)return;
 selected=id;for(const item of details)item.open=item===d;
 for(const row of rows.rows){const link=row.querySelector('a');if(row.dataset.detail===id)link.setAttribute('aria-current','true');else link.removeAttribute('aria-current');}
 if(scroll)d.scrollIntoView({block:'start'});
}
function filter(){const q=search.value.trim().toLowerCase();let n=0;
 for(const row of rows.rows){const hide=!row.dataset.search.toLowerCase().includes(q)||(problems.checked&&row.dataset.problem==='false');
 row.hidden=hide;document.getElementById(row.dataset.detail).hidden=hide;if(!hide)n++;}
 document.getElementById('visible').textContent=n+' / '+rows.rows.length+' comparisons';
 const candidates=visible();
 if(candidates.length&&!candidates.some(r=>r.dataset.detail===selected))choose(candidates[0].dataset.detail);
 if(!candidates.length){selected=null;for(const d of details)d.open=false;}
 document.getElementById('empty-filter').hidden=!!candidates.length;
}
search.addEventListener('input',filter);problems.addEventListener('change',filter);
for(const button of document.querySelectorAll('#overview th button')){button.addEventListener('click',()=>{
 const col=Number(button.dataset.col), numeric=button.dataset.numeric==='true', asc=button.parentElement.getAttribute('aria-sort')!=='ascending';
 for(const th of document.querySelectorAll('#overview th'))th.removeAttribute('aria-sort');
 button.parentElement.setAttribute('aria-sort',asc?'ascending':'descending');
 const sorted=Array.from(rows.rows).sort((a,b)=>{const x=a.cells[col].textContent,y=b.cells[col].textContent;
 if(numeric&&(x==='—'||y==='—'))return x===y?0:x==='—'?1:-1;
 const c=numeric?(BigInt(x)<BigInt(y)?-1:BigInt(x)>BigInt(y)?1:0):x.localeCompare(y);return asc?c:-c;});
 for(const row of sorted){rows.append(row);document.getElementById('table-details').append(document.getElementById(row.dataset.detail));}});}
for(const link of document.querySelectorAll('#overview tbody a'))link.addEventListener('click',()=>choose(link.getAttribute('href').slice(1)));
// Native details remain usable without scripting. Handle only the outer summary;
// programmatic open/close (including printing) must not select other tables.
for(const d of details)d.querySelector('summary').addEventListener('click',event=>{
 event.preventDefault();if(d.open){d.open=false;}else choose(d.id);});
function step(delta){const candidates=visible();if(!candidates.length)return;
 const i=candidates.findIndex(r=>r.dataset.detail===selected);
 choose(candidates[(i+delta+candidates.length)%candidates.length].dataset.detail,true);}
document.getElementById('prev').addEventListener('click',()=>step(-1));
document.getElementById('next').addEventListener('click',()=>step(1));
for(const d of details){const key=d.querySelector('.key-filter'),kind=d.querySelector('.kind-filter');if(!key)continue;
 function filterExamples(){const q=key.value.trim().toLowerCase();for(const el of d.querySelectorAll('.filter-example'))
 el.hidden=!el.dataset.key.toLowerCase().includes(q)||(kind.value&&!el.dataset.kind.split(' ').includes(kind.value));}
 key.addEventListener('input',filterExamples);kind.addEventListener('change',filterExamples);}
function setMode(){document.body.classList.toggle('detailed',mode.value==='detailed');
 for(const d of document.querySelectorAll('.raw-view'))d.open=mode.value==='detailed';}
mode.addEventListener('change',setMode);setMode();
window.addEventListener('beforeprint',()=>{if(printState)return;
 printState=Array.from(document.querySelectorAll('details')).map(d=>[d,d.open]);
 for(const [d] of printState)if(!d.classList.contains('raw-view')||mode.value==='detailed')d.open=true;});
window.addEventListener('afterprint',()=>{if(printState){for(const [d,open] of printState)d.open=open;printState=null;}});
document.getElementById('print').addEventListener('click',()=>window.print());
if(location.hash&&details.some(d=>'#'+d.id===location.hash)){problems.checked=false;selected=location.hash.slice(1);}
filter();if(selected)choose(selected);
window.addEventListener('hashchange',()=>{const id=location.hash.slice(1);if(!details.some(d=>d.id===id))return;
 const d=document.getElementById(id);if(d.hidden){search.value='';problems.checked=false;filter();}choose(id,true);});
"""


def render_html(report: RunReport) -> str:
    summary = report.summary
    period = "All dates" if report.period is None else f"{report.period.start} — {report.period.end} (inclusive)"
    elapsed = (round((report.finished_at - report.started_at).total_seconds(), 3) if report.finished_at else None)
    info = _dl((('Period', _text(period)), ('Timezone', _text(report.period_timezone)),
                ('Started', _text(report.started_at.isoformat())),
                ('Finished', _metric(report.finished_at.isoformat() if report.finished_at else None)),
                ('Elapsed (s)', _metric(elapsed))))
    cards = ' '.join(f'<span class="badge {label.lower()}">{label} {n}</span>' for label, n in (
        ('PASS', summary['ok']), ('FAIL', summary['differ']), ('ERROR', summary['error']), ('SKIP', summary['skipped'])))
    snapshots = '<div class="snapshot">' + ''.join(f'<section><h3>{label}</h3>' + _dl(
        (k.replace('_', ' '), _metric((snap or {}).get(k))) for k in ('database', 'snapshot', 'transaction_time'))
        + '</section>' for label, snap in (('SOURCE', report.source_snapshot), ('TARGET', report.target_snapshot))) + '</div>'
    labels = ('Table', 'Status', 'Reason', 'Changed', 'Only SRC', 'Only TGT')
    headers = tuple(f'<button type="button" data-col="{i}" data-numeric="{str(i>=3).lower()}">{label} ↕</button>'
                    for i, label in enumerate(labels))
    rows = []
    severity = {'error': 0, 'differ': 1, 'skipped': 2, 'ok': 3}
    ordered = sorted(enumerate(report.results, 1), key=lambda pair: (
        not _problem(pair[1]), severity[pair[1].status],
        -sum(n or 0 for n in (pair[1].values_differ, pair[1].missing_in_target, pair[1].missing_in_source)),
        pair[1].table))
    first = ordered[0][0] if ordered else None
    any_problem = any(_problem(r) for r in report.results)
    for i, r in ordered:
        problem = _problem(r)
        object_names = ''
        if r.source_object and r.target_object and (r.source_object != r.target_object or r.table != r.source_object):
            object_names = f'<div class="muted">SOURCE: {_text(r.source_object)}<br>TARGET: {_text(r.target_object)}</div>'
        cells = (f'<a class="overview-link" href="#table-{i}">{_text(r.table)}</a>' + object_names,
                 _badge(_STATUS[r.status]), _text(_reason(r)),
                 *(_metric(n) for n in (r.values_differ, r.missing_in_target, r.missing_in_source)))
        searchable = ' '.join([r.table, r.source_object or '', r.target_object or '', _STATUS[r.status], _reason(r),
                              *r.compared_columns, *r.key_columns, *r.skipped_columns, *r.warnings, r.error or "", *(d.column or d.kind for d in r.schema_diffs)])
        rows.append(f'<tr data-detail="table-{i}" data-problem="{str(problem).lower()}" data-search="{_text(searchable)}">' +
                    ''.join(f'<td data-label="{label}">{c}</td>' for label, c in zip(labels, cells)) + '</tr>')
    endpoints = 'SOURCE: ' + _metric((report.source_snapshot or {}).get('database')) + ' → TARGET: ' + _metric((report.target_snapshot or {}).get('database'))
    metadata = info + snapshots + '<p class="muted">Exact comparison results. PASS with skipped columns covers only the checked columns. '
    metadata += ('SOURCE and TARGET share one read-only database snapshot. ' if report.shared_snapshot is True else
                 'SOURCE and TARGET have separate database snapshots. ' if report.shared_snapshot is False else
                 'Snapshot sharing was not recorded. ') + 'Logs are not included in the saved report.</p>'
    # Hash-authorized static resources only; no unsafe-inline, network or forms.
    style_hash, script_hash = (b64encode(sha256(x.encode("utf-8")).digest()).decode("ascii") for x in (_STYLE, _SCRIPT))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'sha256-{style_hash}\'; script-src \'sha256-{script_hash}\'; base-uri \'none\'; form-action \'none\'">'
            '<title>DWH Compare — Comparison Report</title><style>' + _STYLE + '</style></head><body><main>'
            '<header><div class="headline"><h1>DWH Compare — Comparison Report</h1>' + _badge(report.status) + '</div>' +
            '<p class="run-line">' + endpoints + ' · Period: ' + _text(period) + ' (' + _text(report.period_timezone) + ')</p>' +
            '<div class="run-counts">' + cards + f'<span class="muted">Data checked {summary["data_checked"]}/{summary["tables"]}</span></div>' +
            '<details class="run-meta"><summary>Run metadata</summary>' + metadata + '</details></header>' +
            '<section class="panel"><h2>Comparison results</h2><div class="toolbar">'
            '<label>Find table / column <input id="search" type="search" placeholder="Table, column or issue"></label>'
            f'<label><input type="checkbox" id="problems"{" checked" if any_problem else ""}> Problems only</label><span id="visible" aria-live="polite"></span>'
            '<label>View <select id="mode"><option value="compact">Compact</option><option value="detailed">Detailed</option></select></label>'
            '<button type="button" id="print">Print / PDF (all tables)</button></div>' + _table(headers, rows, attrs='id="overview"') +
            '<p id="empty-filter" class="empty-filter muted" hidden>No comparisons match the filter.</p></section>'
            '<div class="detail-nav"><h2>Table details</h2><button type="button" id="prev">← Previous</button>'
            '<button type="button" id="next">Next →</button><a href="#overview">↑ Results</a></div>'
            '<section id="table-details">' + ''.join(_detail(r, i, opened=i==first) for i, r in ordered) + '</section>'
            '<footer>Contains comparison evidence and may include business data. Store and share with appropriate access controls.</footer>'
            '</main><script>' + _SCRIPT + '</script></body></html>')


def write_html(report: RunReport, path: str | Path) -> None:
    Path(path).write_text(render_html(report), encoding='utf-8')
