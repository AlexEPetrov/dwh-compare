"""PostgreSQL read-only snapshots and canonical key/payload fingerprints."""
from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from typing import Any, Iterator, Sequence
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
import psycopg2.sql as sql
from psycopg2.extensions import connection as PgConnection

from dwh_compare.diff import ColumnSpec, Pair, Index, build_index
from dwh_compare.models import AppConfig, DatabaseConfig, Period, TableEntry
from dwh_compare.type_policy import describe_types, scalar_base


@contextmanager
def connect(cfg: DatabaseConfig, statement_timeout_ms: int = 300_000) -> Iterator[PgConnection]:
    conn = psycopg2.connect(**cfg.connection_kwargs())
    try:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True, autocommit=False)
        with conn.cursor() as cur:
            # Canonical output must not depend on the server/session defaults.
            for setting, value in (
                ("TimeZone", "UTC"), ("DateStyle", "ISO, YMD"),
                ("IntervalStyle", "postgres"), ("extra_float_digits", "3"),
                ("bytea_output", "hex"), ("standard_conforming_strings", "on"),
                ("statement_timeout", str(statement_timeout_ms)),
                ("row_security", "off"),
            ):
                cur.execute("SELECT pg_catalog.set_config(%s, %s, true)", (setting, value))
        yield conn
    finally:
        conn.close()


@contextmanager
def connect_pair(config: AppConfig) -> Iterator[tuple[PgConnection, PgConnection]]:
    """Reuse one read-only transaction only for identical connection settings.

    Different roles or endpoints must not silently share a session.
    """
    with ExitStack() as stack:
        source = stack.enter_context(connect(config.source_db, config.statement_timeout_ms))
        target = source if config.source_db == config.target_db else stack.enter_context(
            connect(config.target_db, config.statement_timeout_ms))
        yield source, target


def snapshot_info(conn: PgConnection) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_catalog.txid_current_snapshot()::text, "
                    "pg_catalog.transaction_timestamp()::text, pg_catalog.current_database(), "
                    "pg_catalog.current_setting('server_version')")
        snapshot, timestamp, database, version = cur.fetchone()
        return {"snapshot": snapshot, "transaction_time": timestamp, "database": database,
                "server_version": version}


@contextmanager
def table_savepoint(conn: PgConnection) -> Iterator[None]:
    """A failed statement must not poison the transaction/snapshot for later tables."""
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT dwh_compare_table")
    try:
        yield
    except BaseException:
        with conn.cursor() as cur:
            cur.execute("ROLLBACK TO SAVEPOINT dwh_compare_table")
            cur.execute("RELEASE SAVEPOINT dwh_compare_table")
        raise
    else:
        with conn.cursor() as cur:
            cur.execute("RELEASE SAVEPOINT dwh_compare_table")


def table_ident(entry: TableEntry) -> sql.Composed:
    return sql.SQL("{}.{}").format(sql.Identifier(entry.schema_name), sql.Identifier(entry.table))


def list_column_specs(conn: PgConnection, entry: TableEntry) -> dict[str, ColumnSpec]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("""
            SELECT i.column_name, a.atttypid AS type_oid, i.data_type, i.udt_schema, i.udt_name,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
                   (i.is_nullable = 'YES') AS nullable,
                   i.domain_schema, i.domain_name, i.collation_schema, i.collation_name
            FROM information_schema.columns i
            JOIN pg_catalog.pg_namespace n ON n.nspname = i.table_schema
            JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = i.table_name
            JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = i.column_name
            WHERE i.table_schema = %s AND i.table_name = %s
              AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY i.ordinal_position
            """, (entry.schema_name, entry.table))
        rows = cur.fetchall()
        if not rows:
            # information_schema.columns excludes materialized views. Preserve the
            # existing metadata path for other relations, including its ACL rules.
            rows = _materialized_column_rows(cur, entry)
        definitions = _type_definitions(cur, sorted({r["type_oid"] for r in rows}))
        result = {
            r["column_name"]: ColumnSpec(
                **{k: v for k, v in r.items() if k not in {"column_name", "type_oid"}},
                type_definition=definitions[r["type_oid"]],
            ) for r in rows
        }
        # Metadata queries can hide individual columns if the account lacks privileges.
        cur.execute("""
            SELECT a.attname FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
            """, (entry.schema_name, entry.table))
        physical = {r["attname"] for r in cur.fetchall()}
        if physical != set(result):
            raise ValueError(f"Insufficient column visibility for {entry.full_name}: "
                             f"{sorted(physical - set(result))}")
        return result


def _materialized_column_rows(cur, entry: TableEntry) -> list[dict[str, Any]]:
    """Return the same ColumnSpec inputs for relkind=m as for a regular view.

    Keep the declared type OID for recursive domain/enum/array resolution, and
    use its immediate base type for the information-schema-style UDT fields.
    Only SELECT-visible columns qualify; the caller checks complete visibility.
    """
    cur.execute("""
        SELECT a.attname::text AS column_name, a.atttypid AS type_oid,
               CASE WHEN b.typelem <> 0 AND b.typlen = -1 THEN 'ARRAY'
                    WHEN bn.nspname = 'pg_catalog' THEN pg_catalog.format_type(b.oid, NULL)
                    ELSE 'USER-DEFINED' END AS data_type,
               bn.nspname::text AS udt_schema, b.typname::text AS udt_name,
               pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
               NOT (a.attnotnull OR (t.typtype = 'd' AND t.typnotnull)) AS nullable,
               CASE WHEN t.typtype = 'd' THEN tn.nspname::text END AS domain_schema,
               CASE WHEN t.typtype = 'd' THEN t.typname::text END AS domain_name,
               CASE WHEN (cn.nspname, co.collname) <> ('pg_catalog', 'default')
                    THEN cn.nspname::text END AS collation_schema,
               CASE WHEN (cn.nspname, co.collname) <> ('pg_catalog', 'default')
                    THEN co.collname::text END AS collation_name
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
        JOIN pg_catalog.pg_namespace tn ON tn.oid = t.typnamespace
        JOIN pg_catalog.pg_type b ON b.oid = CASE WHEN t.typtype = 'd' THEN t.typbasetype ELSE t.oid END
        JOIN pg_catalog.pg_namespace bn ON bn.oid = b.typnamespace
        LEFT JOIN pg_catalog.pg_collation co ON co.oid = a.attcollation
        LEFT JOIN pg_catalog.pg_namespace cn ON cn.oid = co.collnamespace
        WHERE n.nspname = %s AND c.relname = %s AND c.relkind = 'm'
          AND a.attnum > 0 AND NOT a.attisdropped
          AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
          AND pg_catalog.has_column_privilege(c.oid, a.attnum, 'SELECT')
        ORDER BY a.attnum
        """, (entry.schema_name, entry.table))
    return cur.fetchall()


def _type_definitions(cur, oids: list[int]) -> dict[int, dict[str, Any]]:
    if not oids:
        return {}
    # Walk only true arrays (not arbitrary types with typelem) and domain bases.
    # Catalog metadata is fetched once per table, not once per column or row.
    cur.execute("""
        WITH RECURSIVE reachable(oid) AS (
            SELECT unnest(%s::oid[])
            UNION
            SELECT CASE WHEN t.typtype = 'd' THEN t.typbasetype ELSE t.typelem END
            FROM reachable r
            JOIN pg_catalog.pg_type t ON t.oid = r.oid
            LEFT JOIN pg_catalog.pg_type el ON el.oid = t.typelem
            WHERE t.typtype = 'd' OR (t.typtype = 'b' AND el.typarray = t.oid)
        )
        SELECT t.oid, n.nspname::text AS schema, t.typname::text AS name,
               CASE WHEN t.typtype = 'b' AND el.typarray = t.oid
                    THEN 'a' ELSE t.typtype::text END AS kind,
               CASE WHEN t.typtype = 'd' THEN t.typbasetype ELSE t.typelem END AS child_oid,
               t.typtypmod AS typmod, t.typnotnull AS not_null,
               ARRAY(SELECT e.enumlabel::text FROM pg_catalog.pg_enum e
                     WHERE e.enumtypid = t.oid ORDER BY e.enumsortorder) AS labels,
               COALESCE((SELECT jsonb_agg(jsonb_build_object(
                           'name', c.conname::text,
                           'definition', pg_catalog.pg_get_constraintdef(c.oid, false),
                           'validated', c.convalidated) ORDER BY c.conname::text COLLATE "C")
                         FROM pg_catalog.pg_constraint c WHERE c.contypid = t.oid),
                        '[]'::jsonb) AS constraints,
               CASE WHEN co.oid IS NOT NULL THEN jsonb_build_array(cn.nspname::text, co.collname::text)
                    ELSE NULL END AS collation
        FROM reachable r
        JOIN pg_catalog.pg_type t ON t.oid = r.oid
        JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
        LEFT JOIN pg_catalog.pg_type el ON el.oid = t.typelem
        LEFT JOIN pg_catalog.pg_collation co ON co.oid = t.typcollation
        LEFT JOIN pg_catalog.pg_namespace cn ON cn.oid = co.collnamespace
        """, (oids,))
    return describe_types(cur.fetchall())


def list_primary_key(conn: PgConnection, entry: TableEntry) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT a.attname
            FROM pg_catalog.pg_index i
            JOIN pg_catalog.pg_class c ON c.oid = i.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
            WHERE i.indisprimary AND n.nspname = %s AND c.relname = %s
              AND k.ord <= i.indnkeyatts
            ORDER BY k.ord
            """, (entry.schema_name, entry.table))
        return [r[0] for r in cur.fetchall()]


def build_where(entry: TableEntry, period: Period | None, date_column: str | None,
                specs: dict[str, ColumnSpec], period_timezone: str) -> tuple[sql.Composable, list[Any]]:
    parts: list[sql.Composable] = []
    params: list[Any] = []
    if entry.where:
        # This is trusted, developer-authored SQL, not a user-supplied value.
        parts.append(sql.SQL("({})").format(sql.SQL(entry.where.replace("%", "%%"))))
    if period is not None:
        if not date_column:
            raise ValueError("Period filter requires date_column")
        data_type = specs[date_column].data_type
        if data_type not in {"date", "timestamp without time zone", "timestamp with time zone"}:
            raise ValueError(f"Invalid period column {date_column}: {data_type}")
        start, end = period.as_datetimes(ZoneInfo(period_timezone) if data_type == "timestamp with time zone" else None)
        if data_type == "date":
            start, end = start.date(), end.date()
        ident = sql.Identifier(date_column)
        parts.append(sql.SQL("{} >= %s AND {} < %s").format(ident, ident))
        params.extend([start, end])
    if not parts:
        return sql.SQL(""), []
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(parts), params


def _col_text_expr(col: str, spec: ColumnSpec) -> sql.Composable:
    ident = sql.Identifier(col)
    # information_schema exposes a domain's base type, but nested domain
    # chains are resolved explicitly from pg_type. Arrays retain exact text.
    base = scalar_base(spec.type_definition) if spec.type_definition else None
    scalar = base["name"] if base and base["kind"] == "b" and base["schema"] == "pg_catalog" else None
    if scalar == "numeric" or (base is None and spec.data_type == "numeric"):
        # Strip zeros ONLY from a fractional part. NULL remains a real SQL NULL.
        return sql.SQL("CASE WHEN strpos({c}::text, '.') > 0 THEN "
                       "rtrim(rtrim({c}::text, '0'), '.') ELSE {c}::text END").format(c=ident)
    if scalar in {"float4", "float8"} or (base is None and spec.data_type in {"real", "double precision"}):
        return sql.SQL("CASE WHEN {c} = 0 THEN '0' ELSE {c}::text END").format(c=ident)
    return sql.SQL("{}::text").format(ident)


def _canonical_array(columns: Sequence[str], specs: dict[str, ColumnSpec]) -> sql.Composable:
    # JSON array of text or true null; no separator/sentinel ambiguity, no argument-count limit.
    expressions = sql.SQL(", ").join(_col_text_expr(c, specs[c]) for c in columns)
    return sql.SQL("pg_catalog.to_json(ARRAY[{}]::text[])::text").format(expressions)


def _fingerprint_query(entry: TableEntry, keys: Sequence[str], payload: Sequence[str],
                       specs: dict[str, ColumnSpec], period: Period | None, date_column: str | None,
                       period_timezone: str) -> tuple[sql.Composable, list[Any]]:
    where, params = build_where(entry, period, date_column, specs, period_timezone)
    inner = sql.SQL("SELECT {} AS key_text, {} AS payload_text FROM {}{}").format(
        _canonical_array(keys, specs), _canonical_array(payload, specs), table_ident(entry), where)
    # Hash UTF-8 bytes explicitly, independently of database encoding.
    query = sql.SQL("SELECT key_text, pg_catalog.md5(pg_catalog.convert_to(payload_text, 'UTF8')) "
                    "AS row_md5, payload_text FROM ({}) AS canonical").format(inner)
    return query, params


def _stream(conn: PgConnection, query: sql.Composable, params: Sequence[Any],
            fetch_size: int) -> Iterator[tuple]:
    with conn.cursor(name=f"cmp_{uuid4().hex}") as cur:
        cur.itersize = fetch_size
        cur.execute(query, params)
        while batch := cur.fetchmany(fetch_size):
            yield from batch


def load_index(conn: PgConnection, entry: TableEntry, keys: Sequence[str], payload: Sequence[str],
               specs: dict[str, ColumnSpec], period: Period | None, date_column: str | None,
               period_timezone: str, fetch_size: int) -> Index:
    query, params = _fingerprint_query(entry, keys, payload, specs, period, date_column, period_timezone)
    # Only key and digest leave the database on the initial scan.
    query = sql.SQL("SELECT key_text, row_md5 FROM ({}) AS fingerprints").format(query)
    return build_index(_stream(conn, query, params, fetch_size))


def fetch_payloads(conn: PgConnection, entry: TableEntry, keys: Sequence[str], payload: Sequence[str],
                   specs: dict[str, ColumnSpec], period: Period | None, date_column: str | None,
                   period_timezone: str, fetch_size: int,
                   pairs: set[Pair]) -> dict[Pair, list[str | None]]:
    if not pairs:
        return {}
    query, params = _fingerprint_query(entry, keys, payload, specs, period, date_column, period_timezone)
    ordered = sorted(pairs)
    # A single diagnostic scan per side, not one full scan per difference/hash.
    # C collation enforces byte equality even with nondeterministic database collations.
    query = sql.SQL("""
        SELECT DISTINCT a.key_text COLLATE "C", a.row_md5 COLLATE "C", a.payload_text COLLATE "C"
        FROM ({}) AS a
        JOIN unnest(%s::text[], %s::text[]) AS w(key_text, row_md5)
          ON a.key_text COLLATE "C" = w.key_text COLLATE "C"
         AND a.row_md5 COLLATE "C" = w.row_md5 COLLATE "C"
        """).format(query)
    params.extend([[k for k, _ in ordered], [h for _, h in ordered]])
    result: dict[Pair, list[str | None]] = {}
    for key, digest, raw in _stream(conn, query, params, fetch_size):
        pair = (key, digest)
        values = json.loads(raw)
        if pair in result and result[pair] != values:
            raise RuntimeError("Fingerprint collision detected while fetching diagnostic rows")
        result[pair] = values
    if result.keys() != pairs:
        raise RuntimeError(f"Diagnostic rows no longer match the comparison scope: {len(pairs - result.keys())} missing")
    return result
