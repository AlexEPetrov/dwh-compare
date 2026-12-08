"""Optional E2E evidence capture and static, self-contained HTML publication."""
from __future__ import annotations

import argparse
from contextvars import ContextVar
from hashlib import sha256
from html import escape, unescape
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import quote


CURRENT_CASE: ContextVar[Path | None] = ContextVar("e2e_case", default=None)


def root() -> Path | None:
    value = os.getenv("DWH_COMPARE_E2E_ARTIFACTS")
    return Path(value).resolve() if value else None


def case_dir(base: Path, nodeid: str) -> Path:
    name = nodeid.rsplit("::", 1)[-1]
    if "[" in name:
        name = name.split("[", 1)[1].removesuffix("]")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")[:90] or "case"
    return base / "cases" / f"{slug}-{sha256(nodeid.encode()).hexdigest()[:10]}"


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def redact(value: str, env: dict[str, str]) -> str:
    # Never export complete DSNs or passwords. The checked-in test YAML uses placeholders.
    secrets = {v for k, v in env.items() if v and (
        k.endswith("_PASSWORD") or k in {"DWH_COMPARE_TEST_SOURCE_DSN", "DWH_COMPARE_TEST_TARGET_DSN", "PGPASSWORD"}
    )}
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, "<redacted>")
    # Also handle literal password fields if a future scenario adds one.
    def yaml_password(match):
        raw = match[2].strip().strip("'\"")
        return match[0] if raw.startswith("${") and raw.endswith("}") and ":-" not in raw else match[1] + "<redacted>"
    value = re.sub(r"(?im)^([ \t]*password[ \t]*:[ \t]*)([^\r\n]*)", yaml_password, value)
    value = re.sub(r"(?i)(\bpassword\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)", r"\1<redacted>", value)
    return value


def _arg_path(args: list[str], *flags: str) -> Path | None:
    for i, arg in enumerate(args[:-1]):
        if arg in flags:
            return Path(args[i + 1])
    return None


def safe_data(value, env):
    """Redact string leaves without corrupting JSON syntax or NULL values."""
    if isinstance(value, dict):
        return {redact(str(k), env): safe_data(v, env) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_data(v, env) for v in value]
    return redact(value, env) if isinstance(value, str) else value


def fixture_snapshot(connections, schema: str, entries: list[dict], limit: int = 200,
                     *, target_schema: str | None = None) -> dict:
    """Read only the schema created by the E2E fixture, before invoking the CLI.

    No arbitrary registry SQL is executed. Full fixture rows (before filters) are
    preserved as PostgreSQL text, including numeric scale and real NULLs.
    """
    from psycopg2 import sql

    if not re.fullmatch(r"cmp_e2e_[0-9a-f]{32}", schema):
        raise ValueError("Refusing to capture data outside an owned E2E schema")
    if len(connections) != 2 or limit < 1:
        raise ValueError("Expected two fixture connections and positive row limit")
    if target_schema is not None and target_schema != schema + "_target":
        raise ValueError("Refusing to capture an unowned target schema")
    schema_names = {schema: schema, "${E2E_SCHEMA}": schema}
    if target_schema is not None:
        schema_names.update({target_schema: target_schema, "${E2E_TARGET_SCHEMA}": target_schema})
    tables = []
    for entry in entries:
        if entry.get("schema") not in (schema, "${E2E_SCHEMA}"):
            raise ValueError("Refusing to capture a registry entry outside the fixture schema")
        table = entry["table"]
        target_schema_ref = entry.get("target_schema") or entry["schema"]
        if target_schema_ref not in schema_names:
            raise ValueError("Refusing to capture a target outside the owned E2E schemas")
        target_name = entry.get("target_table") or table
        item = {"schema": schema, "table": table, "target_schema": schema_names[target_schema_ref],
                "target_table": target_name, "enabled": entry.get("enabled", True)}
        for side, conn in zip(("source", "target"), connections, strict=True):
            side_schema, side_table = ((schema, table) if side == "source" else
                                       (item["target_schema"], target_name))
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT c.oid, c.relkind, c.relispopulated FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p', 'v', 'm')
                """, (side_schema, side_table))
                relation = cur.fetchone()
                if relation is None:
                    item[side] = {"exists": False}
                    continue
                cur.execute("""
                    SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
                           a.attnotnull, pg_catalog.pg_get_expr(d.adbin, d.adrelid)
                    FROM pg_catalog.pg_attribute a
                    LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                    WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
                    ORDER BY a.attnum
                """, (relation[0],))
                columns = [{"name": name, "type": typ, "not_null": not_null, "default": default}
                           for name, typ, not_null, default in cur.fetchall()]
                cur.execute("""
                    SELECT conname, pg_catalog.pg_get_constraintdef(oid)
                    FROM pg_catalog.pg_constraint WHERE conrelid = %s ORDER BY conname
                """, (relation[0],))
                constraints = [{"name": name, "definition": definition} for name, definition in cur.fetchall()]
                ident = sql.Identifier(side_schema, side_table)
                populated = relation[1] != "m" or relation[2]
                count, rows = None, []
                if populated:
                    cur.execute(sql.SQL("SELECT count(*) FROM {}").format(ident))
                    count = cur.fetchone()[0]
                    expressions = sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(c["name"])) for c in columns)
                    cur.execute(sql.SQL("SELECT v FROM (SELECT ARRAY[{}]::text[] AS v FROM {}) q "
                                        "ORDER BY pg_catalog.to_json(v)::text COLLATE \"C\" LIMIT %s").format(expressions, ident), (limit,))
                    rows = [row[0] for row in cur.fetchall()]
                # A readable CREATE TABLE skeleton derived from the live catalogs, not the fixture script.
                def quoted(name):
                    return sql.Identifier(name).as_string(conn)
                definitions = [quoted(c["name"]) + " " + c["type"] +
                               (" DEFAULT " + c["default"] if c["default"] is not None else "") +
                               (" NOT NULL" if c["not_null"] else "") for c in columns]
                definitions.extend("CONSTRAINT " + quoted(c["name"]) + " " + c["definition"] for c in constraints)
                ddl = "CREATE TABLE " + ident.as_string(conn) + " (\n    " + ",\n    ".join(definitions) + "\n);"
                kind = {"v": "VIEW", "m": "MATERIALIZED VIEW"}.get(relation[1], "TABLE")
                if kind in {"VIEW", "MATERIALIZED VIEW"}:
                    cur.execute("SELECT pg_catalog.pg_get_viewdef(%s::oid, true)", (relation[0],))
                    ddl = "CREATE " + kind + " " + ident.as_string(conn) + " AS\n" + cur.fetchone()[0].rstrip(";\n")
                    if not populated:
                        ddl += "\nWITH NO DATA"
                    ddl += ";"
                item[side] = {"exists": True, "kind": kind, "columns": columns, "constraints": constraints, "ddl": ddl,
                              "row_count": count, "rows": rows, "truncated": count is not None and count > len(rows)}
                if kind == "MATERIALIZED VIEW":
                    item[side]["populated"] = populated
        tables.append(item)
    return {"scope": "Full synthetic fixture objects before CLI period/WHERE filters; registry selection is not applied.",
            "row_limit": limit, "tables": tables}


def capture_cli(env: dict[str, str], args, invoke, *, fixture=None, expected=None):
    """Capture the exact CLI invocation before assertions; leave test semantics unchanged."""
    directory = CURRENT_CASE.get()
    if directory is None:
        return invoke()
    args = list(map(str, args))
    folder = directory / f"invocation-{len(list(directory.glob('invocation-*'))) + 1:02d}"
    folder.mkdir(parents=True, exist_ok=False)
    paths = {
        "config.yaml": _arg_path(args, "-c", "--config"),
        "registry.yaml": _arg_path(args, "-r", "--registry"),
        "report.json": _arg_path(args, "--json-out"),
        "summary.json": _arg_path(args, "--json-summary"),
        "comparison-report.html": _arg_path(args, "--html-out"),
    }
    # Files are the actual materialized inputs, including deliberately malformed YAML.
    def copy(name):
        path = paths[name]
        if path is not None and path.is_file():
            (folder / name).write_text(redact(path.read_text(encoding="utf-8"), env), encoding="utf-8")
    for name in ("config.yaml", "registry.yaml"):
        copy(name)
    safe_args = [next((name for name, path in paths.items() if path is not None and str(path) == arg), arg)
                 for arg in args]
    (folder / "command.txt").write_text(redact(shlex.join(["python", "-m", "dwh_compare", *safe_args]), env) + "\n", encoding="utf-8")
    # Only show variables required to interpret the YAML; never dump the process environment.
    variables = {k: ("<redacted>" if k.endswith("_PASSWORD") else redact(v, env))
                 for k, v in sorted(env.items()) if k in {"E2E_SCHEMA", "E2E_TARGET_SCHEMA"} or re.fullmatch(
                     r"E2E_(SOURCE|TARGET)_(HOST|PORT|DATABASE|USER|PASSWORD|SSLMODE)", k)}
    write_json(folder / "environment.json", variables)
    if expected is not None:
        write_json(folder / "expected.json", safe_data(expected, env))
    meta = {"exit_code": None, "cli_status": None}
    try:
        if fixture is not None:
            write_json(folder / "fixture-data.json", safe_data(fixture(), env))
        proc = invoke()
        meta["exit_code"] = proc.returncode
        for name, value in (("stdout.txt", proc.stdout), ("stderr.txt", proc.stderr)):
            (folder / name).write_text(redact(value or "", env), encoding="utf-8")
        return proc
    except subprocess.TimeoutExpired as exc:
        meta["error"] = f"CLI timed out after {exc.timeout}s"
        for name, value in (("stdout.txt", exc.stdout), ("stderr.txt", exc.stderr)):
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            (folder / name).write_text(redact(value or "", env), encoding="utf-8")
        raise
    except Exception as exc:
        meta["error"] = redact(f"{type(exc).__name__}: {exc}", env)
        raise
    finally:
        for name in ("report.json", "summary.json"):
            copy(name)
        html = paths["comparison-report.html"]
        if html is not None and html.is_file():
            content = html.read_text(encoding="utf-8")
            # Do not rewrite executable HTML: that could invalidate the CSP hashes.
            # Publish the exact CLI artifact only when it contains no redaction matches.
            decoded = unescape(content)
            if content == redact(content, env) and decoded == redact(decoded, env):
                (folder / "comparison-report.html").write_text(content, encoding="utf-8")
            else:
                meta["html_omitted"] = "HTML withheld because it requires credential redaction."
        report = paths["report.json"]
        if report is not None and report.is_file():
            try:
                meta["cli_status"] = json.loads(report.read_text(encoding="utf-8")).get("status")
            except (ValueError, AttributeError):
                pass
        write_json(folder / "invocation.json", meta)


def update_expected(expected, env):
    """Finalize expectations for the latest call (e.g. relative calendar tests)."""
    directory = CURRENT_CASE.get()
    if directory is not None:
        invocations = sorted(directory.glob("invocation-*"))
        if invocations:
            write_json(invocations[-1] / "expected.json", safe_data(expected, env))


def html_table(headers, rows):
    def cell(value):
        if value is None:
            return "<em>NULL</em>"
        if value == "":
            return "<code>''</code>"
        if isinstance(value, (dict, list, bool)):
            value = json.dumps(value, ensure_ascii=False)
        return escape(str(value))
    return ("<div class='scroll'><table><thead><tr>" + "".join(f"<th>{cell(h)}</th>" for h in headers) +
            "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows) +
            "</tbody></table></div>")


def fixture_panel(inv):
    path = inv / "fixture-data.json"
    data = read_json(path, None)
    if data is None:
        return "<p class='muted'>No fixture data captured (configuration-only test, setup failure, or capture disabled).</p>"
    parts = ["<h3>Input data · SOURCE / TARGET</h3>", f"<p>{escape(data['scope'])}</p>",
             f"<a href='{quote(inv.name)}/fixture-data.json'>Raw fixture data and schema (JSON)</a>"]
    for table in data["tables"]:
        title = f"{table['schema']}.{table['table']}"
        target_title = f"{table.get('target_schema', table['schema'])}.{table.get('target_table', table['table'])}"
        pair_title = title if title == target_title else f"{title} → {target_title}"
        parts.append(f"<h4>{escape(pair_title)}{' (disabled)' if not table['enabled'] else ''}</h4>")
        for side in ("source", "target"):
            info = table[side]
            object_title = title if side == "source" else target_title
            parts.append(f"<h4>{side.upper()} · {escape(object_title)}</h4>")
            if not info["exists"]:
                parts.append("<p>Table does not exist on this side.</p>")
                continue
            if info.get("populated") is False:
                parts.append("<p>Materialized view is not populated (WITH NO DATA); rows cannot be read.</p>")
            else:
                shown = len(info["rows"])
                parts.append(f"<p>{shown} of {info['row_count']} rows shown{' · truncated' if info['truncated'] else ''}</p>")
                parts.append(html_table([c["name"] for c in info["columns"]], info["rows"]))
            parts.append("<details><summary>Object structure (DDL and catalog metadata)</summary>")
            if info.get("ddl"):
                description = ("VIEW definition from live catalogs." if info.get("kind") in {"VIEW", "MATERIALIZED VIEW"} else
                               "CREATE TABLE skeleton from live catalogs; excludes indexes and storage settings.")
                parts.append(f"<p>{description}</p><pre>{escape(info['ddl'])}</pre>")
            parts.append(html_table(["Column", "PostgreSQL type", "NOT NULL", "Default"],
                         [[c["name"], c["type"], c["not_null"], c["default"]] for c in info["columns"]]))
            if info["constraints"]:
                parts.append(html_table(["Constraint", "Definition"], [[c["name"], c["definition"]] for c in info["constraints"]]))
            parts.append("</details>")
    return "".join(parts)


MISSING = object()


def expectation_rows(expected, actual, meta, stdout, stderr):
    """Display the declarative assertions, not a second test runner."""
    rows = []
    def compare(path, want, got):
        if isinstance(want, dict) and isinstance(got, dict):
            for k, v in want.items():
                compare(f"{path}.{k}", v, got.get(k, MISSING))
        else:
            # Lists are exact-length, but dictionaries nested in lists are subsets.
            if isinstance(want, list) and isinstance(got, list) and len(want) == len(got) and any(isinstance(x, (dict, list)) for x in want):
                if not want:
                    rows.append([path, want, got, "MATCH"])
                for i, (a, b) in enumerate(zip(want, got, strict=True)):
                    compare(f"{path}[{i}]", a, b)
                return
            rows.append([path, want, "<not available>" if got is MISSING else got,
                         "NOT AVAILABLE" if got is MISSING else "MATCH" if want == got else "MISMATCH"])

    if "exit" in expected:
        compare("CLI exit code", expected["exit"], meta.get("exit_code", MISSING))
    if "status" in expected:
        compare("Application status", expected["status"], actual.get("status", MISSING))
    results = actual.get("results", [])
    first = results[0] if results else {}
    if "result" in expected:
        compare("results[0]", expected["result"], first)
    if "results" in expected:
        compare("results", expected["results"], actual.get("results", MISSING))
    if "shared_snapshot" in expected:
        compare("shared_snapshot", expected["shared_snapshot"], actual.get("shared_snapshot", MISSING))
    for field, key in (("tables", "table"), ("table_statuses", "status")):
        if field in expected:
            compare(field, expected[field], [r.get(key) for r in results] if "results" in actual else MISSING)
    if "schema_diffs" in expected:
        compare("schema_diffs", expected["schema_diffs"], [[d["kind"], d["column"]] for d in first["schema_diffs"]] if "schema_diffs" in first else MISSING)
    if "sample_counts" in expected:
        from collections import Counter
        got = dict(Counter(s["status"] for s in first["samples"])) if "samples" in first else MISSING
        want = expected["sample_counts"]
        rows.append(["sample_counts", want, "<not available>" if got is MISSING else got,
                     "NOT AVAILABLE" if got is MISSING else "MATCH" if got == want else "MISMATCH"])
    if "sample_fields" in expected:
        changed = [s for s in first.get("samples", []) if s["status"] == "values_differ"]
        compare("sample_fields", expected["sample_fields"], {c["column"]: [c["source"], c["target"]] for c in changed[0]["columns"]} if len(changed) == 1 else MISSING)
    for field, text in (("error", stderr), ("error_contains", first.get("error") or "")):
        if field in expected:
            want = expected[field]
            rows.append([f"{field} contains", want, text, "MATCH" if want in text else "MISMATCH"])
    if expected.get("no_report"):
        compare("JSON report produced", False, meta.get("report_exists", bool(actual)))
        compare("JSON summary produced", False, meta.get("summary_exists", MISSING))
    for field, match in (("stdout_contains", True), ("stdout_absent", False)):
        for text in expected.get(field, []):
            compare(f"stdout contains {text!r}", match, text in stdout)
    return rows


def expectations_panel(inv, meta):
    expected = read_json(inv / "expected.json", None)
    if expected is None:
        return ""
    actual = read_json(inv / "report.json", {})
    stdout = (inv / "stdout.txt").read_text(encoding="utf-8") if (inv / "stdout.txt").exists() else ""
    stderr = (inv / "stderr.txt").read_text(encoding="utf-8") if (inv / "stderr.txt").exists() else ""
    observed = {**meta, "report_exists": (inv / "report.json").exists(), "summary_exists": (inv / "summary.json").exists()}
    rows = expectation_rows(expected, actual, observed, stdout, stderr)
    return ("<h3>Expected vs Actual</h3><p>Declarative checks shown below; pytest outcome remains authoritative, "
            "including additional invariants and cross-invocation assertions.</p>" +
            html_table(["Assertion", "Expected", "Actual", "Comparison"], rows) + file_panel(inv / "expected.json"))


STYLE = """
:root{color-scheme:light dark}body{font:15px/1.55 system-ui,sans-serif;max-width:1240px;margin:2rem auto;padding:0 1.2rem}a{color:#2676c6}h1,h2,h3{line-height:1.2}table{border-collapse:collapse;width:100%}th,td{padding:.55rem;text-align:left;border-bottom:1px solid #8885;vertical-align:top}th{position:sticky;top:0;background:Canvas}pre{overflow:auto;padding:1rem;background:color-mix(in srgb,CanvasText 5%,Canvas);border:1px solid #8885;border-radius:6px;white-space:pre-wrap;overflow-wrap:anywhere}details{margin:.6rem 0;border:1px solid #8885;border-radius:6px;padding:.6rem}summary{cursor:pointer;font-weight:600}code{overflow-wrap:anywhere}.passed{color:#16803c}.failed{color:#d34a40}.skipped{color:#a07816}.muted{opacity:.75}.badge{font-weight:700}input,select{padding:.5rem;margin:.3rem}nav{margin:1rem 0}.scroll{overflow:auto}td:first-child{overflow-wrap:anywhere}footer{margin:2rem 0;color:GrayText}
"""


def html_page(title: str, body: str) -> str:
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>\n")


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return default


def file_panel(path: Path, *, opened=False) -> str:
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    content = escape(text) if text else "<em>(empty)</em>"
    href = quote(path.parent.name) + "/" + quote(path.name)
    return (f"<details{' open' if opened else ''}><summary>{escape(path.name)}</summary>"
            f"<a href='{href}'>Open raw file</a><pre>{content}</pre></details>")


def render(base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    run = {k: os.getenv(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")}
    run_url = (f"https://github.com/{run['GITHUB_REPOSITORY']}/actions/runs/{run['GITHUB_RUN_ID']}"
               if run["GITHUB_REPOSITORY"] and run["GITHUB_RUN_ID"] else "")
    provenance = (f"<p>Commit: <code>{escape(run['GITHUB_SHA'])}</code> · "
                  f"Run: <a href='{escape(run_url, quote=True)}'>{escape(run['GITHUB_RUN_ID'])}</a> "
                  f"(attempt {escape(run['GITHUB_RUN_ATTEMPT'])})</p>" if run_url else "<p>Local E2E run</p>")
    # Publish only checked-in synthetic SQL, not arbitrary files from a database or environment.
    fixture_dir = base / "fixtures"
    fixture_dir.mkdir(exist_ok=True)
    names = ("common.sql", "source.sql", "target.sql", "same_database.sql")
    for name in names:
        path = Path(__file__).resolve().parent / name
        if path.is_file():
            (fixture_dir / name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    fixture_links = " · ".join(f"<a href='fixtures/{name}'>{name}</a>" for name in names if (fixture_dir / name).exists())
    rows = []
    counts: dict[str, int] = {}
    for folder in sorted((base / "cases").glob("*")):
        if not folder.is_dir():
            continue
        data = read_json(folder / "test.json", {})
        node = data.get("nodeid", folder.name)
        status = data.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
        parts = ["<nav><a href='../../index.html'>← All scenarios</a></nav>", f"<h1>{escape(node)}</h1>", provenance,
                 f"<p>pytest: <strong class='{escape(status)}'>{escape(status.upper())}</strong> · "
                 f"{data.get('duration', 0):.3f}s</p>"]
        if fixture_links:
            parts.append("<p>Fixture SQL: " + fixture_links.replace("href='fixtures/", "href='../../fixtures/") + "</p>")
        expected = data.get("expected", {})
        if expected:
            parts.append(f"<p>Expected CLI exit: <b>{escape(str(expected.get('exit', '—')))}</b> · "
                         f"expected application status: <b>{escape(str(expected.get('status', '—')))}</b></p>")
        for phase in data.get("phases", {}).values():
            if phase.get("detail"):
                parts.append(f"<details open><summary>pytest diagnostic</summary><pre>{escape(phase['detail'])}</pre></details>")
        invocations = sorted(folder.glob("invocation-*"))
        summaries = []
        for inv in invocations:
            meta = read_json(inv / "invocation.json", {})
            summary = f"exit {meta.get('exit_code', '—')} / {meta.get('cli_status') or 'no report'}"
            summaries.append(summary)
            parts.append(f"<h2>{escape(inv.name)} · {escape(summary)}</h2>")
            if meta.get("error"):
                parts.append(f"<p>{escape(meta['error'])}</p>")
            for name in ("command.txt", "config.yaml", "registry.yaml", "environment.json"):
                parts.append(file_panel(inv / name, opened=name in {"config.yaml", "registry.yaml"}))
            parts.append(fixture_panel(inv))
            parts.append(expectations_panel(inv, meta))
            if (inv / "comparison-report.html").is_file():
                parts.append(f"<p><a href='{quote(inv.name)}/comparison-report.html'>Open actual comparison HTML report</a></p>")
            if meta.get("html_omitted"):
                parts.append(f"<p>{escape(meta['html_omitted'])}</p>")
            for name in ("stdout.txt", "stderr.txt", "report.json", "summary.json"):
                parts.append(file_panel(inv / name, opened=name == "stdout.txt"))
            if not (inv / "report.json").exists():
                parts.append("<p class='muted'>No JSON report was produced (e.g. validation rejection or CLI list command).</p>")
        if not invocations:
            parts.append("<p>No CLI invocation captured; see pytest outcome above.</p>")
        (folder / "index.html").write_text(html_page(node, "".join(parts)), encoding="utf-8")
        title = node.rsplit("::", 1)[-1]
        rows.append(f"<tr data-status='{escape(status, quote=True)}'><td><a href='cases/{quote(folder.name)}/index.html'>"
                    f"{escape(title)}</a></td><td class='badge {escape(status)}'>{escape(status.upper())}</td>"
                    f"<td>{escape(' · '.join(summaries) or '—')}</td><td>{data.get('duration', 0):.3f}s</td></tr>")
    count_text = " · ".join(f"{n} {name}" for name, n in sorted(counts.items())) or "No scenarios captured"
    links = " · ".join(label for filename, label in (
        ("e2e-results.xml", "<a href='e2e-results.xml'>JUnit XML</a>"),
        ("comparison-report.html", "<a href='comparison-report.html'>Comparison HTML report (synthetic data)</a>"),
        ("tui-overview.svg", "<a href='tui-overview.svg'>TUI Overview (synthetic data)</a>"),
        ("tui-diff.svg", "<a href='tui-diff.svg'>TUI Diffs (synthetic data)</a>"),
        ("tui.svg", "<a href='tui.svg'>TUI screenshot (synthetic data)</a>"),
    ) if (base / filename).is_file())
    body = ("<h1>DWH Compare · E2E evidence</h1>" + provenance +
            "<p>Actual CLI input and output from synthetic PostgreSQL fixtures. pytest PASS and application FAIL are different: expected differences are valid tests. Passwords are redacted.</p>"
            f"<h2>{len(rows)} scenarios · {escape(count_text)}</h2><nav>{links}</nav><p>Fixture SQL: {fixture_links}</p>"
            "<label>Find scenario <input id='search' placeholder='ignore, grouped, date…'></label>"
            "<label>pytest status <select id='status'><option value=''>All</option><option>passed</option><option>failed</option><option>skipped</option><option>unknown</option></select></label>"
            "<div class='scroll'><table><thead><tr><th>Scenario</th><th>pytest</th><th>Actual CLI result(s)</th><th>Duration</th></tr></thead><tbody>" + "".join(rows) +
            "</tbody></table></div><script>const q=document.getElementById('search'),s=document.getElementById('status');function filter(){for(const r of document.querySelectorAll('tbody tr'))r.hidden=!r.textContent.toLowerCase().includes(q.value.toLowerCase())||!!s.value&&r.dataset.status!==s.value;}q.addEventListener('input',filter);s.addEventListener('change',filter);</script>"
            "<footer>Generated from actual test subprocesses. No credentials or production data intended.</footer>")
    (base / "index.html").write_text(html_page("DWH Compare E2E results", body), encoding="utf-8")
    (base / ".nojekyll").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    render(parser.parse_args().directory)
