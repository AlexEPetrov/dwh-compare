"""Black-box tests of named SOURCE/TARGET objects in a single PostgreSQL database."""
from __future__ import annotations

from contextlib import ExitStack
from html import unescape
import json
import os
from uuid import uuid4

import pytest
import yaml

from .evidence import CURRENT_CASE
from .test_cli import HERE, _assert_reports, _cli, _endpoint_env, _env, _run

pytestmark = [pytest.mark.e2e, pytest.mark.integration]
CASES = yaml.safe_load((HERE / "same_database_cases.yaml").read_text(encoding="utf-8"))["cases"]


@pytest.fixture(scope="module")
def same_database():
    """Use only SOURCE DSN; create two owned schemas on a single disposable DB."""
    dsn = os.getenv("DWH_COMPARE_TEST_SOURCE_DSN")
    if not dsn:
        if os.getenv("DWH_COMPARE_REQUIRE_E2E") == "1":
            pytest.fail("Same-database E2E requires a disposable SOURCE PostgreSQL DSN")
        pytest.skip("Set DWH_COMPARE_TEST_SOURCE_DSN to a disposable test database")
    import psycopg2
    from psycopg2 import sql

    schema = f"cmp_e2e_{uuid4().hex}"
    target_schema = schema + "_target"
    env = _env(schema)
    env["E2E_TARGET_SCHEMA"] = target_schema
    _endpoint_env(env, "SOURCE", dsn)
    _endpoint_env(env, "TARGET", dsn)
    with ExitStack() as cleanup:
        conn = psycopg2.connect(dsn)
        cleanup.callback(conn.close)
        conn.autocommit = True

        def drop_owned(name):
            with conn.cursor() as cur:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))

        for name in (schema, target_schema):
            with conn.cursor() as cur:
                cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
            cleanup.callback(drop_owned, name)
        fixture = (HERE / "same_database.sql").read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(fixture.replace("__SCHEMA__", schema).replace("__TARGET_SCHEMA__", target_schema))
        yield env, (conn, conn)


def _resolve(value, env):
    """Resolve just the two owned schema placeholders, never credentials."""
    if isinstance(value, dict):
        return {k: _resolve(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, env) for v in value]
    if isinstance(value, str):
        for name in ("E2E_SCHEMA", "E2E_TARGET_SCHEMA"):
            value = value.replace("${" + name + "}", env[name])
    return value


@pytest.mark.parametrize("case", CASES + [
    {**next(c for c in CASES if c["id"] == "same-db-one-backend"),
     "id": "same-db-one-backend-shared-server-config", "shared_config": True},
], ids=lambda c: c["id"])
def test_same_database_cli(tmp_path, same_database, case):
    env, connections = same_database
    # Keep registry placeholders in the materialized YAML so actual CLI expansion is tested.
    case = {**case, "html": True, "shared_snapshot": True}
    if case.get("shared_config"):
        case["config"] = yaml.safe_load((HERE / "config.shared.yaml").read_text(encoding="utf-8"))
    for name in ("tables", "error_contains"):
        if name in case:
            case[name] = _resolve(case[name], env)
    entries = [case["entry"]] if "entry" in case else case["entries"]
    selected = [e for e in entries if e.get("label") == "changed"] if case["id"] == "same-db-select-by-label" else entries
    expected = []
    for entry in selected:
        source = f"{env['E2E_SCHEMA']}.{entry['table']}"
        target = f"{_resolve(entry.get('target_schema', env['E2E_SCHEMA']), env)}.{entry.get('target_table', entry['table'])}"
        expected.append({"source_object": source, "target_object": target})
    case["results"] = [{**r, **names} for r, names in zip(case.get("results", [{} for _ in expected]), expected, strict=True)]
    proc, full, summary = _run(tmp_path, case, env, connections)
    report = _assert_reports(proc, full, summary, case, env)
    assert report["source_snapshot"] == report["target_snapshot"]
    html_path = tmp_path / "report.html"
    assert html_path.is_file(), (proc.stdout, proc.stderr)
    html = unescape(html_path.read_text(encoding="utf-8"))
    assert "SOURCE and TARGET share one read-only database snapshot" in html
    for result in report["results"]:
        assert result["source_object"] in html
        assert result["target_object"] in html
    if case["id"] == "same-db-changed-view":
        assert report["results"][0]["samples"][0]["key"] == {"nk": "2"}
        assert "200" in html and "201" in html
        converted = tmp_path / "converted.html"
        conversion = _cli(env, "report", full, "--html-out", converted, expected={"exit": 0})
        assert conversion.returncode == 0, (conversion.stdout, conversion.stderr)
        assert converted.read_bytes() == html_path.read_bytes()

    # Ensure Pages evidence really describes the requested physical objects, not
    # SOURCE twice. Do not require public HTML when credential redaction withholds it.
    folder = CURRENT_CASE.get()
    if folder is not None:
        inv = folder / "invocation-01"
        evidence = json.loads((inv / "fixture-data.json").read_text(encoding="utf-8"))
        assert len(evidence["tables"]) == len(entries)
        for entry, captured in zip(entries, evidence["tables"], strict=True):
            assert captured["schema"] == env["E2E_SCHEMA"]
            assert captured["table"] == entry["table"]
            assert captured["target_schema"] == _resolve(entry.get("target_schema", env["E2E_SCHEMA"]), env)
            assert captured["target_table"] == entry.get("target_table", entry["table"])
        if case["id"] == "same-db-changed-view":
            captured = evidence["tables"][0]
            assert captured["source"]["kind"] == captured["target"]["kind"] == "VIEW"
            assert '"New View"' in captured["target"]["ddl"]
            assert captured["source"]["rows"] != captured["target"]["rows"]
        if case["id"] == "same-db-missing-target-and-continue":
            assert evidence["tables"][0]["target"] == {"exists": False}
        if case["id"] == "same-db-matview-changed-cross-schema":
            captured = evidence["tables"][0]
            for side in ("source", "target"):
                assert captured[side]["kind"] == "MATERIALIZED VIEW"
                assert captured[side]["populated"] is True
                assert "CREATE MATERIALIZED VIEW" in captured[side]["ddl"]
                assert captured[side]["row_count"] == 4
            assert captured["source"]["rows"] != captured["target"]["rows"]
        if case["id"] == "same-db-matview-unpopulated-and-continue":
            captured = evidence["tables"][0]["target"]
            assert captured["kind"] == "MATERIALIZED VIEW"
            assert captured["populated"] is False and captured["row_count"] is None
            assert captured["rows"] == [] and "WITH NO DATA" in captured["ddl"]
        meta = json.loads((inv / "invocation.json").read_text(encoding="utf-8"))
        if "html_omitted" not in meta:
            assert (inv / "comparison-report.html").read_bytes() == html_path.read_bytes()
