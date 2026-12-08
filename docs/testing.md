[← README](../README.md)

# Тестирование проекта

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q -m 'not integration and not e2e'

docker compose -f compose.test.yaml up -d --wait
export DWH_COMPARE_TEST_SOURCE_DSN='host=127.0.0.1 port=55432 dbname=dwh_source user=compare password=compare_test'
export DWH_COMPARE_TEST_TARGET_DSN='host=127.0.0.1 port=55433 dbname=dwh_target user=compare password=compare_test'
.venv/bin/python -m pytest -q
# После тестов
docker compose -f compose.test.yaml down -v
```

Интеграционные тесты создают и удаляют собственные временные схемы. Используйте только выделенные тестовые БД. Без двух DSN интеграционные тесты пропускаются. GitHub Actions запускает их на PostgreSQL 16.

## E2E: YAML → CLI → PostgreSQL → JSON

В [`tests/e2e/`](../tests/e2e/README.md) находятся реальные `config.yaml`, `registry.yaml`, SQL-фикстуры и декларативная матрица `cases.yaml`. Каждый сценарий запускает штатный CLI отдельным процессом и проверяет exit code, полный JSON и summary. В GitHub Actions E2E выполняются отдельным шагом с JUnit-отчётом; обязательные PostgreSQL-проверки не могут быть тихо пропущены из-за отсутствующих DSN.

```bash
# После запуска тестовых БД и установки DSN (см. выше)
DWH_COMPARE_REQUIRE_E2E=1 .venv/bin/python -m pytest -v -m e2e
```

## TUI без PostgreSQL

```bash
.venv/bin/python -m pytest -q tests/test_tui.py
```

См. [снимок интерфейса](tui.md#скриншот).

## E2E в одной БД

Матрица [`same_database_cases.yaml`](../tests/e2e/same_database_cases.yaml) проверяет
разные VIEW/таблицы и схемы, `target_*`, выбор по label, общий snapshot, JSON/HTML и
изоляцию SQL-ошибок. Нужен только `DWH_COMPARE_TEST_SOURCE_DSN` выделенной тестовой БД.

```bash
DWH_COMPARE_REQUIRE_E2E=1 .venv/bin/python -m pytest -v tests/e2e/test_same_database.py
```

Эти сценарии автоматически включены в общий запуск E2E и публикацию GitHub Pages.


Матрицы E2E также содержат MATERIALIZED VIEW в одной и в разных БД: проверяются
типизированные колонки, сравнение с обычным VIEW, числовой typmod, период/WHERE,
дубли ключей, сохранённые (не обновлённые) строки и ошибка `WITH NO DATA` с
продолжением запуска. E2E-артефакты различают пустую и неинициализированную MATVIEW.
