"""Offline browsing, worker events, navigation and cancellation (no PostgreSQL)."""
import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

import pytest
from textual.widgets import Button, DataTable, Input, TabbedContent

from dwh_compare.models import AppConfig, ColumnDiff, RowDiff, RunReport, TableEntry, TableResult
from dwh_compare.report import write_json, write_json_summary
from dwh_compare.tui.app import CompareApp, RunUpdate
from dwh_compare.tui.session import read_report


def _report(*results):
    now = datetime.now(timezone.utc)
    return RunReport(started_at=now, finished_at=now, results=list(results),
                     source_snapshot={"database": "dwh_prod"}, target_snapshot={"database": "dwh_test"})


def _different(name="mart.orders"):
    return TableResult(table=name, status="differ", mode="unique_key", schema_status="pass",
                       data_status="fail", source_count=2, target_count=2, matched=1,
                       missing_in_source=0, missing_in_target=0, values_differ=1,
                       key_columns=["order_nk"], compared_columns=["value"], ignored_columns=["id"],
                       skipped_columns=["location"], warnings=["Unsupported type: point"],
                       samples=[RowDiff(status="values_differ", key={"order_nk": "2"},
                                       columns=[ColumnDiff(column="value", source="200.5", target="250")])])


def _ok(name="mart.customers"):
    return TableResult(table=name, status="ok", schema_status="pass", data_status="pass",
                       source_count=1, target_count=1, matched=1, values_differ=0,
                       missing_in_source=0, missing_in_target=0)


def _config():
    return AppConfig.model_validate({"server": {"user": "compare"},
                                     "source_database": "prod", "target_database": "test"})


def test_report_reader_rejects_summary_and_roundtrips(tmp_path):
    report = _report(_different(), _ok())
    full, summary = tmp_path / "full.json", tmp_path / "summary.json"
    write_json(report, full)
    write_json_summary(report, summary)
    loaded = read_report(full)
    assert loaded.status == "FAIL"
    assert loaded.results[0].samples[0].columns[0].target == "250"
    with pytest.raises(ValueError, match="full report"):
        read_report(summary)


def test_offline_navigation_filter_and_save(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline viewer must not execute comparisons")
    monkeypatch.setattr("dwh_compare.tui.app.execute_comparison", forbidden)
    app = CompareApp(report=_report(_different(), _ok()))
    path = tmp_path / "copy.json"
    screenshot_dir = Path(os.environ.get("DWH_COMPARE_TUI_SCREENSHOT_DIR") or
                          os.environ.get("DWH_COMPARE_E2E_ARTIFACTS") or tmp_path)

    def capture(filename):
        # Exercise actual Textual export on every run, with synthetic fixtures only.
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        screenshot = Path(app.save_screenshot(filename=filename, path=str(screenshot_dir)))
        assert screenshot.is_file()
        assert "<svg" in screenshot.read_text(encoding="utf-8")

    async def check():
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            tables = app.query_one("#tables", DataTable)
            assert tables.row_count == 2
            tables.focus()
            await pilot.pause()
            assert app.query_one("#tabs", TabbedContent).active == "overview-tab"
            capture("tui-overview.svg")
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#tabs", TabbedContent).active == "diff-tab"
            assert app.query_one("#samples", DataTable).row_count == 1
            cells = app.query_one("#cells", DataTable)
            assert cells.row_count == 2
            assert [str(v) for v in cells.get_row_at(1)] == ["value", "200.5", "250"]
            capture("tui-diff.svg")
            app.action_filter_problems()
            await pilot.pause()
            assert tables.row_count == 1
            app.action_run_selected()  # offline no-op
            app.query_one("#report-path", Input).value = str(path)
            app.action_save_report()
            assert read_report(path).results[0].warnings == ["Unsupported type: point"]
            await pilot.click("#export-html")
            await pilot.pause()
            assert "250" in path.with_suffix(".html").read_text(encoding="utf-8")
            assert read_report(path).status == "FAIL"
    asyncio.run(check())


async def _until(pilot, predicate):
    for _ in range(100):
        if predicate():
            return
        await pilot.pause(0.02)
    pytest.fail("TUI event did not arrive")


def test_live_worker_progress_and_rerun_never_mix_reports(tmp_path, monkeypatch):
    release = Event()
    runs = []
    entries = [TableEntry(schema="mart", table="orders"), TableEntry(schema="mart", table="customers")]

    def fake(config, selected, period, stop, on_start, on_result):
        runs.append([e.full_name for e in selected])
        results = []
        for i, e in enumerate(selected):
            on_start(e)
            result = _different(e.display_name) if e.table == "orders" else _ok(e.display_name)
            on_result(result)
            results.append(result)
            if len(selected) > 1 and i == 0:
                assert release.wait(timeout=5)
        return _report(*results)
    monkeypatch.setattr("dwh_compare.tui.app.execute_comparison", fake)
    output = tmp_path / "report.json"
    app = CompareApp(config=_config(), entries=entries, period="all", json_out=str(output),
                     html_out=str(output.with_suffix(".html")))

    async def check():
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            try:
                app.action_run_selected()
                await _until(pilot, lambda: "mart.orders" in app.results)
                assert app.run_active and app.report is None
                assert app.query_one("#export-html", Button).disabled
                assert not output.with_suffix(".html").exists()
                assert "mart.customers" not in app.results
                release.set()
                await _until(pilot, lambda: not app.run_active)
                assert len(app.report.results) == 2
                assert len(read_report(output).results) == 2
                assert "mart.customers" in output.with_suffix(".html").read_text(encoding="utf-8")
                app.focus_name = "mart.orders"
                app._rerun_row()
                await _until(pilot, lambda: not app.run_active)
                assert runs == [["mart.orders", "mart.customers"], ["mart.orders"]]
                assert [r.table for r in app.report.results] == ["mart.orders"]
                assert [r.table for r in read_report(output).results] == ["mart.orders"]
                assert "mart.customers" not in output.with_suffix(".html").read_text(encoding="utf-8")
            finally:
                release.set()
    asyncio.run(check())


def test_engine_observers_and_cooperative_stop(monkeypatch):
    from dwh_compare import comparator
    entries = [TableEntry(schema="mart", table="orders"), TableEntry(schema="mart", table="customers")]
    stop = Event()
    started, received = [], []
    monkeypatch.setattr(comparator, "snapshot_info", lambda conn: {"database": "test"})
    monkeypatch.setattr(comparator, "compare_table", lambda s, t, e, c, p: _ok(e.display_name))

    def on_result(result):
        received.append(result)
        stop.set()

    report = comparator.run_comparison(object(), object(), entries, _config(), None,
                                       on_start=lambda e: started.append(e.full_name),
                                       on_result=on_result, should_stop=stop.is_set)
    assert started == ["mart.orders"]
    assert [r.status for r in received] == ["ok", "skipped"]
    assert report.status == "INCOMPLETE"
    assert report.finished_at is not None


def test_queued_ui_events_after_shutdown_are_ignored():
    """A real queued highlight used to query #filter after screen teardown."""
    app = CompareApp(report=_report(_different(), _ok()))

    async def check():
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            table = app.query_one("#tables", DataTable)
            event = DataTable.RowHighlighted(table, table.cursor_row, next(iter(table.rows)))
        assert not app.is_running
        # Keep the mount flag true to reproduce the interval in _shutdown
        # before the app itself receives Unmount, after children are gone.
        app.ui_ready = True
        app.on_data_table_row_highlighted(event)
        app.on_run_update(RunUpdate(app.generation, "log", "late worker message"))
        app._focus_samples()

    asyncio.run(check())


def test_empty_and_stale_row_events():
    """Live startup, empty diff lists and filtering must tolerate invalid rows."""
    entries = [TableEntry(schema="mart", table="orders"),
               TableEntry(schema="mart", table="customers")]
    app = CompareApp(config=_config(), entries=entries, period="all")

    async def check():
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            tables = app.query_one("#tables", DataTable)
            samples = app.query_one("#samples", DataTable)
            assert tables.row_count == 2 and samples.row_count == 0
            # Reproduce the exact event from Textual, including its absent key.
            app.on_data_table_row_highlighted(DataTable.RowHighlighted(samples, -1, None))
            app.on_data_table_row_selected(DataTable.RowSelected(samples, -1, None))
            assert app.focus_name == "mart.orders"
            stale_key = next(iter(tables.rows))
            filter_input = app.query_one("#filter", Input)
            filter_input.value = "no-matching-table"
            await pilot.pause()
            assert tables.row_count == 0 and app.focus_name is None
            app.on_data_table_row_highlighted(DataTable.RowHighlighted(tables, -1, None))
            app.on_data_table_row_selected(DataTable.RowSelected(tables, -1, None))
            filter_input.value = "customers"
            await pilot.pause()
            assert tables.row_count == 1 and app.focus_name == "mart.customers"
            # Same cursor index as before filtering, but a different row key.
            app.on_data_table_row_highlighted(DataTable.RowHighlighted(tables, 0, stale_key))
            app.on_data_table_row_selected(DataTable.RowSelected(tables, 0, stale_key))
            assert app.focus_name == "mart.customers"
            assert app.query_one("#tabs", TabbedContent).active == "overview-tab"
            tables.focus()
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#tabs", TabbedContent).active == "diff-tab"
            assert samples.row_count == 0

    asyncio.run(check())
