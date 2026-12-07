# dwh-compare 0.2

Детерминированная проверка воспроизводимости DWH: сравнение содержимого двух PostgreSQL (prod ↔ test). Python 3.12, PostgreSQL 13+; интеграционный набор рассчитан на PostgreSQL 16.

## Установка и запуск

```bash
./setup.sh
# Для локального тестирования: создать .env, не перезаписывая существующий файл.
test -e .env || (umask 077; cp .env.example .env)
chmod 600 .env
./dwh-compare.sh run -c config/config.yaml -r config/registry.yaml -p all \
  --json-out report.json --json-summary summary.json
```

Настройки подключения задаются в [файле `.env`](#файл-env). Перед запуском создайте тестовые БД и таблицы из реестра или укажите уже существующие. `./setup.sh` создаёт конфигурации, но не создаёт БД.

Используйте учётные записи только для чтения с доступом ко всем проверяемым строкам и колонкам. Сравнение выполняется в read-only транзакциях; если row-level security скрывает строки, инструмент возвращает ошибку, а не сравнивает неполную выборку.

## Интерактивный терминальный интерфейс (TUI)

После обновления выполните `./setup.sh`, чтобы установить Textual. TUI работает в обычном терминале и по SSH; отдельный сервер или браузер не нужен. Рекомендуемый размер терминала — от 120 × 35.

```bash
# Выбрать период и таблицы, затем нажать Run
./dwh-compare.sh tui -c config/config.yaml -r config/registry.yaml -p yesterday

# При завершении также записать обычные JSON-артефакты
./dwh-compare.sh tui -p all --json-out report.json --json-summary summary.json

# Открыть сохранённый полный отчёт без обращения к PostgreSQL
./dwh-compare.sh view report.json
```

В левом списке отображаются статусы PASS, FAIL, ERROR, SKIP, RUN и WAIT, счётчики строк SOURCE/TARGET и число расхождений. `!` обозначает предупреждения. `Δ` — сумма изменённых строк и строк, отсутствующих на одной из сторон; для непроверенных данных показывается `—`.

Справа находятся вкладки **Overview**, **Diffs**, **Schema**, **Scope** и **Logs**. Diffs показывает сохранённые примеры расхождений и дубликатов ключей; выбор строки открывает значения SOURCE и TARGET. Scope показывает фактически применённые ключи, дату, фильтр, сравниваемые, исключённые и пропущенные колонки. В режиме `view` доступны только данные, сохранённые в полном JSON-отчёте (`--json-out`), а не в сокращённом `--json-summary`; дополнительные запросы к БД не выполняются.

| Управление | Действие |
|---|---|
| Стрелки, Tab / Shift+Tab | Навигация по строкам, вкладкам и элементам |
| Space / Toggle | Включить или исключить выделенную таблицу из следующего запуска |
| A (в списке таблиц) | Выбрать все или снять выбор |
| R / Run | Запустить сравнение выбранных таблиц |
| Enter | Открыть Diffs для таблицы; для примера — перейти к значениям |
| T | Вернуться к списку таблиц |
| F / Problems | Показать только расхождения, ошибки, пропуски и предупреждения |
| Filter tables | Поиск таблиц по имени или метке |
| Rerun row | Новый запуск только для выделенной таблицы |
| S / Save JSON | Сохранить полный отчёт по пути в поле экспорта |
| Esc / Stop | Остановить после текущей таблицы; оставшиеся получают SKIP |
| Q / Ctrl+C | Выйти (во время проверки сначала запросить остановку) |

Сравнение использует тот же движок, что и `run`, выполняется в рабочем потоке и постепенно показывает завершённые таблицы. Лимит примеров задаётся существующим `sample_limit`. TUI не запрашивает дополнительные строки ради навигации. Остановка кооперативная: текущий SQL-запрос не прерывается мгновенно, действует настроенный timeout.

Каждый Run/Rerun создаёт отдельную пару snapshot и новый отчёт; результаты разных запусков не смешиваются. При заданных `--json-out` / `--json-summary` новый завершённый запуск перезаписывает указанные файлы — сохраняйте предыдущие отчёты под отдельными именами при необходимости. Для CI/CD и проверки exit code по-прежнему используйте `run`: интерактивные команды предназначены для ручной работы.

TUI-тесты (headless, без PostgreSQL):

```bash
.venv/bin/python -m pytest -q tests/test_tui.py
```

## Конфигурация

`config/config.yaml` поддерживает общий `server` + `source_database` / `target_database` или два полных блока `source` / `target`. Пример — в `config/config.example.yaml`. Секреты можно передавать через `${VAR}` или `${VAR:-default}`. Неизвестные параметры и отсутствующие обязательные переменные — ошибки конфигурации.

```yaml
# Дополнительные параметры config.yaml
ignore_columns: [rid, created_at, updated_at]
period_timezone: Europe/Moscow
fetch_size: 10000
sample_limit: 20
statement_timeout_ms: 300000
```

`sample_limit` ограничивает примеры **по каждой категории** (отсутствующие на source, отсутствующие на target, изменённые строки и дубли ключей), но не итоговые счётчики. `null` — без лимита; `0` — без примеров. Статистика по полям изменённых строк с уникальным ключом рассчитывается независимо от лимита примеров. `statement_timeout_ms: 0` отключает тайм-аут SQL.

### Файл .env

`dwh-compare.sh` автоматически читает `.env` из корня проекта, независимо от текущего каталога. Используйте шаблон [`.env.example`](.env.example). Пример для **локального тестирования**:

```dotenv
DWH_HOST=localhost
DWH_PORT=5432
DWH_USER=postgres
DWH_PASSWORD=postgres
DWH_SOURCE_DB=dwh_prod
DWH_TARGET_DB=dwh_test
```

В `config/config.yaml` используются ссылки `${DWH_HOST}`, `${DWH_PORT}`, `${DWH_USER}`, `${DWH_PASSWORD}`, `${DWH_SOURCE_DB}`, `${DWH_TARGET_DB}` (с допустимыми значениями по умолчанию, как в [config.example.yaml](config/config.example.yaml)). Параметры можно переопределить непосредственно при запуске:

```bash
DWH_TARGET_DB=dwh_test2 ./dwh-compare.sh run \
  -c config/config.yaml -r config/registry.yaml -p all
```

Приоритет: уже заданные переменные окружения → `.env` → значения по умолчанию в YAML. `.env` не выполняется как shell-скрипт; поддерживаются комментарии и кавычки, а значения не интерполируются. Файл необязателен и исключён из Git. При прямом вызове `python -m dwh_compare` автоматическая загрузка не выполняется. После обновления существующей установки повторите `./setup.sh` для установки `python-dotenv`. Пароль `postgres` и суперпользователь подходят только для изолированного тестового PostgreSQL; для реального DWH используйте read-only роль и собственные секреты.

### Реестр

```yaml
tables:
  - schema: mart
    table: orders
    keys: [order_nk]
    mode: unique_key
    date_column: created_at
    ignore_columns: [ingest_ts]
    include_columns: [source_id] # вернуть глобально исключённое поле
    where: "status <> 'draft'"

  - schema: mart
    table: shipments
    keys: [contract_nk, delivery_month]
    mode: grouped_key
    date_column: delivery_month

  - schema: mart
    table: events
    mode: multiset
    date_column: event_date
```

Все поля, кроме исключённых, сравниваются автоматически. `include_columns` отменяет глобальные исключения для конкретной таблицы; это не allowlist. Имена объектов, ключей и дат — точные PostgreSQL identifiers, ignore/include — без учёта регистра. `where` — доверенный SQL-предикат разработчика, одинаковый для обеих сторон; он должен быть детерминированным и не зависеть от времени или случайных значений.

### Пример сравнения и консольного отчёта

Минимальный smoke test: сравним пять заказов в двух БД на локальном PostgreSQL. Создадим одно изменение значения и по одной отсутствующей строке с каждой стороны. Нужны PostgreSQL 13+, `psql` и `createdb`. Все команды выполняются из корня проекта.

**1. Подготовьте подключение и данные**

```bash
./setup.sh
test -e .env || (umask 077; cp .env.example .env)
chmod 600 .env
```

Используйте значения из [`.env.example`](.env.example) (см. [файл .env](#файл-env)): `localhost:5432`, `postgres/postgres`, `dwh_prod` и `dwh_test`. Убедитесь, что `.env` и экспортированные переменные соответствуют этим настройкам. Только для изолированного тестового сервера. Создайте **новые пустые БД** (если они уже созданы и пусты, пропустите `createdb`); не выполняйте пример на рабочих данных.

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

**2. Конфигурация** (содержимое файлов для этого примера; не перезаписывайте свои рабочие настройки).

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

**3. Запуск и сохранение артефактов**

```bash
mkdir -p artifacts
./dwh-compare.sh run -c config/config.yaml -r config/registry.yaml -p all \
  --json-out artifacts/report.json --json-summary artifacts/summary.json \
  2>artifacts/stderr.txt | tee artifacts/stdout.txt
rc=${PIPESTATUS[0]}
echo "Exit code: $rc"
```

Артефакты: `artifacts/stdout.txt` (консоль), `artifacts/stderr.txt` (логи), `artifacts/report.json` (полный отчёт с примерами расхождений), `artifacts/summary.json` (сводка). Для данного теста ожидается exit code `1`; это обнаруженное различие, а не ошибка выполнения.

**4. Ожидаемый консольный вывод** (сокращённый, без служебных строк snapshot):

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

### Режимы

| Режим | Семантика |
|---|---|
| `auto` (default) | Явные `keys` или PK → `unique_key`; если PK отсутствует или полностью исключён → `multiset` |
| `unique_key` | Полный бизнес-ключ уникален на каждой стороне. Дубли делают результат `FAIL`, `data_status=invalid_key` |
| `grouped_key` | Явные ключи; сравниваются мультимножества payload внутри каждого ключа. Дубли допустимы и отражаются в отчёте |
| `multiset` | Нет ключа; сравнивается мультимножество всех включённых колонок, включая кратность одинаковых строк |

Ключ никогда не сокращается. Если часть автоматического PK исключена, требуется явное решение: другой полный ключ, `include_columns` или `mode: multiset`. Явный ключ с исключённой колонкой — ошибка. `NULL` в ключе сравнивается как отдельное значение; повтор того же ключа (включая NULL) считается дублем в `unique_key`.

## Что означает результат

1. Проверка схемы: имена включённых колонок (порядок неважен), типы и typmod (включая precision/scale), nullable, домены, collation и PK. Явная дата/ключ также участвуют в проверке, даже если дата исключена из payload. При несовместимости схема получает `fail`, данные — `not_checked`, счётчики — `null`. Это не полный DDL diff (индексы, default/check/FK таблиц, default доменов, collation implementation и view SQL не сравниваются).
2. Ключ и payload сериализуются в однозначный JSON-массив текстовых значений и настоящих NULL. Числовой scale нормализуется только в дробной части; float использует полную точность PostgreSQL. Формат дат, timezone, interval и bytea фиксируется на уровне сессии. JSON сравнивается текстово, JSONB — по его PostgreSQL-представлению; массивы — по точному текстовому представлению с границами (без рекурсивной нормализации scale). Пользовательские ENUM сравниваются по значениям; схема учитывает их метки и порядок. DOMAIN использует политику базового типа (включая вложенные домены); проверяются базовый тип, typmod, NOT NULL, collation и определения ограничений домена. Массивы ENUM и поддерживаемых DOMAIN также поддерживаются.
3. На клиент передаются ключи и MD5 payload; сравниваются количества в мультимножествах. MD5 используется как некриптографический fingerprint: совпадение хеша — вероятностная, а не математическая гарантия. Это не проверка против намеренно сформированных коллизий.
4. Диагностика использует ту же сериализацию, тот же фильтр, тот же snapshot. В `unique_key` по всем изменённым строкам рассчитываются точные счётчики различий по полям. В grouped/multiset остатки показываются как отсутствующие строки с кратностью, без произвольного сопоставления изменённых строк. Значения в JSON — канонические строки либо `null`, отсутствие строки определяется статусом примера.

**Неподдерживаемые типы.** Если тип обычной колонки не поддерживается хотя бы на одной стороне, колонка исключается из проверки данных и схемы с обеих сторон, а остальные колонки сравниваются. Консоль выводит `WARNING`, в полном и сводном JSON есть `skipped_columns` и `warnings`; пользовательские `ignored_columns` остаются отдельным списком. `PASS` с предупреждениями означает совпадение только проверенной части таблицы. Если оставшиеся поля различаются, результат `FAIL`. Если неподдерживаемый тип нужен для ключа или активного фильтра периода либо сравнивать больше нечего, таблица получает `skipped` (итог `INCOMPLETE`, если нет более приоритетной ошибки). Ключи и область сравнения не меняются автоматически.

Для выполненного сравнения выполняется инвариант:

```text
source_count = matched + values_differ + missing_in_target
target_count = matched + values_differ + missing_in_source
```

### Период и snapshots

```bash
./dwh-compare.sh run ... -p yesterday
./dwh-compare.sh run ... -p today
./dwh-compare.sh run ... -p 2026-10-25
./dwh-compare.sh run ... -p 2026-10-01:2026-10-25
./dwh-compare.sh run ... -p all
```

Окно дат полуоткрыто: от начала первого дня до начала дня после последнего. Для `timestamptz` календарные границы берутся из `period_timezone` (по умолчанию UTC); для `date` и `timestamp` без timezone — календарные даты и локальные значения без конвертации. `date_column` требуется при периоде. Опционально `auto_date_column: true` разрешает выбрать единственного известного кандидата; неоднозначность — ошибка. Без даты таблица имеет статус `skipped`. `-p all` снимает только фильтр периода, но сохраняет `where`.

Каждый endpoint использует отдельный read-only `REPEATABLE READ` snapshot на весь запуск. Savepoint на таблицу изолирует SQL-ошибки, не меняя snapshot других таблиц. Метаданные snapshots включены в отчёт. **Это не общий атомарный снимок двух БД**: необходимо сравнивать одинаковый ETL batch, завершённый бизнес-период или остановить запись на время фиксации снимков. Длительные транзакции удерживают MVCC snapshot. Если соединение потеряно, корректно продолжать в прежнем snapshot невозможно.

### Итоговые статусы и коды возврата

| Статус | Exit code | Значение |
|---|---:|---|
| PASS | 0 | Все выбранные таблицы проверены, расхождений нет |
| FAIL | 1 | Обнаружены расхождения или неуникальный ключ |
| ERROR | 2 | Ошибка конфигурации/SQL/соединения или выполнения |
| INCOMPLETE | 3 | Есть пропущенные проверки или нет результатов |

Приоритет итогового статуса: ERROR → INCOMPLETE → FAIL → PASS. `--no-fail-on-diff` меняет только код FAIL на 0, не статус отчёта и не коды ERROR/INCOMPLETE. Пустая CLI-выборка считается ошибкой конфигурации (код 2). В JSON summary сохраняются статус, покрытие, схема, ключи, счётчики и статистика полей без примеров строк. Отчёты могут содержать бизнес-данные — храните их с соответствующими правами.

## Тесты

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q -m 'not integration'

docker compose -f compose.test.yaml up -d --wait
export DWH_COMPARE_TEST_SOURCE_DSN='host=127.0.0.1 port=55432 dbname=dwh_source user=compare password=compare_test'
export DWH_COMPARE_TEST_TARGET_DSN='host=127.0.0.1 port=55433 dbname=dwh_target user=compare password=compare_test'
.venv/bin/python -m pytest -q
# После тестов
docker compose -f compose.test.yaml down -v
```

Интеграционные тесты создают и удаляют собственные временные схемы. Используйте только выделенные тестовые БД. Без двух DSN интеграционные тесты пропускаются. GitHub Actions запускает их на PostgreSQL 16.

### E2E: YAML → CLI → PostgreSQL → JSON

В [`tests/e2e/`](tests/e2e/README.md) находятся реальные `config.yaml`, `registry.yaml`, SQL-фикстуры и декларативная матрица `cases.yaml`. Каждый сценарий запускает штатный CLI отдельным процессом и проверяет exit code, полный JSON и summary. В GitHub Actions E2E выполняются отдельным шагом с JUnit-отчётом; обязательные PostgreSQL-проверки не могут быть тихо пропущены из-за отсутствующих DSN.

```bash
# После запуска тестовых БД и установки DSN (см. выше)
DWH_COMPARE_REQUIRE_E2E=1 .venv/bin/python -m pytest -v -m e2e
```

## Миграция с 0.1

- Укажите `date_column` или `auto_date_column: true` для проверок за период.
- Пересмотрите `keys` и глобальный ignore: составной PK больше не сокращается, явные исключённые ключи недопустимы.
- Из дефолтного ignore и примера конфигурации удалены `source_id`, `deleted_at` как потенциально значимые бизнес-поля. Уже созданный `config/config.yaml` не перезаписывается — исправьте его вручную.
- Неизвестные YAML-параметры теперь отклоняются. Структурные изменения не игнорируются. При необработанных проверках нет ложного успешного exit code.
- Формат отчёта расширен; непроверенные счётчики представлены `null`, `column_diff_counts` доступен для `unique_key`.

## Границы 0.2

Индексы key+hash обеих сторон пока хранятся в памяти Python. При большом количестве изменений дополнительно читаются payload изменённых строк для полной статистики. Нет числовых допусков, произвольных SQL datasets, агрегатных сравнений или bucket/partition drill-down. Эти задачи отделены от исправления корректности базового сравнения.
