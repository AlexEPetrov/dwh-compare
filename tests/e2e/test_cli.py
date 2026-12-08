"""Black-box CLI E2E. No imports from dwh_compare, no mocks of the database or CLI."""
from __future__ import annotations

import json
from contextlib import ExitStack
import os
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
import yaml

from .evidence import CURRENT_CASE, capture_cli, fixture_snapshot, update_expected

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MATRIX = yaml.safe_load((HERE / "cases.yaml").read_text(encoding="utf-8"))
BASE_CONFIG = HERE / "config.yaml"
BASE_REGISTRY = HERE / "registry.yaml"
SCHEMA_VAR = "${E2E_SCHEMA}"
pytestmark = pytest.mark.e2e


def _env(schema="e2e_unused"):
    env = os.environ.copy()
    env["E2E_SCHEMA"] = schema
    env.pop("E2E_UNSET_REQUIRED", None)
    env.update(PYTHONPATH=str(ROOT / "src"), NO_COLOR="1", COLUMNS="180", PYTHONUTF8="1")
    for side in ("SOURCE", "TARGET"):
        for name, value in {"HOST": "127.0.0.1", "PORT": "1", "DATABASE": "unused",
                            "USER": "unused", "PASSWORD": "", "SSLMODE": "prefer"}.items():
            env[f"E2E_{side}_{name}"] = value
    return env


def _endpoint_env(env, side, dsn):
    from psycopg2.extensions import parse_dsn
    parsed = parse_dsn(dsn)
    for name, default in {"host": "localhost", "port": "5432", "dbname": "",
                          "user": "", "password": "", "sslmode": "prefer"}.items():
        key = "DATABASE" if name == "dbname" else name.upper()
        env[f"E2E_{side}_{key}"] = parsed.get(name, default)


def _sql(conn, filename, schema):
    # Schema is generated locally (lower-case ASCII letters and digits only).
    with conn.cursor() as cur:
        cur.execute((HERE / filename).read_text(encoding="utf-8").replace("__SCHEMA__", schema))


@pytest.fixture(scope="module")
def databases():
    source = os.getenv("DWH_COMPARE_TEST_SOURCE_DSN")
    target = os.getenv("DWH_COMPARE_TEST_TARGET_DSN")
    if not source or not target:
        if os.getenv("DWH_COMPARE_REQUIRE_E2E") == "1":
            pytest.fail("E2E requires both disposable PostgreSQL DSNs")
        pytest.skip("Set both disposable PostgreSQL test DSNs")
    import psycopg2
    from psycopg2 import sql
    schema = f"cmp_e2e_{uuid4().hex}"
    opened = []
    env = _env(schema)
    def drop_schema(conn):
        with conn.cursor() as cur:
            cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
    with ExitStack() as cleanup:
        for side, dsn in (("SOURCE", source), ("TARGET", target)):
            conn = psycopg2.connect(dsn)
            cleanup.callback(conn.close)
            opened.append(conn)
            conn.autocommit = True
            with conn.cursor() as cur:
                # CREATE without IF NOT EXISTS detects aliased endpoints. Only drop owned schemas.
                cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            cleanup.callback(drop_schema, conn)
            _sql(conn, "common.sql", schema)
            _sql(conn, f"{side.lower()}.sql", schema)
            _endpoint_env(env, side, dsn)
        yield env, opened


def _write_yaml(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _files(tmp_path, case):
    config_path, registry_path = tmp_path / "config.yaml", tmp_path / "registry.yaml"
    config = yaml.safe_load(BASE_CONFIG.read_text(encoding="utf-8"))
    config.update(case.get("config", {}))
    registry = yaml.safe_load(BASE_REGISTRY.read_text(encoding="utf-8"))
    if "entry" in case or "entries" in case:
        entries = case.get("entries", [case.get("entry")])
        registry = {"tables": [{"schema": SCHEMA_VAR, **entry} for entry in entries]}
    if case.get("registry_form") == "list":
        registry = registry["tables"]
    for path, data, raw in ((config_path, config, "raw_config"), (registry_path, registry, "raw_registry")):
        if raw in case:
            path.write_text(case[raw], encoding="utf-8")
        else:
            _write_yaml(path, data)
    return config_path, registry_path


def _cli(env, *args, fixture=None, expected=None):
    return capture_cli(env, args, lambda: subprocess.run(
        [sys.executable, "-m", "dwh_compare", *map(str, args)], cwd=ROOT,
        env=env, text=True, encoding="utf-8", capture_output=True, timeout=45),
        fixture=fixture, expected=expected)


def _run(tmp_path, case, env, connections=None):
    cfg, reg = _files(tmp_path, case)
    full_path, summary_path = tmp_path / "report.json", tmp_path / "summary.json"
    args = [arg.replace(SCHEMA_VAR, env["E2E_SCHEMA"]) for arg in case.get("args", [])]
    def snapshot():
        registry = yaml.safe_load(reg.read_text(encoding="utf-8"))
        entries = registry if isinstance(registry, list) else registry["tables"]
        return fixture_snapshot(connections, env["E2E_SCHEMA"], entries,
                                target_schema=env.get("E2E_TARGET_SCHEMA"))

    # Only DB-backed tests supply the already-owned disposable fixture connections.
    expected = {k: case[k] for k in ("exit", "status", "result", "tables", "table_statuses",
                                    "schema_diffs", "sample_counts", "sample_fields", "error_contains", "error",
                                    "results", "shared_snapshot") if k in case}
    if "error" in case:
        expected.update(exit=2, no_report=True)
    if case.get("html"):
        args.extend(["--html-out", str(tmp_path / "report.html")])
    proc = _cli(env, "run", "-c", cfg, "-r", reg, "-p", case.get("period", "all"),
                "--json-out", full_path, "--json-summary", summary_path, *args,
                fixture=snapshot if connections is not None else None, expected=expected)
    return proc, full_path, summary_path


def _subset(actual, expected, path="result"):
    if isinstance(expected, dict):
        assert isinstance(actual, dict), (path, actual, expected)
        for key, value in expected.items():
            assert key in actual, (path, key, actual)
            _subset(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), (path, actual, expected)
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            _subset(a, e, f"{path}[{i}]")
    else:
        assert actual == expected, (path, actual, expected)


def _assert_reports(proc, full_path, summary_path, case, env):
    assert proc.returncode == case["exit"], (proc.stdout, proc.stderr)
    assert full_path.is_file() and summary_path.is_file(), (proc.stdout, proc.stderr)
    full = json.loads(full_path.read_text(encoding="utf-8"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert full["status"] == case["status"]
    assert full["ok"] is (case["status"] == "PASS")
    assert f"RESULT: {case['status']}" in proc.stdout
    assert full["source_snapshot"]["database"] == env["E2E_SOURCE_DATABASE"]
    assert full["target_snapshot"]["database"] == env["E2E_TARGET_DATABASE"]
    assert full["period_timezone"] == case.get("config", {}).get("period_timezone", "UTC")
    assert {k: v for k, v in summary.items() if k != "results"} == {k: v for k, v in full.items() if k != "results"}
    rows = full["results"]
    assert len(rows) == len(summary["results"])
    assert full["summary"]["tables"] == len(rows)
    assert full["summary"]["data_checked"] == sum(r["data_status"] in ("pass", "fail") for r in rows)
    for name in ("ok", "differ", "error", "skipped"):
        assert full["summary"][name] == sum(r["status"] == name for r in rows)
    for r, s in zip(rows, summary["results"], strict=True):
        assert s == {**{k: v for k, v in r.items() if k not in ("samples", "duplicate_samples")},
                     "sample_count": len(r["samples"]), "duplicate_sample_count": len(r["duplicate_samples"])}
        if r["data_status"] in ("pass", "fail"):
            assert r["source_count"] == r["matched"] + r["values_differ"] + r["missing_in_target"]
            assert r["target_count"] == r["matched"] + r["values_differ"] + r["missing_in_source"]
    if "tables" in case:
        assert [r["table"] for r in rows] == case["tables"]
    if "table_statuses" in case:
        assert [r["status"] for r in rows] == case["table_statuses"]
    if "entry" in case:
        assert len(rows) == 1
    first = rows[0]
    _subset(first, case.get("result", {}))
    if "results" in case:
        _subset(rows, case["results"], "results")
    if "shared_snapshot" in case:
        assert full["shared_snapshot"] is case["shared_snapshot"]
    if "error_contains" in case:
        assert case["error_contains"] in first["error"]
    if "schema_diffs" in case:
        assert [[d["kind"], d["column"]] for d in first["schema_diffs"]] == case["schema_diffs"]
    if "sample_counts" in case:
        assert dict(Counter(s["status"] for s in first["samples"])) == case["sample_counts"]
    if "sample_fields" in case:
        changed = [s for s in first["samples"] if s["status"] == "values_differ"]
        assert len(changed) == 1
        fields = {c["column"]: [c["source"], c["target"]] for c in changed[0]["columns"]}
        _subset(fields, case["sample_fields"])
    return full


@pytest.mark.integration
@pytest.mark.parametrize("case", MATRIX["cases"], ids=lambda c: c["id"])
def test_cli_database_case(tmp_path, databases, case):
    base_env, connections = databases
    env = base_env.copy()
    for name in case.get("unset_env", []):
        env.pop(name, None)
    report = _assert_reports(*_run(tmp_path, case, env, connections), case, env)
    if case["id"].startswith("matview-cross-db-"):
        html = (tmp_path / "report.html").read_text(encoding="utf-8")
        name = f"{env['E2E_SCHEMA']}.{case['entry']['table']}"
        assert report["results"][0]["source_object"] == name
        assert report["results"][0]["target_object"] == name
        assert name in html
    # Test the evidence itself against known fixture rows and live catalog differences.
    evidence_dir = CURRENT_CASE.get()
    if evidence_dir is not None:
        captured = json.loads((evidence_dir / "invocation-01" / "fixture-data.json").read_text(encoding="utf-8"))
        if case["id"] == "grouped-key-multiplicity":
            table = captured["tables"][0]
            assert table["source"]["row_count"] == table["target"]["row_count"] == 4
            assert ["a", "10.00"] in table["source"]["rows"]
            assert ["a", "11"] in table["target"]["rows"]
            assert [None, "5"] in table["source"]["rows"]
        if case["id"] == "schema-missing-column-and-precision":
            table = captured["tables"][0]
            assert "numeric(10,2)" in table["source"]["ddl"]
            assert "numeric(12,3)" in table["target"]["ddl"]
            assert any(c["name"] == "audit" for c in table["source"]["columns"])
            assert all(c["name"] != "audit" for c in table["target"]["columns"])


@pytest.mark.parametrize("case", MATRIX["invalid"], ids=lambda c: c["id"])
def test_cli_invalid_configuration(tmp_path, case):
    proc, full, summary = _run(tmp_path, case, _env())
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert case["error"] in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stderr
    assert not full.exists() and not summary.exists()


@pytest.mark.parametrize("show_all", [False, True])
def test_list_tables(tmp_path, show_all):
    _, registry = _files(tmp_path, {})
    expected = {"exit": 0, "stdout_contains": ["e2e_unused.facts", "e2e_unused.clean"],
                "stdout_absent": [] if show_all else ["not_created"]}
    if show_all:
        expected["stdout_contains"].append("not_created")
    proc = _cli(_env(), "list-tables", "-r", registry, *(["--all"] if show_all else []), expected=expected)
    assert proc.returncode == 0, proc.stderr
    assert "e2e_unused.facts" in proc.stdout and "e2e_unused.clean" in proc.stdout
    assert ("not_created" in proc.stdout) is show_all


@pytest.mark.integration
@pytest.mark.parametrize("period,offset", [("today", 0), ("yesterday", -1)])
def test_relative_calendar_period(tmp_path, databases, period, offset):
    env, connections = databases
    case = {"entry": {"table": "auto_date", "date_column": "created_at"},
            "period": period, "exit": 0, "status": "PASS"}
    before = datetime.now(timezone.utc).date() + timedelta(days=offset)
    proc, full, summary = _run(tmp_path, case, env, connections)
    after = datetime.now(timezone.utc).date() + timedelta(days=offset)
    # The fixture has a deliberately changed row on Oct 26; remain valid even on that day.
    actual = json.loads(full.read_text(encoding="utf-8")) if full.exists() else {}
    if actual.get("period", {}).get("start") == "2026-10-26":
        case.update(exit=1, status="FAIL")
    update_expected({"exit": case["exit"], "status": case["status"]}, env)
    report = _assert_reports(proc, full, summary, case, env)
    assert report["period"]["start"] in {before.isoformat(), after.isoformat()}
    assert report["period"]["start"] == report["period"]["end"]


@pytest.mark.integration
def test_shared_server_two_databases(tmp_path, databases):
    """Exercise server/source_database/target_database, not just explicit endpoints."""
    import psycopg2
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn

    base_env, (source, _) = databases
    env = base_env.copy()
    name = f"cmp_e2e_db_{uuid4().hex}"
    schema = env["E2E_SCHEMA"]
    dsn = os.environ["DWH_COMPARE_TEST_SOURCE_DSN"]
    created = False
    target = None
    try:
        with source.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            created = True
        target = psycopg2.connect(make_dsn(dsn, dbname=name))
        target.autocommit = True
        with target.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        _sql(target, "common.sql", schema)
        _sql(target, "target.sql", schema)
        env["E2E_TARGET_DATABASE"] = name
        case = {
            "config": yaml.safe_load((HERE / "config.shared.yaml").read_text(encoding="utf-8")),
            "entry": {"table": "clean"}, "exit": 0, "status": "PASS", "result": {"matched": 2},
        }
        _assert_reports(*_run(tmp_path, case, env, (source, target)), case, env)
    finally:
        if target is not None:
            target.close()
        if created:
            with source.cursor() as cur:
                cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.mark.integration
def test_report_samples_reproducible(tmp_path, databases):
    env, connections = databases
    case = next(c for c in MATRIX["cases"] if c["id"] == "sample-limit-per-category")
    reports = []
    for name in ("first", "second"):
        work = tmp_path / name
        work.mkdir()
        result = _assert_reports(*_run(work, case, env, connections), case, env)["results"]
        reports.append([{k: v for k, v in r.items() if k != "duration_seconds"} for r in result])
    assert reports[0] == reports[1]
