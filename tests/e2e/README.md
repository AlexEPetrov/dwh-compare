# DWH Compare CLI E2E

These tests are independent of the comparison implementation: the test harness never
imports `dwh_compare`. Every scenario executes `python -m dwh_compare` in a subprocess,
using the actual configuration loader, PostgreSQL connections, comparison, console,
JSON report, JSON summary and process exit code.

## Files

- `config.yaml`: actual connection and runtime settings, with environment placeholders.
- `config.shared.yaml`: alternative one-server/two-database configuration.
- `registry.yaml`: actual multi-table registry including a disabled table.
- `common.sql`, `source.sql`, `target.sql`: deterministic synthetic datasets.
- `cases.yaml`: case ID, configuration overrides, registry entries, CLI options,
  expected exit code, expected status and assertions against public JSON fields.
- `test_cli.py`: materializes the two real YAML files for every case, runs the CLI,
  and compares the result to the expected contract. Each case has its own pytest
  temporary directory containing `config.yaml`, `registry.yaml`, `report.json`, and
  `summary.json` (except rejected configurations, which must not create reports).

## Coverage

| Area | Cases |
|---|---|
| Field selection | Default/global replacement/local additive ignore, case-insensitive exclusions, include override, unknown include, included/ignored keys, key-only payload, all columns excluded |
| Keys / grain | Auto, unique, grouped, multiset; explicit and inferred PK; composite, fully/partially ignored PK, no PK, duplicates, nullable keys, quoted identifiers |
| Schema | Missing column, numeric precision/scale, PK change, ignored schema difference, unsupported type with/without explicit ignore |
| Data | Numeric scale versus magnitude, float precision, NULL versus empty text, JSONB, array, bytea, timestamps, multiplicity, empty table |
| Period and filter | Explicit date, auto opt-in, missing/ambiguous/invalid date, date range, UTC/Moscow boundary, relative dates, `where` plus period and `all` |
| Runtime | Default and explicit endpoint configurations, shared server with two databases, environment expansion and fallback, batch size, sample limit 0/1/null, deterministic samples |
| Reports | All four statuses and exit codes, full/summary parity, exact counts and field diagnostics, disabled tables, selection, label, list-form registry, SQL error isolation |
| Rejection | Invalid YAML/root, extra fields, invalid keys/modes, duplicates, include conflicts, invalid options/timezone/period/endpoint configuration, invalid selection |

The matrix is a representative covering set for the supported configuration fields and
interactions; it is not the Cartesian product of arbitrary SQL, types and input values.
Unknown `ignore_columns` names are currently allowed by the product (global lists often
include columns not present in a given table). Unknown `include_columns` are errors.

## Run

Use **only disposable databases**. The same source and target database is rejected by
attempting to create an identical randomly named schema on both endpoints. The harness
removes only schemas it successfully created. The shared-server case additionally creates
and drops one randomly named database on the source server; the test role needs CREATEDB.
The provided Docker/GitHub PostgreSQL services satisfy these requirements.

```bash
docker compose -f compose.test.yaml up -d --wait
export DWH_COMPARE_TEST_SOURCE_DSN='host=127.0.0.1 port=55432 dbname=dwh_source user=compare password=compare_test'
export DWH_COMPARE_TEST_TARGET_DSN='host=127.0.0.1 port=55433 dbname=dwh_target user=compare password=compare_test'
export DWH_COMPARE_REQUIRE_E2E=1
.venv/bin/python -m pytest -v -m e2e --junitxml=e2e-results.xml
# Single scenario
.venv/bin/python -m pytest -v tests/e2e -k include-restores
# Clean disposable services
docker compose -f compose.test.yaml down -v
```

Without DSNs the database cases skip locally, but the configuration rejection and
list-tables CLI tests still run. CI sets `DWH_COMPARE_REQUIRE_E2E=1` to fail rather than
silently skip the database cases. The workflow uploads the E2E JUnit report.
