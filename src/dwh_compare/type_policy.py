"""Type metadata and comparison policy, independent of database OIDs."""
from __future__ import annotations

from typing import Any


_SUPPORTED = frozenset({
    "bool", "int2", "int4", "int8", "numeric", "float4", "float8", "text", "varchar", "bpchar",
    "date", "timestamp", "timestamptz", "time", "timetz", "interval", "uuid", "bytea",
    "json", "jsonb", "inet", "cidr", "macaddr", "macaddr8", "bit", "varbit", "oid", "name",
})


def describe_types(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Resolve dependencies without putting database-local OIDs in schema equality."""
    by_oid = {row["oid"]: row for row in rows}
    descriptions: dict[int, dict[str, Any]] = {}

    def describe(oid: int) -> dict[str, Any]:
        if oid in descriptions:
            return descriptions[oid]
        row = by_oid[oid]
        kind = row["kind"]
        result = {"schema": row["schema"], "name": row["name"], "kind": kind}
        if kind == "e":
            result["labels"] = row["labels"]
        elif kind == "d":
            result.update(base=describe(row["child_oid"]), typmod=row["typmod"],
                          not_null=row["not_null"], constraints=row["constraints"],
                          collation=row["collation"])
        elif kind == "a":
            result["element"] = describe(row["child_oid"])
        descriptions[oid] = result
        return result

    for oid in by_oid:
        describe(oid)
    return descriptions


def supported_type(definition: dict[str, Any]) -> bool:
    kind = definition["kind"]
    if kind == "e":
        return True
    if kind == "d":
        return supported_type(definition["base"])
    if kind == "a":
        return supported_type(definition["element"])
    return (kind == "b" and definition["schema"] == "pg_catalog"
            and definition["name"] in _SUPPORTED)


def scalar_base(definition: dict[str, Any]) -> dict[str, Any]:
    """Unwrap domains, but never unwrap arrays into scalar elements."""
    while definition["kind"] == "d":
        definition = definition["base"]
    return definition
