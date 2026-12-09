"""Configuration and registry models."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator


DEFAULT_IGNORE_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "rid",
        "created_at",
        "modified_at",
        "updated_at",
        "created_by",
        "modified_by",
        "updated_by",
        "row_hash",
        "etl_batch_id",
        "load_id",
        "_loaded_at",
        "_updated_at",
    }
)

DEFAULT_DATE_CANDIDATES: tuple[str, ...] = (
    "created_at",
    "modified_at",
    "updated_at",
    "load_dt",
    "loaded_at",
    "_loaded_at",
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ServerConfig(StrictModel):
    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    user: str
    password: str = Field(default="", repr=False)
    sslmode: str | None = None
    connect_timeout: int = Field(default=30, gt=0)


class DatabaseConfig(StrictModel):
    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    database: str
    user: str
    password: str = Field(default="", repr=False)
    sslmode: str | None = None
    connect_timeout: int = Field(default=30, gt=0)

    @classmethod
    def from_server(cls, server: ServerConfig, database: str) -> DatabaseConfig:
        return cls(database=database, **server.model_dump())

    def connection_kwargs(self) -> dict[str, Any]:
        values = self.model_dump(exclude_none=True)
        values["dbname"] = values.pop("database")
        return values


class AppConfig(StrictModel):
    server: ServerConfig | None = None
    source_database: str | None = None
    target_database: str | None = None
    source: DatabaseConfig | None = None
    target: DatabaseConfig | None = None

    ignore_columns: list[str] = Field(
        default_factory=lambda: sorted(DEFAULT_IGNORE_COLUMNS),
        description="Technical columns excluded from MD5",
    )
    sample_limit: int | None = Field(default=20, ge=0)
    fetch_size: int = Field(default=10_000, gt=0)
    statement_timeout_ms: int = Field(default=300_000, ge=0)
    period_timezone: str = "UTC"

    @field_validator("period_timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("period_timezone must be an IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def resolve_endpoints(self) -> AppConfig:
        explicit = self.source is not None or self.target is not None
        shared = any(v is not None for v in (self.server, self.source_database, self.target_database))
        if explicit and shared:
            raise ValueError("Use either source/target or server/database blocks, not both")
        if self.source is not None and self.target is not None:
            return self
        if not explicit and self.server and self.source_database and self.target_database:
            object.__setattr__(
                self, "source", DatabaseConfig.from_server(self.server, self.source_database)
            )
            object.__setattr__(
                self, "target", DatabaseConfig.from_server(self.server, self.target_database)
            )
            return self
        raise ValueError(
            "Config needs server + source_database + target_database, "
            "or full source + target blocks"
        )

    @property
    def source_db(self) -> DatabaseConfig:
        assert self.source is not None
        return self.source

    @property
    def target_db(self) -> DatabaseConfig:
        assert self.target is not None
        return self.target


class TableEntry(StrictModel):
    """Table from registry. Fields to compare are NOT listed — all except ignore."""

    schema_name: str = Field(alias="schema")
    table: str
    target_schema: str | None = None
    target_table: str | None = None
    enabled: bool = True
    # Optional override; by default PK is taken from Postgres
    keys: list[str] | None = None
    ignore_columns: list[str] = Field(default_factory=list)
    include_columns: list[str] = Field(default_factory=list)
    mode: Literal["auto", "unique_key", "grouped_key", "multiset"] = "auto"
    auto_date_column: bool = False
    date_column: str | None = None
    where: str | None = None
    label: str | None = None

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="after")
    def validate_entry(self) -> TableEntry:
        if not self.schema_name.strip() or not self.table.strip():
            raise ValueError("schema and table must not be empty")
        for name in ("target_schema", "target_table"):
            value = getattr(self, name)
            if value is not None and not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.date_column is not None and not self.date_column.strip():
            raise ValueError("date_column must not be empty")
        if self.where is not None and not self.where.strip():
            raise ValueError("where must not be empty")
        for name in ("keys", "ignore_columns", "include_columns"):
            values = getattr(self, name) or []
            if any(not v.strip() for v in values) or len(values) != len(set(values)):
                raise ValueError(f"{name} contains empty or duplicate names")
        if self.keys == []:
            raise ValueError("Use mode: multiset instead of an empty keys list")
        if self.mode == "multiset" and self.keys is not None:
            raise ValueError("multiset mode cannot specify keys")
        if self.mode == "grouped_key" and self.keys is None:
            raise ValueError("grouped_key requires explicit keys")
        if {c.lower() for c in self.ignore_columns} & {c.lower() for c in self.include_columns}:
            raise ValueError("include_columns conflicts with table ignore_columns")
        return self

    @property
    def full_name(self) -> str:
        return f"{self.schema_name}.{self.table}"

    @property
    def target_full_name(self) -> str:
        return f"{self.target_schema or self.schema_name}.{self.target_table or self.table}"

    def for_target(self) -> TableEntry:
        """Resolve the physical target; comparison policy stays identical."""
        return self.model_copy(update={
            "schema_name": self.target_schema or self.schema_name,
            "table": self.target_table or self.table,
            "target_schema": None, "target_table": None,
        })

    @property
    def display_name(self) -> str:
        if self.label:
            return self.label
        if self.full_name != self.target_full_name:
            return f"{self.full_name} → {self.target_full_name}"
        return self.full_name

    @property
    def selection_names(self) -> set[str]:
        # Preserve source-name selection; allow exact pair label for multiple targets.
        return {name.lower() for name in (self.full_name, self.table, self.display_name)}

    def effective_ignore(self, global_ignore: list[str]) -> set[str]:
        return (
            {c.lower() for c in global_ignore} | {c.lower() for c in self.ignore_columns}
        ) - {c.lower() for c in self.include_columns}


class Registry(StrictModel):
    tables: list[TableEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_tables(self) -> Registry:
        names = [(t.schema_name, t.table, t.target_schema or t.schema_name,
                  t.target_table or t.table) for t in self.tables]
        labels = [t.display_name for t in self.tables]
        if len(names) != len(set(names)) or len(labels) != len(set(labels)):
            raise ValueError("Duplicate table or report label in registry")
        return self

    def enabled_tables(
        self,
        only: list[str] | None = None,
        schemas: list[str] | None = None,
    ) -> list[TableEntry]:
        result = [t for t in self.tables if t.enabled]
        if schemas:
            schema_set = {s.lower() for s in schemas}
            unknown = schema_set - {t.schema_name.lower() for t in result}
            if unknown:
                raise ValueError(f"Unknown or disabled selected schemas: {', '.join(sorted(unknown))}")
            result = [t for t in result if t.schema_name.lower() in schema_set]
        if only:
            names = {n.lower() for n in only}
            unknown = names - {name for t in result for name in t.selection_names}
            if unknown:
                raise ValueError(f"Unknown or disabled selected tables: {', '.join(sorted(unknown))}")
            result = [
                t
                for t in result
                if t.selection_names & names
            ]
        return result


class Period(BaseModel):
    start: date
    end: date

    @model_validator(mode="after")
    def check_order(self) -> Period:
        if self.end < self.start:
            raise ValueError("period end must be >= start")
        return self

    @classmethod
    def yesterday(cls, today: date | None = None) -> Period:
        d = (today or date.today()) - timedelta(days=1)
        return cls(start=d, end=d)

    @classmethod
    def today(cls, today: date | None = None) -> Period:
        d = today or date.today()
        return cls(start=d, end=d)

    @classmethod
    def parse(cls, value: str, today: date | None = None) -> Period:
        today = today or date.today()
        value = value.strip().lower()
        if value == "yesterday":
            return cls.yesterday(today)
        if value == "today":
            return cls.today(today)
        if ":" in value:
            a, b = value.split(":", 1)
            return cls(start=date.fromisoformat(a.strip()), end=date.fromisoformat(b.strip()))
        d = date.fromisoformat(value)
        return cls(start=d, end=d)

    def as_datetimes(self, tz: ZoneInfo | None = None) -> tuple[datetime, datetime]:
        start_dt = datetime.combine(self.start, datetime.min.time(), tzinfo=tz)
        end_dt = datetime.combine(self.end + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        return start_dt, end_dt


class ColumnDiff(BaseModel):
    column: str
    source: Any = None
    target: Any = None


class RowDiff(BaseModel):
    status: Literal["missing_in_target", "missing_in_source", "values_differ"]
    key: dict[str, Any] = Field(default_factory=dict)
    count: int = 1
    source_hash: str | None = None
    target_hash: str | None = None
    columns: list[ColumnDiff] = Field(default_factory=list)
    # Total occurrences of this exact (key, payload fingerprint) before cancellation.
    # Unknown in legacy reports and not applicable to values_differ pairs.
    source_occurrences: int | None = Field(default=None, ge=0)
    target_occurrences: int | None = Field(default=None, ge=0)


class SchemaDiff(BaseModel):
    kind: str
    column: str | None = None
    source: Any = None
    target: Any = None


class DuplicateKey(BaseModel):
    key: dict[str, Any]
    source_count: int
    target_count: int


class TableResult(BaseModel):
    table: str
    # Optional for reports saved before target overrides were introduced.
    source_object: str | None = None
    target_object: str | None = None
    status: Literal["ok", "differ", "error", "skipped"]
    mode: str | None = None
    schema_status: Literal["pass", "fail", "not_checked"] = "not_checked"
    data_status: Literal["pass", "fail", "invalid_key", "not_checked"] = "not_checked"
    source_count: int | None = None
    target_count: int | None = None
    matched: int | None = None
    missing_in_target: int | None = None
    missing_in_source: int | None = None
    values_differ: int | None = None
    source_duplicate_keys: int = 0
    target_duplicate_keys: int = 0
    source_duplicate_rows: int = 0
    target_duplicate_rows: int = 0
    duplicate_samples: list[DuplicateKey] = Field(default_factory=list)
    schema_diffs: list[SchemaDiff] = Field(default_factory=list)
    samples: list[RowDiff] = Field(default_factory=list)
    column_diff_counts: dict[str, int] | None = None
    error: str | None = None
    compared_columns: list[str] = Field(default_factory=list)
    key_columns: list[str] = Field(default_factory=list)
    ignored_columns: list[str] = Field(default_factory=list)
    skipped_columns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    date_column: str | None = None
    where: str | None = None
    duration_seconds: float | None = None

    @property
    def has_diffs(self) -> bool:
        return self.status in {"differ", "error"}


class RunReport(BaseModel):
    started_at: datetime
    finished_at: datetime | None = None
    period: Period | None = None
    period_timezone: str = "UTC"
    source_snapshot: dict[str, str] | None = None
    target_snapshot: dict[str, str] | None = None
    shared_snapshot: bool | None = None
    results: list[TableResult] = Field(default_factory=list)

    @computed_field
    @property
    def status(self) -> Literal["PASS", "FAIL", "ERROR", "INCOMPLETE"]:
        if any(r.status == "error" for r in self.results):
            return "ERROR"
        if any(r.status == "skipped" for r in self.results) or not self.results:
            return "INCOMPLETE"
        if any(r.status == "differ" for r in self.results):
            return "FAIL"
        return "PASS"

    @computed_field
    @property
    def ok(self) -> bool:
        return self.status == "PASS"

    def exit_code(self, fail_on_diff: bool = True) -> int:
        return {"PASS": 0, "FAIL": 1 if fail_on_diff else 0,
                "ERROR": 2, "INCOMPLETE": 3}[self.status]

    @computed_field
    @property
    def summary(self) -> dict[str, int]:
        return {
            "tables": len(self.results),
            "data_checked": sum(r.data_status in {"pass", "fail"} for r in self.results),
            "ok": sum(1 for r in self.results if r.status == "ok"),
            "differ": sum(1 for r in self.results if r.status == "differ"),
            "error": sum(1 for r in self.results if r.status == "error"),
            "skipped": sum(1 for r in self.results if r.status == "skipped"),
        }
