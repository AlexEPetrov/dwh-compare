[← README](../README.md)

# Конфигурация

`config/config.yaml` поддерживает общий `server` + `source_database` / `target_database` или два полных блока `source` / `target`. Пример — в [`config/config.example.yaml`](../config/config.example.yaml). Секреты можно передавать через `${VAR}` или `${VAR:-default}`. Неизвестные параметры и отсутствующие обязательные переменные — ошибки конфигурации.

```yaml
# Дополнительные параметры config.yaml
ignore_columns: [rid, created_at, updated_at]
period_timezone: Europe/Moscow
fetch_size: 10000
sample_limit: 20
statement_timeout_ms: 300000
```

`sample_limit` ограничивает примеры **по каждой категории** (отсутствующие на source, отсутствующие на target, изменённые строки и дубли ключей), но не итоговые счётчики. `null` — без лимита; `0` — без примеров. Статистика по полям изменённых строк с уникальным ключом рассчитывается независимо от лимита примеров. `statement_timeout_ms: 0` отключает тайм-аут SQL.

## Файл .env

`dwh-compare.sh` автоматически читает `.env` из корня проекта, независимо от текущего каталога. Используйте шаблон [`.env.example`](../.env.example). Пример для **локального тестирования**:

```dotenv
DWH_HOST=localhost
DWH_PORT=5432
DWH_USER=postgres
DWH_PASSWORD=postgres
DWH_SOURCE_DB=dwh_prod
DWH_TARGET_DB=dwh_test
```

В `config/config.yaml` используются ссылки `${DWH_HOST}`, `${DWH_PORT}`, `${DWH_USER}`, `${DWH_PASSWORD}`, `${DWH_SOURCE_DB}`, `${DWH_TARGET_DB}` (с допустимыми значениями по умолчанию, как в [config.example.yaml](../config/config.example.yaml)). Параметры можно переопределить непосредственно при запуске:

```bash
DWH_TARGET_DB=dwh_test2 ./dwh-compare.sh run \
  -c config/config.yaml -r config/registry.yaml -p all
```

Приоритет: уже заданные переменные окружения → `.env` → значения по умолчанию в YAML. `.env` не выполняется как shell-скрипт; поддерживаются комментарии и кавычки, а значения не интерполируются. Файл необязателен и исключён из Git. При прямом вызове `python -m dwh_compare` автоматическая загрузка не выполняется. После обновления существующей установки повторите `./setup.sh` для установки `python-dotenv`. Пароль `postgres` и суперпользователь подходят только для изолированного тестового PostgreSQL; для реального DWH используйте read-only роль и собственные секреты.

## Реестр

Штатный шаблон: [`config/registry.example.yaml`](../config/registry.example.yaml).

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

## Режимы

| Режим | Семантика |
|---|---|
| `auto` (default) | Явные `keys` или PK → `unique_key`; если PK отсутствует или полностью исключён → `multiset` |
| `unique_key` | Полный бизнес-ключ уникален на каждой стороне. Дубли делают результат `FAIL`, `data_status=invalid_key` |
| `grouped_key` | Явные ключи; сравниваются мультимножества payload внутри каждого ключа. Дубли допустимы и отражаются в отчёте |
| `multiset` | Нет ключа; сравнивается мультимножество всех включённых колонок, включая кратность одинаковых строк |

Ключ никогда не сокращается. Если часть автоматического PK исключена, требуется явное решение: другой полный ключ, `include_columns` или `mode: multiset`. Явный ключ с исключённой колонкой — ошибка. `NULL` в ключе сравнивается как отдельное значение; повтор того же ключа (включая NULL) считается дублем в `unique_key`.
