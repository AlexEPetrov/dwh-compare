"""Pure comparison policy and multiset accounting, independent of PostgreSQL I/O."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from dwh_compare.type_policy import supported_type
from dwh_compare.models import (
    DEFAULT_DATE_CANDIDATES, DuplicateKey, RowDiff, SchemaDiff, TableEntry, TableResult,
)

# key is canonical JSON array of strings/NULL; digest is the payload fingerprint.
Pair = tuple[str, str]
Index = dict[str, Counter[str]]


@dataclass(frozen=True)
class ColumnSpec:
    data_type: str
    udt_schema: str
    udt_name: str
    formatted_type: str
    nullable: bool
    domain_schema: str | None = None
    domain_name: str | None = None
    collation_schema: str | None = None
    collation_name: str | None = None
    type_definition: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return vars(self).copy()


def unsupported_columns(source: dict[str, ColumnSpec], target: dict[str, ColumnSpec],
                        ignored: set[str], required: set[str]) -> dict[str, str]:
    """Skip an unsupported field on both sides, never by case-folding its identifier."""
    result = {}
    for col in sorted(source.keys() | target.keys()):
        if col.lower() in ignored and col not in required:
            continue
        bad = [f"{side}={spec.formatted_type}" for side, specs in
               (("source", source), ("target", target))
               if (spec := specs.get(col)) is not None and
               (spec.type_definition is None or not supported_type(spec.type_definition))]
        if bad:
            result[col] = f"Unsupported type for {col}: {', '.join(bad)}; column skipped"
    return result


def schema_diffs(source: dict[str, ColumnSpec], target: dict[str, ColumnSpec],
                 ignored: set[str], source_pk: Sequence[str], target_pk: Sequence[str],
                 required: Sequence[str] = ()) -> list[SchemaDiff]:
    """Postgres identifiers are exact; ignore list alone is case-insensitive."""
    required_set = set(required)
    src = {c for c in source if c.lower() not in ignored or c in required_set}
    tgt = {c for c in target if c.lower() not in ignored or c in required_set}
    result = [SchemaDiff(kind="missing_in_target", column=c, source=source[c].as_dict())
              for c in sorted(src - tgt)]
    result.extend(SchemaDiff(kind="missing_in_source", column=c, target=target[c].as_dict())
                  for c in sorted(tgt - src))
    for c in sorted(src & tgt):
        if source[c] != target[c]:
            result.append(SchemaDiff(kind="column_definition", column=c,
                                     source=source[c].as_dict(), target=target[c].as_dict()))
    if list(source_pk) != list(target_pk):
        result.append(SchemaDiff(kind="primary_key", source=list(source_pk), target=list(target_pk)))
    return result


def resolve_key_and_payload(all_columns: Sequence[str], entry: TableEntry,
                            global_ignore: list[str], key_columns: Sequence[str]) -> tuple[list[str], list[str]]:
    ignored = entry.effective_ignore(global_ignore)
    columns = set(all_columns)
    keys = list(key_columns)
    if any(k not in columns for k in keys):
        raise ValueError(f"Key columns not found in {entry.full_name}: {sorted(set(keys) - columns)}")
    if entry.mode == "multiset":
        keys = []
    elif keys:
        excluded = [k for k in keys if k.lower() in ignored]
        if excluded:
            if entry.keys is not None or entry.mode != "auto" or len(excluded) != len(keys):
                raise ValueError(f"Key intersects ignore: {excluded}; specify a complete business key, "
                                 "restore ignored columns, or explicitly choose multiset")
            # Only an entirely ignored automatic PK permits implicit multiset fallback.
            keys = []
    if entry.mode in {"unique_key", "grouped_key"} and not keys:
        raise ValueError(f"{entry.mode} requires a usable key")
    payload = sorted(c for c in all_columns if c.lower() not in ignored and c not in keys)
    if not payload and not keys:
        raise ValueError("No comparable columns remain after ignore")
    return keys, payload


def pick_date_column(entry: TableEntry, columns: Sequence[str]) -> str | None:
    if entry.date_column is not None:
        if entry.date_column not in columns:
            raise ValueError(f"Date column {entry.date_column!r} not found in {entry.full_name}")
        return entry.date_column
    if not entry.auto_date_column:
        return None
    candidates = [c for c in DEFAULT_DATE_CANDIDATES if c in columns]
    if len(candidates) > 1:
        raise ValueError(f"Ambiguous date column: {candidates}; specify date_column")
    return candidates[0] if candidates else None


def build_index(rows: Iterable[tuple[str, str]]) -> Index:
    index: Index = defaultdict(Counter)
    for key, digest in rows:
        index[key][digest] += 1
    return dict(index)


def key_dict(key: str, key_columns: Sequence[str]) -> dict[str, Any]:
    return dict(zip(key_columns, json.loads(key), strict=True))


@dataclass(frozen=True)
class SampleRequest:
    status: str
    key: str
    source_hash: str | None = None
    target_hash: str | None = None
    count: int = 1
    source_occurrences: int | None = None
    target_occurrences: int | None = None

    @property
    def source_pair(self) -> Pair | None:
        return (self.key, self.source_hash) if self.source_hash is not None else None

    @property
    def target_pair(self) -> Pair | None:
        return (self.key, self.target_hash) if self.target_hash is not None else None


@dataclass
class DiffPlan:
    samples: list[SampleRequest]
    changed: list[SampleRequest]


def compare_indexes(source: Index, target: Index, result: TableResult,
                    sample_limit: int | None) -> DiffPlan:
    """Exact multiplicity accounting; no arbitrary pairing inside repeated keys.

    unique_key: duplicate business keys invalidate matching. For grouped_key and
    multiset, unmatched occurrences stay on their respective sides.
    """
    result.source_count = sum(sum(c.values()) for c in source.values())
    result.target_count = sum(sum(c.values()) for c in target.values())
    limit = sample_limit
    all_keys = sorted(source.keys() | target.keys())
    if result.mode != "multiset":
        for k in all_keys:
            ns = sum(source.get(k, {}).values())
            nt = sum(target.get(k, {}).values())
            result.source_duplicate_keys += int(ns > 1)
            result.target_duplicate_keys += int(nt > 1)
            result.source_duplicate_rows += max(0, ns - 1)
            result.target_duplicate_rows += max(0, nt - 1)
            if (ns > 1 or nt > 1) and (limit is None or len(result.duplicate_samples) < limit):
                result.duplicate_samples.append(DuplicateKey(key=key_dict(k, result.key_columns),
                                                            source_count=ns, target_count=nt))
    if result.mode == "unique_key" and (result.source_duplicate_keys or result.target_duplicate_keys):
        result.status = "differ"
        result.data_status = "invalid_key"
        result.error = "Business key is not unique; choose the correct grain or grouped_key explicitly"
        return DiffPlan([], [])

    result.matched = result.missing_in_target = result.missing_in_source = result.values_differ = 0
    samples: list[SampleRequest] = []
    changed: list[SampleRequest] = []
    sample_counts: Counter[str] = Counter()

    def sample(item: SampleRequest) -> None:
        if limit is None or sample_counts[item.status] < limit:
            samples.append(item)
            sample_counts[item.status] += 1

    for key in all_keys:
        src = source.get(key, Counter())
        tgt = target.get(key, Counter())
        result.matched += sum((src & tgt).values())
        only_src, only_tgt = src - tgt, tgt - src
        if result.mode == "unique_key" and only_src and only_tgt:
            item = SampleRequest("values_differ", key, next(iter(only_src)), next(iter(only_tgt)))
            result.values_differ += 1
            changed.append(item)
            sample(item)
            continue
        for digest, count in sorted(only_src.items()):
            result.missing_in_target += count
            sample(SampleRequest("missing_in_target", key, source_hash=digest, count=count,
                                 source_occurrences=src[digest], target_occurrences=tgt[digest]))
        for digest, count in sorted(only_tgt.items()):
            result.missing_in_source += count
            sample(SampleRequest("missing_in_source", key, target_hash=digest, count=count,
                                 source_occurrences=src[digest], target_occurrences=tgt[digest]))

    if (result.source_count != result.matched + result.values_differ + result.missing_in_target or
            result.target_count != result.matched + result.values_differ + result.missing_in_source):
        raise RuntimeError("Row accounting invariant violated")
    different = bool(result.values_differ or result.missing_in_source or result.missing_in_target)
    result.status = "differ" if different else "ok"
    result.data_status = "fail" if different else "pass"
    return DiffPlan(samples, changed)


def row_diff(item: SampleRequest, key_columns: Sequence[str], columns: Sequence[str],
             source: dict[Pair, list[str | None]], target: dict[Pair, list[str | None]]) -> RowDiff:
    from dwh_compare.models import ColumnDiff
    src = source[item.source_pair] if item.source_pair is not None else None
    tgt = target[item.target_pair] if item.target_pair is not None else None
    if ((src is not None and len(src) != len(columns)) or
            (tgt is not None and len(tgt) != len(columns))):
        raise RuntimeError("Diagnostic payload width does not match comparison schema")
    differences = [ColumnDiff(column=c, source=src[i] if src is not None else None,
                              target=tgt[i] if tgt is not None else None)
                   for i, c in enumerate(columns)
                   if src is None or tgt is None or src[i] != tgt[i]]
    if src is not None and tgt is not None and not differences:
        raise RuntimeError("Different fingerprints returned identical canonical payloads")
    return RowDiff(status=item.status, key=key_dict(item.key, key_columns), count=item.count,
                   source_hash=item.source_hash, target_hash=item.target_hash, columns=differences,
                   source_occurrences=item.source_occurrences, target_occurrences=item.target_occurrences)
