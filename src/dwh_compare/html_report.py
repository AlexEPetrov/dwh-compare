"""Standalone, offline HTML presentation of the existing comparison report."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from typing import Any

from dwh_compare.models import RunReport, TableResult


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
    for i, sample in enumerate(result.samples, 1):
        kind = _KINDS[sample.status]
        # Values omitted by the engine must not be reconstructed from the other side.
        rows = []
        for col in sample.columns:
            rows.append(_row(_text(col.column), _value(col.source, sample.status == "missing_in_source"),
                             _value(col.target, sample.status == "missing_in_target")))
        body += (f'<article class="sample"><h4>{i}. {_text(kind)} · ×{_text(sample.count)}</h4>'
                 f'<p class="key">Key: {_key(sample.key)}</p>' +
                 _table(("Column", "SOURCE", "TARGET"), rows, attrs='class="diff"') + '</article>')
    if not result.samples:
        body += '<p class="muted">No row examples were saved.</p>'
    return body


def _detail(result: TableResult, i: int) -> str:
    status = _STATUS[result.status]
    problem = result.status != "ok" or bool(result.warnings)
    summary = _dl((
        ("SOURCE object", _metric(result.source_object)), ("TARGET object", _metric(result.target_object)),
        ("Mode", _metric(result.mode)), ("Schema", _text(result.schema_status)),
        ("Data", _text(result.data_status)), ("Duration (s)", _metric(result.duration_seconds)),
        ("SOURCE rows", _metric(result.source_count)), ("TARGET rows", _metric(result.target_count)),
        ("Exact matches", _metric(result.matched)), ("Changed", _metric(result.values_differ)),
        ("Only SOURCE", _metric(result.missing_in_target)), ("Only TARGET", _metric(result.missing_in_source)),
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
    return (f'<details id="table-{i}" class="table-detail"{" open" if problem else ""}>'
            f'<summary>{_badge(status)} <strong>{_text(result.table)}</strong>'
            f'{" · warnings" if result.warnings else ""}</summary><div class="detail-body">'
            + notes + summary + _details("Changed columns", changes, opened=bool(stats))
            + _details(f"Row differences (examples: {len(result.samples)})", _samples(result), opened=bool(result.samples))
            + _details(f"Schema differences ({len(result.schema_diffs)})", schema, opened=bool(result.schema_diffs))
            + _details("Duplicate keys", duplicates, opened=bool(result.source_duplicate_keys or result.target_duplicate_keys))
            + _details("Comparison scope", scope) + '</div></details>')


_STYLE = """
:root{color-scheme:light;--ink:#172033;--line:#dce3eb;--muted:#526176;--accent:#145da0}
*{box-sizing:border-box}body{margin:0;background:#f3f6fa;color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:1440px;margin:auto;padding:28px}h1,h2,h3,h4{line-height:1.25}h1{margin:0 0 8px;font-size:30px}h2{margin:24px 0 12px}h4{margin:0 0 8px}a{color:var(--accent)}
header,.panel,.table-detail{background:white;border:1px solid var(--line);border-radius:10px;padding:20px;margin-bottom:14px}
.muted{color:var(--muted)}.badge{display:inline-block;font-size:12px;font-weight:750;border-radius:6px;padding:3px 9px;background:#e5eaf0;white-space:nowrap}
.pass{background:#d8f3e3;color:#12613b}.fail,.error{background:#fce2e2;color:#982a2a}.skip,.incomplete,.warning{background:#fff1d3;color:#78520a}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:10px;margin:16px 0}.card{padding:12px;border:1px solid var(--line);border-radius:8px}.card strong{display:block;font-size:25px}
dl{display:grid;grid-template-columns:minmax(130px,210px) minmax(0,1fr);gap:5px 12px;margin:10px 0}dt{font-weight:650;color:var(--muted)}dd{margin:0;overflow-wrap:anywhere;white-space:pre-wrap}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{background:#edf2f7;font-size:13px}tbody tr:nth-child(even){background:#fafbfd}th button{font:inherit;font-weight:700;border:0;background:transparent;color:inherit;cursor:pointer;text-align:left;padding:0}tbody td{min-width:45px}
.toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:12px 0}input[type=search]{padding:8px;border:1px solid #aebdcd;border-radius:5px;font:inherit;min-width:220px}button{font:inherit;cursor:pointer}summary{cursor:pointer;font-weight:650;overflow-wrap:anywhere}details details{border-top:1px solid var(--line);margin:14px 0;padding-top:10px}.detail-body{padding-top:8px}.sample{border:1px solid var(--line);padding:12px;border-radius:6px;margin:12px 0}.key{overflow-wrap:anywhere}.diff td:nth-child(2){background:#fff3f3}.diff td:nth-child(3){background:#ecf8f0}.diff td{width:40%}.diff td:first-child{width:20%}.value{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.92em}.null,.absent{font-style:italic;color:var(--muted)}.notice{padding:10px;border-radius:5px;overflow-wrap:anywhere;white-space:pre-wrap}.snapshot{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px}.snapshot h3{margin:8px 0}.snapshot dl{grid-template-columns:110px minmax(0,1fr)}
[hidden]{display:none!important}footer{font-size:13px;color:var(--muted)}
@media(max-width:640px){main{padding:12px}header,.panel,.table-detail{padding:12px}dl{grid-template-columns:1fr;gap:2px}dd{margin-bottom:8px}}
@media print{body{background:white;font-size:10pt}main{max-width:none;padding:0}header,.panel,.table-detail{padding:8px;border-color:#bbb}.toolbar,footer a{display:none!important}.scroll{overflow:visible}thead{display:table-header-group}tr,h2,h3,h4,summary{break-inside:avoid}summary{break-after:avoid}table{table-layout:fixed}th,td{padding:4px;min-width:0}th{font-size:9pt}.value{font-size:9pt}.table-detail[hidden]{display:block!important}tr[hidden]{display:table-row!important}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""
_SCRIPT = """
const search=document.getElementById('search'), problems=document.getElementById('problems');
const rows=document.querySelector('#overview tbody'), details=document.querySelectorAll('.table-detail');
function filter(){const q=search.value.toLowerCase();let n=0;
 for(const row of rows.rows){const hide=!row.cells[0].textContent.toLowerCase().includes(q)||(problems.checked&&row.dataset.problem==='false');
 row.hidden=hide;document.getElementById(row.dataset.detail).hidden=hide;if(!hide)n++;}
 document.getElementById('visible').textContent=n+' / '+rows.rows.length+' tables';}
search.addEventListener('input',filter);problems.addEventListener('change',filter);
for(const button of document.querySelectorAll('#overview th button')){button.addEventListener('click',()=>{
 const col=Number(button.dataset.col), numeric=button.dataset.numeric==='true', asc=button.parentElement.getAttribute('aria-sort')!=='ascending';
 for(const th of document.querySelectorAll('#overview th'))th.removeAttribute('aria-sort');
 button.parentElement.setAttribute('aria-sort',asc?'ascending':'descending');
 const sorted=Array.from(rows.rows).sort((a,b)=>{const x=a.cells[col].textContent,y=b.cells[col].textContent;
 if(numeric&&(x==='—'||y==='—'))return x===y?0:x==='—'?1:-1;
 const c=numeric?(BigInt(x)<BigInt(y)?-1:BigInt(x)>BigInt(y)?1:0):x.localeCompare(y);return asc?c:-c;});
 for(const row of sorted){rows.append(row);document.getElementById('table-details').append(document.getElementById(row.dataset.detail));}});}
for(const link of document.querySelectorAll('#overview tbody a'))link.addEventListener('click',()=>{document.getElementById(link.getAttribute('href').slice(1)).open=true;});
document.getElementById('expand').addEventListener('click',()=>{for(const d of details)if(!d.hidden)d.open=true;});
document.getElementById('collapse').addEventListener('click',()=>{for(const d of details)d.open=false;});
let printState=null;window.addEventListener('beforeprint',()=>{if(printState)return;printState=Array.from(document.querySelectorAll('details')).map(d=>[d,d.open]);for(const [d] of printState)d.open=true;});
window.addEventListener('afterprint',()=>{if(printState){for(const [d,open] of printState)d.open=open;printState=null;}});
document.getElementById('print').addEventListener('click',()=>window.print());filter();
"""


def render_html(report: RunReport) -> str:
    summary = report.summary
    period = "All dates" if report.period is None else f"{report.period.start} — {report.period.end} (inclusive)"
    elapsed = (round((report.finished_at - report.started_at).total_seconds(), 3) if report.finished_at else None)
    info = _dl((('Period', _text(period)), ('Timezone', _text(report.period_timezone)),
                ('Started', _text(report.started_at.isoformat())),
                ('Finished', _metric(report.finished_at.isoformat() if report.finished_at else None)),
                ('Elapsed (s)', _metric(elapsed))))
    cards = ''.join(f'<div class="card"><strong>{_text(n)}</strong>{_text(label)}</div>' for label, n in (
        ('Tables', summary['tables']), ('Data checked', f"{summary['data_checked']}/{summary['tables']}"),
        ('PASS', summary['ok']), ('FAIL', summary['differ']), ('ERROR', summary['error']), ('SKIP', summary['skipped'])))
    snapshots = '<div class="snapshot">' + ''.join(f'<section><h3>{label}</h3>' + _dl(
        (k.replace('_', ' '), _metric((snap or {}).get(k))) for k in ('database', 'snapshot', 'transaction_time'))
        + '</section>' for label, snap in (('SOURCE', report.source_snapshot), ('TARGET', report.target_snapshot))) + '</div>'
    headers = tuple(f'<button type="button" data-col="{i}" data-numeric="{str(i>=4).lower()}">{label} ↕</button>'
                    for i, label in enumerate(('Table', 'Status', 'Schema', 'Data', 'SOURCE', 'TARGET', 'Matched', 'Changed', 'Only SRC', 'Only TGT')))
    rows = []
    for i, r in enumerate(report.results, 1):
        problem = r.status != 'ok' or bool(r.warnings)
        object_names = ''
        if r.source_object and r.target_object and (r.source_object != r.target_object or r.table != r.source_object):
            object_names = f'<div class="muted">SOURCE: {_text(r.source_object)}<br>TARGET: {_text(r.target_object)}</div>'
        cells = (f'<a href="#table-{i}">{_text(r.table)}</a>' + object_names + (' <span title="Warnings">!</span>' if r.warnings else ''),
                 _badge(_STATUS[r.status]), _text(r.schema_status), _text(r.data_status),
                 *(_metric(n) for n in (r.source_count, r.target_count, r.matched, r.values_differ, r.missing_in_target, r.missing_in_source)))
        rows.append(f'<tr data-detail="table-{i}" data-problem="{str(problem).lower()}">' + ''.join(f'<td>{c}</td>' for c in cells) + '</tr>')
    # Hash-authorized static resources only; no unsafe-inline, network or forms.
    style_hash, script_hash = (b64encode(sha256(x.encode("utf-8")).digest()).decode("ascii") for x in (_STYLE, _SCRIPT))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'sha256-{style_hash}\'; script-src \'sha256-{script_hash}\'; base-uri \'none\'; form-action \'none\'">'
            '<title>DWH Compare — Comparison Report</title><style>' + _STYLE + '</style></head><body><main>'
            '<header><h1>DWH Compare — Comparison Report</h1><p>Overall result: ' + _badge(report.status) + '</p>' + info +
            '<div class="cards">' + cards + '</div>' + snapshots +
            '<p class="muted">Exact comparison results. PASS with skipped columns covers only the checked columns. '
            + ('SOURCE and TARGET share one read-only database snapshot. ' if report.shared_snapshot is True else
               'SOURCE and TARGET have separate database snapshots. ' if report.shared_snapshot is False else
               'Snapshot sharing was not recorded. ') + 'Logs are not included in the saved report.</p></header>'
            '<section class="panel"><h2>Tables</h2><div class="toolbar">'
            '<label>Find table <input id="search" type="search" placeholder="Schema or table name"></label>'
            '<label><input type="checkbox" id="problems"> Problems only</label><span id="visible" aria-live="polite"></span>'
            '<button type="button" id="expand">Expand tables</button><button type="button" id="collapse">Collapse tables</button>'
            '<button type="button" id="print">Print / PDF (all tables)</button></div>' + _table(headers, rows, attrs='id="overview"') + '</section>'
            '<h2>Table details</h2><section id="table-details">' + ''.join(_detail(r, i) for i, r in enumerate(report.results, 1)) + '</section>'
            '<footer>Contains comparison evidence and may include business data. Store and share with appropriate access controls.</footer>'
            '</main><script>' + _SCRIPT + '</script></body></html>')


def write_html(report: RunReport, path: str | Path) -> None:
    Path(path).write_text(render_html(report), encoding='utf-8')
