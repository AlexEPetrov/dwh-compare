"""Exercise the actual PostgreSQL SQL, snapshots, and diagnostic queries.

Use two disposable databases. Never point these tests at production.
"""
from __future__ import annotations

import os
from datetime import date
from uuid import uuid4

import pytest

from dwh_compare.models import AppConfig, DatabaseConfig, Period, TableEntry

SOURCE_DSN = os.environ.get("DWH_COMPARE_TEST_SOURCE_DSN")
TARGET_DSN = os.environ.get("DWH_COMPARE_TEST_TARGET_DSN")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not SOURCE_DSN or not TARGET_DSN, reason="Set both disposable PostgreSQL test DSNs"
)]


@pytest.fixture
def pair():
    import psycopg2
    from psycopg2.extensions import parse_dsn
    from psycopg2 import sql
    from dwh_compare.db import connect
    from dwh_compare.comparator import run_comparison

    schema = f"cmp_test_{uuid4().hex}"
    writers = []
    try:
        for dsn in (SOURCE_DSN, TARGET_DSN):
            conn = psycopg2.connect(dsn)
            conn.autocommit = True
            writers.append(conn)
        # Reject aliases of the same database, not merely equal DSN strings.
        with writers[0].cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        with writers[1].cursor() as cur:
            cur.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname=%s)", (schema,))
            if cur.fetchone()[0]:
                pytest.fail("Source and target test DSNs resolve to the same database")
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def config_for(dsn):
            d = parse_dsn(dsn)
            return DatabaseConfig(host=d.get("host", "localhost"), port=int(d.get("port", "5432")),
                                  database=d["dbname"], user=d["user"], password=d.get("password", ""),
                                  sslmode=d.get("sslmode"))

        class Pair:
            def execute(self, side, statement, params=None):
                with writers[side].cursor() as cur:
                    cur.execute(statement.format(schema=schema), params)

            def both(self, statement, params=None):
                for side in (0, 1):
                    self.execute(side, statement, params)

            def entry(self, table="t", **kwargs):
                return TableEntry(schema=schema, table=table, **kwargs)

            def config(self, **kwargs):
                return AppConfig(source=config_for(SOURCE_DSN), target=config_for(TARGET_DSN), **kwargs)

            def run(self, *entries, period=None, **kwargs):
                cfg = self.config(**kwargs)
                with connect(cfg.source_db) as src, connect(cfg.target_db) as tgt:
                    return run_comparison(src, tgt, entries, cfg, period)

        yield Pair()
    finally:
        for conn in writers:
            try:
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
            finally:
                conn.close()


def test_numeric_scale_and_integer_zeroes(pair):
    pair.both("CREATE TABLE {schema}.t (nk text PRIMARY KEY, amount numeric)")
    pair.execute(0, "INSERT INTO {schema}.t VALUES ('same', 100.00), ('diff', 100), ('zero', 0.000)")
    pair.execute(1, "INSERT INTO {schema}.t VALUES ('same', 100), ('diff', 10), ('zero', 0)")
    report = pair.run(pair.entry())
    r = report.results[0]
    assert report.status == "FAIL"
    assert (r.matched, r.values_differ) == (2, 1)
    assert r.column_diff_counts == {"amount": 1}
    assert [(c.source, c.target) for c in r.samples[0].columns] == [("100", "10")]


def test_null_and_separator_are_not_ambiguous(pair):
    pair.both("CREATE TABLE {schema}.t (nk text PRIMARY KEY, a text, b text)")
    pair.execute(0, "INSERT INTO {schema}.t VALUES (%s,%s,%s), (%s,%s,%s), (%s,%s,%s)",
                 ("sep", "a\x1fb", "c", "null", None, "x", "empty", "", "x"))
    pair.execute(1, "INSERT INTO {schema}.t VALUES (%s,%s,%s), (%s,%s,%s), (%s,%s,%s)",
                 ("sep", "a", "b\x1fc", "null", "\\x00", "x", "empty", None, "x"))
    r = pair.run(pair.entry()).results[0]
    assert r.values_differ == 3
    assert r.column_diff_counts == {"a": 3, "b": 1}


def test_duplicate_business_key_and_grouped_mode(pair):
    pair.both("CREATE TABLE {schema}.t (rid integer PRIMARY KEY, nk text, amount numeric)")
    pair.execute(0, "INSERT INTO {schema}.t VALUES (1,'x',200)")
    pair.execute(1, "INSERT INTO {schema}.t VALUES (3,'x',500),(4,'x',200)")
    r = pair.run(pair.entry(keys=["nk"])).results[0]
    assert r.data_status == "invalid_key" and r.target_count == 2 and r.target_duplicate_keys == 1
    r = pair.run(pair.entry(keys=["nk"], mode="grouped_key")).results[0]
    assert (r.matched, r.missing_in_source, r.values_differ) == (1, 1, 0)
    assert r.samples[0].columns[0].target == "500"


def test_multiset_normalized_hash_and_multiplicity(pair):
    pair.both("CREATE TABLE {schema}.t (rid integer PRIMARY KEY, amount numeric)")
    pair.execute(0, "INSERT INTO {schema}.t VALUES (1,10.00),(2,10.0),(3,30)")
    pair.execute(1, "INSERT INTO {schema}.t VALUES (5,10),(6,40.000)")
    r = pair.run(pair.entry()).results[0]
    assert r.mode == "multiset"
    assert (r.matched, r.missing_in_target, r.missing_in_source) == (1, 2, 1)
    assert {c.source for s in r.samples for c in s.columns if s.status == "missing_in_target"} == {"10", "30"}
    assert {c.target for s in r.samples for c in s.columns if s.status == "missing_in_source"} == {"40"}


def test_schema_change_and_column_order(pair):
    pair.execute(0, "CREATE TABLE {schema}.t (nk text PRIMARY KEY, v numeric(12,2))")
    pair.execute(1, "CREATE TABLE {schema}.t (v numeric(12,2), nk text PRIMARY KEY)")
    pair.both("INSERT INTO {schema}.t (nk,v) VALUES ('x',1)")
    assert pair.run(pair.entry()).ok
    pair.execute(1, "ALTER TABLE {schema}.t ADD COLUMN extra text")
    r = pair.run(pair.entry()).results[0]
    assert r.schema_status == "fail" and r.data_status == "not_checked" and r.source_count is None
    assert r.schema_diffs[0].column == "extra"
    pair.execute(1, "ALTER TABLE {schema}.t DROP COLUMN extra, ALTER COLUMN v TYPE numeric(12,3)")
    r = pair.run(pair.entry()).results[0]
    assert any(d.kind == "column_definition" and d.column == "v" for d in r.schema_diffs)


def test_scope_nullable_keys_and_precision(pair):
    pair.both("CREATE TABLE {schema}.t (nk text, d date, active boolean, v double precision)")
    pair.both("INSERT INTO {schema}.t VALUES (NULL,'2026-10-24',true,99), (NULL,'2026-10-25',false,88)")
    pair.execute(0, "INSERT INTO {schema}.t VALUES (NULL,'2026-10-25',true,0.12345671)")
    pair.execute(1, "INSERT INTO {schema}.t VALUES (NULL,'2026-10-25',true,0.12345672)")
    r = pair.run(pair.entry(keys=["nk"], date_column="d", where="active"),
                 period=Period(start=date(2026,10,25),end=date(2026,10,25))).results[0]
    assert (r.source_count, r.target_count, r.values_differ) == (1, 1, 1)
    assert r.samples[0].key == {"nk": None}
    assert r.samples[0].columns[0].source == "0.12345671"
    assert r.samples[0].columns[0].target == "0.12345672"


def test_savepoint_and_incomplete(pair):
    pair.both("CREATE TABLE {schema}.t (nk text PRIMARY KEY, v integer)")
    pair.both("CREATE TABLE {schema}.u (nk text PRIMARY KEY, v integer)")
    pair.both("INSERT INTO {schema}.u VALUES ('ok', 1)")
    report = pair.run(pair.entry(where="nonexistent_column > 0"), pair.entry("u"))
    assert report.status == "ERROR"
    assert [r.status for r in report.results] == ["error", "ok"]
    assert report.exit_code(False) == 2
    report = pair.run(pair.entry(), period=Period(start=date(2026,10,25),end=date(2026,10,25)))
    assert report.status == "INCOMPLETE" and report.exit_code(False) == 3


def test_repeatable_read_snapshot(pair):
    from dwh_compare.db import connect
    from dwh_compare.comparator import run_comparison
    pair.both("CREATE TABLE {schema}.t (nk text PRIMARY KEY, v integer)")
    pair.both("INSERT INTO {schema}.t VALUES ('x', 1)")
    cfg = pair.config()
    with connect(cfg.source_db) as src, connect(cfg.target_db) as tgt:
        # Establish each snapshot before a concurrent commit; both scans must see old state.
        for conn in (src, tgt):
            with conn.cursor() as cur:
                cur.execute("SELECT txid_current_snapshot()")
        pair.execute(1, "UPDATE {schema}.t SET v=2")
        report = run_comparison(src, tgt, [pair.entry()], cfg, None)
        assert report.ok
    assert pair.run(pair.entry()).status == "FAIL"


def test_partial_ignored_pk_and_key_only(pair):
    pair.both("CREATE TABLE {schema}.t (rid integer, nk text, PRIMARY KEY(rid,nk))")
    pair.both("INSERT INTO {schema}.t VALUES (1,'x')")
    assert pair.run(pair.entry()).status == "ERROR"
    assert pair.run(pair.entry(keys=["nk"])).ok
    assert pair.run(pair.entry(mode="multiset")).ok


def test_timestamptz_period_uses_configured_calendar(pair):
    pair.both("CREATE TABLE {schema}.t (nk text PRIMARY KEY, d timestamptz, v integer)")
    pair.both("INSERT INTO {schema}.t VALUES ('prev','2026-10-24 20:59:59+00',1), "
              "('start','2026-10-24 21:00:00+00',2), ('end','2026-10-25 21:00:00+00',3)")
    pair.execute(1, "UPDATE {schema}.t SET v=100 WHERE nk <> 'start'")
    r = pair.run(pair.entry(date_column="d"), period=Period(start=date(2026,10,25),end=date(2026,10,25)),
                 period_timezone="Europe/Moscow").results[0]
    assert r.status == "ok" and r.matched == 1
