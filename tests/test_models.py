from datetime import date

from dwh_compare.models import Period, Registry, TableEntry


def test_period_yesterday():
    p = Period.parse("yesterday", today=date(2026, 10, 26))
    assert p.start == date(2026, 10, 25)


def test_registry_no_keys():
    reg = Registry(
        tables=[
            TableEntry(schema="mart", table="orders", enabled=True),
            TableEntry(schema="mart", table="x", enabled=False),
        ]
    )
    assert len(reg.enabled_tables()) == 1
    assert reg.enabled_tables()[0].table == "orders"


def test_list_tables_loads():
    from dwh_compare.config import load_registry

    reg = load_registry("config/registry.example.yaml")
    assert len(reg.enabled_tables()) == 2


def test_result_status_and_exit_codes():
    from datetime import datetime, timezone
    from dwh_compare.models import RunReport, TableResult
    report = RunReport(started_at=datetime.now(timezone.utc))
    assert report.status == "INCOMPLETE" and report.exit_code(False) == 3
    report.results = [TableResult(table="a", status="ok")]
    assert report.ok and report.exit_code() == 0
    report.results.append(TableResult(table="b", status="differ"))
    assert report.status == "FAIL" and report.exit_code() == 1 and report.exit_code(False) == 0
    report.results.append(TableResult(table="c", status="skipped"))
    assert not report.ok and report.exit_code(False) == 3
    report.results.append(TableResult(table="d", status="error"))
    assert report.status == "ERROR" and report.exit_code(False) == 2
    assert report.model_dump(mode="json")["ok"] is False


def test_invalid_configuration_and_unknown_selection():
    import pytest
    from dwh_compare.models import AppConfig
    cfg = {"server": {"user": "u"}, "source_database": "s", "target_database": "t"}
    for extra in ({"fetch_size": 0}, {"sample_limit": -1}, {"period_timezone": "Bogus/Zone"}, {"typo": 1}):
        with pytest.raises(ValueError):
            AppConfig.model_validate(cfg | extra)
    with pytest.raises(ValueError):
        TableEntry(schema="s", table="t", mode="grouped_key")
    reg = Registry(tables=[TableEntry(schema="s", table="t")])
    with pytest.raises(ValueError, match="Unknown"):
        reg.enabled_tables(only=["t", "typo"])
