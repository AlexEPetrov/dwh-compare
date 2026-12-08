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

Use **only disposable databases**. The original two-database fixture rejects the same
source and target database by attempting to create an identical randomly named schema on
both endpoints. The dedicated single-database fixture is described below. The harness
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

## Browse actual inputs and outputs

GitHub Actions captures every selected E2E scenario, including rejected configurations,
`list-tables`, and each invocation of the reproducibility check. The `e2e-results`
artifact contains an `index.html`, a page per test, the materialized YAML, exact CLI
stdout/stderr, command, relevant environment substitutions (passwords redacted),
full/summary JSON where produced, pytest outcome and JUnit XML. Open the job summary
for a direct link to the run-specific ZIP, extract it, and open `index.html`.

For a **direct browser link without downloading**, enable the optional Pages deployment:

1. In GitHub **Settings → Pages → Build and deployment → Source**, choose **GitHub Actions**.
2. In **Settings → Secrets and variables → Actions → Variables**, add a repository variable
   `E2E_PAGES_ENABLED` with value `true`.
3. Push to `main` or manually run the Tests workflow on `main`. The `Publish browser report`
   job exposes the actual Pages URL in its environment and job summary.

Pages is public on a public repository. Only synthetic CI data is published, from main
pushes/manual runs; pull requests never deploy. This site is replaced on each deployment;
older runs retain their own downloadable artifacts for the repository's retention period.
Do not point the E2E fixtures at real DWH databases or publish locally captured evidence.
A successful pytest case can legitimately have a CLI result of FAIL/ERROR/INCOMPLETE.
Invalid configurations and `list-tables` correctly have no JSON comparison report.

Local capture (use a fresh directory per run):

```bash
export DWH_COMPARE_E2E_ARTIFACTS="$PWD/e2e-artifacts"
.venv/bin/python -m pytest -v -m e2e --junitxml=e2e-results.xml
cp e2e-results.xml "$DWH_COMPARE_E2E_ARTIFACTS/"
.venv/bin/python tests/e2e/evidence.py "$DWH_COMPARE_E2E_ARTIFACTS"
# Open e2e-artifacts/index.html in a browser.
```

Capture is opt-in locally; ordinary pytest runs do not write the publication directory.

### Input datasets and expected results in the browser

With `DWH_COMPARE_E2E_ARTIFACTS` set, each database-backed CLI invocation
captures live SOURCE and TARGET fixture objects before the CLI starts. The HTML
scenario page shows full fixture rows (including duplicates, NULL, original numeric
scale, technical/ignored fields), row counts, PostgreSQL types, constraints and a
CREATE TABLE skeleton or VIEW definition derived from catalog metadata. The raw snapshot is available
as `fixture-data.json`. For clarity, these are **unfiltered inputs**: the CLI's
period, WHERE, table selection and ignore rules are not reapplied to the snapshot.
Disabled or missing tables are identified explicitly. Each side is limited to 200
rows per table, with the full count and truncation indicator; all current fixtures
fit. The capture only reads schemas owned by the disposable test harness,
using its existing connections (including the shared-server test's actual target).
Do not use this capture for production data.

The Expected vs Actual panel uses the scenario's real assertions and CLI output,
including column selection, row counts, statuses, schema differences, diagnostic
values and validation errors. It is a readable view of declarative expectations,
not a replacement for pytest's full assertions. Negative configuration and
list-tables scenarios do not read database fixtures. The checked-in synthetic SQL
files are also published under `fixtures/` for reproduction. The existing Actions
artifact and GitHub Pages deployment automatically include the new files.

## Single-database regression cases

`same_database.sql`, `same_database_cases.yaml` and `test_same_database.py` exercise
actual CLI comparisons with `target_schema` / `target_table` in one disposable
PostgreSQL database. The dedicated fixture needs only the SOURCE DSN and owns two
randomly named schemas; it does not connect to the configured TARGET DSN. Both
explicit endpoints and shared-server configuration are tested.

The cases cover equivalent and changed views, quoted identifiers, different schemas,
one source with multiple targets, label selection, missing target, schema mismatch,
period/WHERE, SQL-error recovery and a registry without target overrides. A dedicated
canary uses `pg_backend_pid()` and `transaction_timestamp()` in both views to verify
that the CLI actually reuses the backend/transaction, not just a reported flag.
Every case checks exit code, JSON/summary parity, physical object names, shared
snapshot and HTML. One case also compares the direct HTML export with offline JSON
conversion. In the evidence browser, SOURCE/TARGET data and live VIEW definitions
are captured separately; the original CLI HTML report is linked when it does not
require credential redaction (otherwise the report is withheld rather than altering
its CSP-protected content).

```bash
# Use a disposable PostgreSQL database; no second service is necessary for these cases.
export DWH_COMPARE_TEST_SOURCE_DSN='host=127.0.0.1 port=55432 dbname=dwh_source user=compare password=compare_test'
DWH_COMPARE_REQUIRE_E2E=1 .venv/bin/python -m pytest -v tests/e2e/test_same_database.py
```

The existing two-database fixture continues to reject aliased endpoints; the
single-database tests use their own fixture and run automatically in `-m e2e`.

## Materialized views

Both matrices also cover MATERIALIZED VIEW. The same-database cases compare
materialized views to each other and to regular views, including typmod, explicit
collation, ENUM, nested DOMAIN and arrays, filters, duplicates, empty populated
views, and an unpopulated `WITH NO DATA` target followed by a successful comparison.
One case changes the base table after materialization to ensure the CLI compares
stored rows without refreshing them. A unique index alone must not be inferred as
a primary key. The two-database cases exercise equivalent and changed data with
user-defined types. Evidence includes live materialized view definitions and the
`populated` flag, not a fabricated zero row count for an unreadable view.

```bash
.venv/bin/python -m pytest -v -m e2e -k matview
```
