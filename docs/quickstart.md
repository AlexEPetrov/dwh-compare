[← README](../README.md)

# Быстрый старт: smoke test

Минимальный smoke test: сравним пять заказов в двух БД на локальном PostgreSQL. Создадим одно изменение значения и по одной отсутствующей строке с каждой стороны. Нужны PostgreSQL 13+, `psql` и `createdb`. Все команды выполняются из корня проекта.

## 1. Подготовьте подключение и данные

```bash
./setup.sh
test -e .env || (umask 077; cp .env.example .env)
chmod 600 .env
```

Используйте значения из [`.env.example`](../.env.example) (см. [файл .env](configuration.md#файл-env)): `localhost:5432`, `postgres/postgres`, `dwh_prod` и `dwh_test`. Убедитесь, что `.env` и экспортированные переменные соответствуют этим настройкам. Только для изолированного тестового сервера. Создайте **новые пустые БД** (если они уже созданы и пусты, пропустите `createdb`); не выполняйте пример на рабочих данных.

Скопируйте весь следующий **Bash-блок** в терминал Linux (или сохраните его в `init_demo.sh` и выполните `bash init_demo.sh`).

```bash
(
set -e
export PGHOST=localhost PGPORT=5432 PGUSER=postgres PGPASSWORD=postgres
createdb dwh_prod
createdb dwh_test

# Одинаковая структура и данные в обеих БД (выполнить один раз).
for db in dwh_prod dwh_test; do
  psql -X -v ON_ERROR_STOP=1 -d "$db" <<'SQL'
CREATE SCHEMA IF NOT EXISTS mart;
CREATE TABLE IF NOT EXISTS mart.orders (
    id uuid PRIMARY KEY,
    created_at timestamptz,
    value numeric,
    order_nk integer
);
INSERT INTO mart.orders (id, created_at, order_nk, value)
SELECT gen_random_uuid(), now(), nk, value
FROM (VALUES (1, 100.00), (2, 200.50), (3, 300.00),
             (4, 400.00), (5, 500.00)) AS t(nk, value);
SQL
done

# Намеренные расхождения только в TARGET.
psql -X -v ON_ERROR_STOP=1 -d dwh_test <<'SQL'
UPDATE mart.orders SET value = 250 WHERE order_nk = 2;
DELETE FROM mart.orders WHERE order_nk = 4;
INSERT INTO mart.orders (id, created_at, order_nk, value)
VALUES (gen_random_uuid(), now(), 6, 600);
SQL
)
```

## 2. Конфигурация

На чистой установке `setup.sh` уже создаёт подходящие `config/config.yaml` и `config/registry.yaml` из шаблонов. Ничего редактировать не нужно: ниже при запуске используется `-t mart.orders`, поскольку в стандартном реестре включена и `mart.customers`, которой в этом примере нет.

Для проверки настроек ниже приведена минимальная эквивалентная конфигурация. Не перезаписывайте рабочие файлы.

`config/config.yaml`:

```yaml
server:
  host: ${DWH_HOST:-localhost}
  port: ${DWH_PORT:-5432}
  user: ${DWH_USER:-readonly}
  password: ${DWH_PASSWORD}
source_database: ${DWH_SOURCE_DB:-dwh_prod}
target_database: ${DWH_TARGET_DB:-dwh_test}
ignore_columns: [id, created_at]
```

`config/registry.yaml`:

```yaml
tables:
  - schema: mart
    table: orders
    keys: [order_nk]
    date_column: created_at
```

UUID и время создания генерируются независимо в каждой БД, но исключены из сравнения. `order_nk` — бизнес-ключ; `value` — сравниваемое поле.

## 3. Запуск и сохранение артефактов

```bash
mkdir -p artifacts
./dwh-compare.sh run -c config/config.yaml -r config/registry.yaml -t mart.orders -p all \
  --json-out artifacts/report.json --json-summary artifacts/summary.json \
  --html-out artifacts/report.html \
  2>artifacts/stderr.txt | tee artifacts/stdout.txt
rc=${PIPESTATUS[0]}
echo "Exit code: $rc"
```

Артефакты: `artifacts/stdout.txt` (консоль), `artifacts/stderr.txt` (логи), `artifacts/report.json` (полный отчёт с примерами расхождений), `artifacts/summary.json` (сводка). `artifacts/report.html` — [автономный HTML-отчёт](html-report.md) для браузера. Для данного теста ожидается exit code `1`; это обнаруженное различие, а не ошибка выполнения.

## 4. Ожидаемый консольный вывод

Сокращённый пример, без служебных строк snapshot:

```text
──────────────────────────── DWH Compare Report ────────────────────────────
Period: full table (UTC)
Data coverage: 1/1; ok=0 differ=1 error=0 skipped=0
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━━┳━━━━━┳━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━┓
┃ Table       ┃ Status ┃ Mode       ┃ Schema ┃ Data ┃ Src ┃ Tgt ┃ Match ┃ Only src ┃ Only tgt ┃ ≠ rows ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━━╇━━━━━╇━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━┩
│ mart.orders │ differ │ unique_key │ pass   │ fail │   5 │   5 │     3 │        1 │        1 │      1 │
└─────────────┴────────┴────────────┴────────┴──────┴─────┴─────┴───────┴──────────┴──────────┴────────┘
  Changed columns (all changed unique-key rows): [('value', 1)]
Diffs mart.orders:
  • values_differ ×1 order_nk='2'
      value: source='200.5' target='250'
  • missing_in_target ×1 order_nk='4'
      value: source='400' target=<absent row>
  • missing_in_source ×1 order_nk='6'
      value: source=<absent row> target='600'
RESULT: FAIL
JSON report: artifacts/report.json
JSON summary: artifacts/summary.json
```

Три заказа совпали, один изменился и по одному отсутствует на противоположной стороне. Фактические YAML, входные данные и вывод автоматизированных E2E-сценариев доступны в [интерактивном отчёте](https://alexepetrov.github.io/dwh-compare/index.html).

## 5. Откройте тот же результат в TUI

```bash
./dwh-compare.sh view artifacts/report.json
# Или новое интерактивное сравнение тех же таблиц:
./dwh-compare.sh tui -t mart.orders -p all
```

В режиме `view` не нужно подключаться к БД. Подробнее: [TUI](tui.md).
