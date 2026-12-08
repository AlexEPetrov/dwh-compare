# dwh-compare

Технический инструмент регрессионной проверки DWH: сравнивает результаты двух PostgreSQL (SOURCE ↔ TARGET), например после изменения ETL. Детерминированное сравнение, read-only подключение, CLI для автоматизации и интерактивный TUI для анализа расхождений.

Python 3.12 · PostgreSQL 13+ (интеграционные тесты на 16) · Linux/SSH

## Быстрый старт

```bash
./setup.sh
# Локальное тестирование: создать .env, не перезаписывая существующий.
test -e .env || (umask 077; cp .env.example .env)
chmod 600 .env
```

Настройте [`.env`](docs/configuration.md#файл-env) и [реестр таблиц](docs/configuration.md#реестр). `setup.sh` создаёт конфигурации, но не создаёт базы. Для запуска с нуля на локальном PostgreSQL см. **[готовый smoke test](docs/quickstart.md)**: создание БД, SQL, YAML, ожидаемый вывод и артефакты.

### CLI — автоматизированные проверки

```bash
./dwh-compare.sh run -c config/config.yaml -r config/registry.yaml -p yesterday \
  --json-out report.json --json-summary summary.json --html-out report.html
```

`-p all` — все записи, `-p YYYY-MM-DD` — один день, `-p YYYY-MM-DD:YYYY-MM-DD` — диапазон. `-t mart.orders` — только указанная таблица. Используйте read-only роль с доступом ко всем проверяемым строкам и колонкам.

### TUI — интерактивное сравнение

```bash
./dwh-compare.sh tui -p yesterday
# Просмотр полного сохранённого отчёта без PostgreSQL:
./dwh-compare.sh view report.json
```

Выберите период и таблицы, нажмите **Run**. Слева — таблицы и статусы; справа — Overview, Diffs, Schema, Scope, Logs. Enter открывает детализацию, Space выбирает таблицу, F фильтрует проблемы, R запускает сравнение, Q завершает работу. Интерфейс работает в обычном терминале и по SSH; рекомендуемый размер — от 120 × 35.

![DWH Compare — Overview](https://alexepetrov.github.io/dwh-compare/tui-overview.svg)

*Реальный экран Textual на синтетических данных; обновляется автоматически при публикации GitHub Pages из `main`.*

[Руководство TUI и детализация расхождений](docs/tui.md) · [Снимки конкретного запуска CI](https://github.com/AlexEPetrov/dwh-compare/actions) (архив `e2e-results`).

### HTML — отчёт для браузера

Откройте `report.html` после запуска CLI, нажмите **Export HTML** в TUI или преобразуйте сохранённый полный JSON без повторного сравнения:

```bash
./dwh-compare.sh report report.json --html-out report.html
```

Автономный отчёт содержит сводку, фильтры, сортировку, SOURCE/TARGET и детализацию полей. Печать в PDF — из браузера. [Руководство HTML](docs/html-report.md) · [Пример отчёта (синтетические данные)](https://alexepetrov.github.io/dwh-compare/comparison-report.html).

## Минимальный реестр

`config/registry.yaml`:

```yaml
tables:
  - schema: mart
    table: orders
    keys: [order_nk]
    date_column: created_at
```

Ключ — гранулярность сопоставления; остальные поля сравниваются автоматически с учётом исключений. `date_column` может быть бизнес-датой или датой поступления документа. `where` позволяет дополнительно ограничить выборку. Для `unique_key` дубли ключей дают FAIL; для допустимых повторов есть `grouped_key`, а без ключа — `multiset`.

## Результат

| Статус | Exit code CLI | Значение |
|---|---:|---|
| PASS | 0 | Нет расхождений в проверенной области |
| FAIL | 1 | Расхождения или неуникальный ключ |
| ERROR | 2 | Ошибка конфигурации, подключения или выполнения |
| INCOMPLETE | 3 | Есть пропущенные таблицы или нет результатов |

Неподдерживаемые обычные поля пропускаются с WARNING; PASS относится к проверенным колонкам. Сравнение использует независимые read-only snapshots каждой БД, а не общий атомарный снимок. Для автоматизации используйте `run`, для просмотра — `tui` / `view`.

## Документация

| Раздел | Содержание |
|---|---|
| [Быстрый старт](docs/quickstart.md) | Тестовые БД, SQL, YAML, запуск, пример вывода, JSON |
| [Конфигурация](docs/configuration.md) | `.env`, подключения, реестр, исключения, ключи и режимы |
| [HTML](docs/html-report.md) | Автономный отчёт, экспорт, печать в PDF |
| [TUI](docs/tui.md) | Навигация, детализация, повторный запуск, экспорт, скриншот |
| [Семантика сравнения](docs/comparison.md) | Типы, хеши, периоды, snapshots, статусы, ограничения |
| [Тестирование проекта](docs/testing.md) | Unit, PostgreSQL, E2E, headless TUI |

**[Интерактивный E2E-отчёт](https://alexepetrov.github.io/dwh-compare/index.html)** — тестовые данные, конфигурации, консольный вывод и фактические результаты. Для конкретной ветки и коммита используйте артефакт соответствующего [GitHub Actions run](https://github.com/AlexEPetrov/dwh-compare/actions).
