"""Textual UI over the existing comparison engine and report DTOs."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from threading import Event
from typing import Sequence

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import (Button, DataTable, Footer, Header, Input, RichLog,
                             Static, TabbedContent, TabPane)

from dwh_compare.models import AppConfig, RunReport, TableEntry, TableResult
from dwh_compare.report import write_json, write_json_summary
from dwh_compare.html_report import write_html
from dwh_compare.tui.session import display_status, execute_comparison, parse_period, period_label


class RunUpdate(Message):
    """Immutable-by-convention messages; worker never touches widgets."""
    def __init__(self, generation: int, kind: str, value):
        super().__init__()
        self.generation = generation
        self.kind = kind
        self.value = value


class _LogHandler(logging.Handler):
    def __init__(self, emit_message):
        super().__init__(logging.INFO)
        self.emit_message = emit_message

    def emit(self, record):
        # Use message only: no traceback, DSN, or environment dumps added by the UI.
        self.emit_message(f"{record.levelname}: {record.getMessage()}")


def _value(value) -> str:
    return "NULL" if value is None else str(value)


def _count(value) -> str:
    return "—" if value is None else str(value)


def _key(key: dict) -> str:
    return ", ".join(f"{name}={_value(value)}" for name, value in key.items()) or "(multiset)"


def _status_text(status: str) -> Text:
    return Text(status, style={"PASS": "green", "FAIL": "red", "ERROR": "bold red",
                               "SKIP": "yellow", "RUN": "cyan", "WAIT": "dim"}.get(status, ""))


class CompareApp(App):
    TITLE = "DWH Compare"
    BINDINGS = [Binding("q", "quit", "Quit"), Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
                Binding("r", "run_selected", "Run"), Binding("f", "filter_problems", "Problems"),
                Binding("space", "toggle_table", "Toggle table"), Binding("a", "select_all", "All/none"),
                Binding("s", "save_report", "Save"), Binding("t", "focus_tables", "Tables"),
                Binding("escape", "stop_run", "Stop")]
    CSS = """
    Screen { layout: vertical; }
    #endpoints, #progress { height: auto; padding: 0 1; }
    #progress { color: $accent; }
    #controls, #export, #table-filter { height: 3; }
    #period { width: 1fr; min-width: 16; }
    #filter { width: 1fr; min-width: 10; }
    Button { min-width: 8; }
    #report-path { width: 1fr; }
    #workspace { height: 1fr; }
    #left { width: 46%; border: solid $primary; }
    #right { width: 54%; border: solid $primary; }
    #tables { height: 1fr; }
    #tabs { height: 1fr; }
    #tabs ContentSwitcher, #tabs TabPane, #tabs VerticalScroll { height: 1fr; }
    #samples { height: 2fr; min-height: 4; }
    #cells { height: 3fr; min-height: 4; }
    #sample-note { height: auto; }
    #overview, #schema, #scope { padding: 0 1; }
    #logs { height: 1fr; }
    """

    def __init__(self, *, config: AppConfig | None = None, entries: Sequence[TableEntry] = (),
                 period: str = "yesterday", report: RunReport | None = None,
                 json_out: str | None = None, json_summary: str | None = None,
                 html_out: str | None = None):
        super().__init__()
        if (config is None) == (report is None):
            raise ValueError("Choose either live configuration or a saved report")
        self.config = config
        self.entries = {e.display_name: e for e in entries}
        self.report = report
        self.results = {r.table: r for r in report.results} if report else {}
        self.names = list(self.entries) if config is not None else list(self.results)
        self.selected = set(self.entries)
        self.initial_period = period if report is None else period_label(report.period)
        self.auto_out, self.auto_summary, self.auto_html = json_out, json_summary, html_out
        self.run_active = False
        self.generation = 0
        self.stop_requested = Event()
        self.active_name: str | None = None
        self.run_names: set[str] = set()
        self.focus_name: str | None = None
        self.problems_only = False
        self.ui_ready = False
        self.rebuilding = False
        self.detail_token = None
        self.resolved_period = None

    @property
    def offline(self) -> bool:
        return self.config is None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="endpoints")
        with Horizontal(id="controls"):
            yield Input(value=self.initial_period, placeholder="Period (all / YYYY-MM-DD)", id="period", disabled=self.offline)
            yield Button("Run", id="run", variant="primary", disabled=self.offline)
            yield Button("Rerun row", id="rerun", disabled=self.offline)
            yield Button("Toggle", id="toggle", disabled=self.offline)
            yield Button("Stop", id="stop", disabled=True)
        yield Static(id="progress")
        with Horizontal(id="workspace"):
            with Vertical(id="left"):
                with Horizontal(id="table-filter"):
                    yield Input(placeholder="Filter tables", id="filter")
                    yield Button("Problems", id="problems")
                yield DataTable(id="tables", cursor_type="row", zebra_stripes=True)
            with Vertical(id="right"):
                with TabbedContent(id="tabs"):
                    with TabPane("Overview", id="overview-tab"):
                        with VerticalScroll():
                            yield Static(id="overview")
                    with TabPane("Diffs", id="diff-tab"):
                        yield Static(id="sample-note")
                        yield DataTable(id="samples", cursor_type="row", zebra_stripes=True)
                        yield DataTable(id="cells", cursor_type="row", zebra_stripes=True)
                    with TabPane("Schema", id="schema-tab"):
                        with VerticalScroll():
                            yield Static(id="schema")
                    with TabPane("Scope", id="scope-tab"):
                        with VerticalScroll():
                            yield Static(id="scope")
                    with TabPane("Logs", id="logs-tab"):
                        yield RichLog(id="logs", wrap=True, markup=False, max_lines=1000)
        with Horizontal(id="export"):
            yield Input(value=self.auto_out or self.auto_html or "report.json", placeholder="Report output path", id="report-path")
            yield Button("Save JSON", id="save", disabled=self.report is None)
            yield Button("Export HTML", id="export-html", disabled=self.report is None)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#tables", DataTable).add_columns("Use", "Status", "Table", "Src", "Tgt", "Δ")
        self.query_one("#samples", DataTable).add_columns("Kind", "Key", "Count")
        self.query_one("#cells", DataTable).add_columns("Column", "SOURCE", "TARGET")
        self.ui_ready = True
        self._update_endpoints()
        self._refresh_tables()
        self._update_progress()
        self.query_one("#tables", DataTable).focus()

    def _update_endpoints(self) -> None:
        if self.config is not None:
            s, t = self.config.source_db, self.config.target_db
            line = f"SOURCE {s.host}:{s.port}/{s.database}  →  TARGET {t.host}:{t.port}/{t.database}"
        else:
            s, t = self.report.source_snapshot or {}, self.report.target_snapshot or {}
            line = f"OFFLINE • SOURCE {s.get('database', '?')}  →  TARGET {t.get('database', '?')}"
        if self.report is not None:
            if self.report.shared_snapshot is True:
                line += "  |  Shared snapshot"
            line += f"  |  Period: {period_label(self.report.period)} ({self.report.period_timezone})"
        elif self.run_active:
            line += f"  |  Running period: {self.resolved_period} ({self.config.period_timezone})"
        self.query_one("#endpoints", Static).update(Text(line))

    def _update_progress(self, notice: str | None = None) -> None:
        if notice is not None:
            line = notice
        elif self.run_active:
            done = len(self.run_names & self.results.keys())
            line = f"RUN {done}/{len(self.run_names)} • {self.active_name or 'Connecting / preparing'}"
            if self.stop_requested.is_set():
                line += " • stopping after current table"
        elif self.report is not None:
            summary = self.report.summary
            line = (f"RESULT: {self.report.status} • PASS {summary['ok']} • FAIL {summary['differ']} "
                    f"• ERROR {summary['error']} • SKIP {summary['skipped']}")
        else:
            line = f"Ready • {len(self.selected)}/{len(self.entries)} selected • Space to toggle; Run to start"
        self.query_one("#progress", Static).update(Text(line))

    def _visible_names(self) -> list[str]:
        query = self.query_one("#filter", Input).value.casefold()
        return [name for name in self.names
                if (query in name.casefold() or
                    (name in self.entries and any(query in value.casefold() for value in
                        (self.entries[name].full_name, self.entries[name].target_full_name))) or
                    (name in self.results and any(query in (value or "").casefold() for value in
                        (self.results[name].source_object, self.results[name].target_object))))
                and (not self.problems_only or (name in self.results and
                     (self.results[name].status != "ok" or self.results[name].warnings)))]

    def _refresh_tables(self) -> None:
        table = self.query_one("#tables", DataTable)
        visible = self._visible_names()
        if self.focus_name not in visible:
            self.focus_name = visible[0] if visible else None
        self.rebuilding = True
        try:
            table.clear()
            for name in visible:
                r = self.results.get(name)
                if r:
                    state = display_status(r)
                elif self.run_active and name == self.active_name:
                    state = "RUN"
                else:
                    state = "WAIT" if (self.run_active and name in self.run_names) or (not self.run_names and name in self.selected) else "—"
                delta = (r.values_differ + r.missing_in_source + r.missing_in_target
                         if r and all(v is not None for v in (r.values_differ, r.missing_in_source, r.missing_in_target))
                         else None)
                status = _status_text(state)
                if r and r.warnings:
                    status.append(" !", style="yellow")
                table.add_row("" if self.offline else ("✓" if name in self.selected else "·"),
                              status, Text(name), _count(r.source_count if r else None),
                              _count(r.target_count if r else None), _count(delta), key=name)
            if self.focus_name is not None:
                table.move_cursor(row=visible.index(self.focus_name), column=0, animate=False)
        finally:
            self.rebuilding = False
        self._show_details()

    def _show_details(self) -> None:
        r = self.results.get(self.focus_name or "")
        entry = self.entries.get(self.focus_name or "")
        token = (self.focus_name, id(r) if r is not None else None)
        if token == self.detail_token:
            return
        self.detail_token = token
        overview, schema, scope = (self.query_one(f"#{key}", Static) for key in ("overview", "schema", "scope"))
        samples, cells = (self.query_one(f"#{key}", DataTable) for key in ("samples", "cells"))
        samples.clear()
        cells.clear()
        if r is None:
            overview.update(Text(self.focus_name or "No table selected"))
            schema.update(Text("No result yet"))
            scope.update(Text(entry.model_dump_json(indent=2, by_alias=True) if entry else "No result yet"))
            self.query_one("#sample-note", Static).update(Text("No result yet"))
            return
        headline = Text(r.table + "\n", style="bold")
        if r.source_object and r.target_object and (r.source_object != r.target_object or r.table != r.source_object):
            headline.append(f"SOURCE: {r.source_object}\nTARGET: {r.target_object}\n")
        headline.append_text(_status_text(display_status(r)))
        headline.append(f"  schema={r.schema_status}  data={r.data_status}\n\n")
        for label, val in (("Source", r.source_count), ("Target", r.target_count), ("Matched", r.matched),
                           ("Changed", r.values_differ), ("Only source", r.missing_in_target),
                           ("Only target", r.missing_in_source), ("Duration, s", r.duration_seconds),
                           ("Duplicate keys source", r.source_duplicate_keys),
                           ("Duplicate keys target", r.target_duplicate_keys)):
            headline.append(f"{label}: {_count(val)}\n")
        if r.error:
            headline.append(f"\n{r.error}\n", style="red")
        for warning in r.warnings:
            headline.append(f"\nWARNING: {warning}\n", style="yellow")
        if r.column_diff_counts:
            headline.append("\nChanged column counts:\n")
            for col, count in sorted(r.column_diff_counts.items(), key=lambda item: (-item[1], item[0])):
                if count:
                    headline.append(f"  {col}: {count}\n")
        overview.update(headline)
        schema.update(Text(f"Schema: {r.schema_status}\n\n" + "\n\n".join(
            f"{d.kind}: {d.column or ''}\nSOURCE: {json.dumps(d.source, ensure_ascii=False, default=str)}\n"
            f"TARGET: {json.dumps(d.target, ensure_ascii=False, default=str)}" for d in r.schema_diffs)))
        scope.update(Text("\n".join([f"SOURCE object: {r.source_object or '—'}",
            f"TARGET object: {r.target_object or '—'}", f"Mode: {r.mode or '—'}", f"Date: {r.date_column or '—'}",
            f"Where: {r.where or '—'}", f"Keys: {', '.join(r.key_columns) or '—'}",
            f"Compared ({len(r.compared_columns)}): {', '.join(r.compared_columns) or '—'}",
            f"Ignored ({len(r.ignored_columns)}): {', '.join(r.ignored_columns) or '—'}",
            f"Skipped ({len(r.skipped_columns)}): {', '.join(r.skipped_columns) or '—'}"])))
        self.query_one("#sample-note", Static).update(Text(
            f"Saved examples: {len(r.samples)} row diffs, {len(r.duplicate_samples)} duplicate keys. "
            "Only values present in report; not a full diff."))
        for index, sample in enumerate(r.samples):
            samples.add_row(Text(sample.status), Text(_key(sample.key)), str(sample.count), key=f"row:{index}")
        for index, sample in enumerate(r.duplicate_samples):
            samples.add_row("duplicate_key", Text(_key(sample.key)),
                            f"{sample.source_count}/{sample.target_count}", key=f"dup:{index}")
        if samples.row_count:
            samples.move_cursor(row=0, column=0, animate=False)
            self._show_sample("row:0" if r.samples else "dup:0")

    def _show_sample(self, key: str) -> None:
        r = self.results.get(self.focus_name or "")
        cells = self.query_one("#cells", DataTable)
        cells.clear()
        if r is None:
            return
        kind, _, idx = key.partition(":")
        if not idx.isdigit():
            return
        i = int(idx)
        if kind == "dup" and i < len(r.duplicate_samples):
            d = r.duplicate_samples[i]
            cells.add_row("Occurrences", str(d.source_count), str(d.target_count))
        elif kind == "row" and i < len(r.samples):
            d = r.samples[i]
            for col, value in d.key.items():
                cells.add_row(Text(col), Text(_value(value) if d.status != "missing_in_source" else "<absent row>"),
                              Text(_value(value) if d.status != "missing_in_target" else "<absent row>"))
            for c in d.columns:
                cells.add_row(Text(c.column), Text("<absent row>" if d.status == "missing_in_source" else _value(c.source), style="red"),
                              Text("<absent row>" if d.status == "missing_in_target" else _value(c.target), style="green"))

    def on_unmount(self) -> None:
        self.ui_ready = False
        self.stop_requested.set()

    def _current_row_key(self, event: DataTable.RowHighlighted | DataTable.RowSelected) -> str | None:
        # Empty tables can emit RowHighlighted(-1, None) in Textual 1.0.
        # Queued events may also refer to rows removed by a filter or refresh.
        if not self.is_running or not self.ui_ready or self.rebuilding:
            return None
        table, row, key = event.data_table, event.cursor_row, event.row_key
        if table.id not in {"tables", "samples"}:
            return None
        if key is None or key.value is None or not 0 <= row < table.row_count:
            return None
        if row != table.cursor_row or key not in table.rows or table.get_row_index(key) != row:
            return None
        return key.value

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = self._current_row_key(event)
        if key is None:
            return
        if event.data_table.id == "tables" and key in self._visible_names():
            if key != self.focus_name:
                self.focus_name = key
                self._show_details()
        elif event.data_table.id == "samples":
            self._show_sample(key)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        key = self._current_row_key(event)
        if key is None:
            return
        if event.data_table.id == "tables":
            if key not in self._visible_names():
                return
            if key != self.focus_name:
                self.focus_name = key
                self._show_details()
            self.query_one("#tabs", TabbedContent).active = "diff-tab"
            self.call_after_refresh(self._focus_samples)
        elif event.data_table.id == "samples":
            self._show_sample(key)
            self.query_one("#cells", DataTable).focus()

    def _focus_samples(self) -> None:
        if self.is_running and self.ui_ready:
            self.query_one("#samples", DataTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if self.is_running and self.ui_ready and event.input.id == "filter":
            self._refresh_tables()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if not self.is_running or not self.ui_ready:
            return
        actions = {"run": self.action_run_selected, "rerun": self._rerun_row, "toggle": self._toggle,
                   "stop": self.action_stop_run, "problems": self.action_filter_problems,
                   "save": self.action_save_report, "export-html": self.action_export_html}
        if event.button.id in actions:
            actions[event.button.id]()

    def action_focus_tables(self) -> None:
        self.query_one("#tables", DataTable).focus()

    def action_filter_problems(self) -> None:
        self.problems_only = not self.problems_only
        self.query_one("#problems", Button).label = "All tables" if self.problems_only else "Problems"
        self._refresh_tables()

    def _toggle(self) -> None:
        if self.offline or self.run_active or self.focus_name not in self.entries:
            return
        if self.focus_name in self.selected:
            self.selected.remove(self.focus_name)
        else:
            self.selected.add(self.focus_name)
        self._refresh_tables()
        self._update_progress()

    def action_toggle_table(self) -> None:
        if self.query_one("#tables", DataTable).has_focus:
            self._toggle()

    def action_select_all(self) -> None:
        if self.offline or self.run_active or not self.query_one("#tables", DataTable).has_focus:
            return
        self.selected = set() if len(self.selected) == len(self.entries) else set(self.entries)
        self._refresh_tables()
        self._update_progress()

    def action_run_selected(self) -> None:
        self._start_comparison([entry for name, entry in self.entries.items() if name in self.selected])

    def _rerun_row(self) -> None:
        if self.focus_name in self.entries:
            self._start_comparison([self.entries[self.focus_name]])

    def _set_comparison_active(self, running: bool) -> None:
        self.run_active = running
        for name in ("run", "rerun", "toggle"):
            self.query_one(f"#{name}", Button).disabled = running or self.offline
        self.query_one("#period", Input).disabled = running or self.offline
        self.query_one("#stop", Button).disabled = not running
        for name in ("save", "export-html"):
            self.query_one(f"#{name}", Button).disabled = running or self.report is None

    def _start_comparison(self, entries: list[TableEntry]) -> None:
        if self.offline or self.run_active:
            return
        if not entries:
            self.notify("Select at least one table", severity="warning")
            return
        try:
            period = parse_period(self.query_one("#period", Input).value, self.config.period_timezone)
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        self.generation += 1
        generation = self.generation
        self.stop_requested = Event()
        stop = self.stop_requested
        self.report = None  # New snapshot pair: never merge old and new results.
        self.results = {}
        self.run_names = {entry.display_name for entry in entries}
        self.active_name = None
        self.resolved_period = period_label(period)
        self.problems_only = False
        self.query_one("#problems", Button).label = "Problems"
        self.query_one("#logs", RichLog).clear()
        self._set_comparison_active(True)
        self._refresh_tables()
        self._update_endpoints()
        self._update_progress()
        self.run_worker(lambda: self._execute_worker(generation, entries, period, stop), thread=True,
                        name="comparison", exit_on_error=False)

    def _execute_worker(self, generation, entries, period, stop) -> None:
        def send(kind, value):
            self.post_message(RunUpdate(generation, kind, value))
        logger = logging.getLogger("dwh_compare")
        handler = _LogHandler(lambda value: send("log", value))
        old_level, old_propagate = logger.level, logger.propagate
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            report = execute_comparison(self.config, entries, period, stop,
                lambda entry: send("start", entry.display_name), lambda result: send("result", result))
            outcome = ("done", report)
        except Exception as exc:
            outcome = ("error", str(exc))
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
            logger.propagate = old_propagate
        send(*outcome)

    def on_run_update(self, event: RunUpdate) -> None:
        if not self.is_running or not self.ui_ready or event.generation != self.generation:
            return
        kind, value = event.kind, event.value
        if kind == "log":
            self.query_one("#logs", RichLog).write(Text(value))
            return
        if kind == "start":
            self.active_name = value
        elif kind == "result":
            self.results[value.table] = value
            self.active_name = None
        elif kind == "done":
            self.report = value
            self.results = {r.table: r for r in value.results}
            self.active_name = None
            self._set_comparison_active(False)
            self._update_endpoints()
            try:
                if self.auto_out:
                    write_json(value, self.auto_out)
                if self.auto_summary:
                    write_json_summary(value, self.auto_summary)
                if self.auto_html:
                    write_html(value, self.auto_html)
            except OSError as exc:
                self.notify(f"Cannot write report: {exc}", severity="error")
        elif kind == "error":
            self._set_comparison_active(False)
            self.active_name = None
            self.query_one("#logs", RichLog).write(Text(value, style="red"))
            self._refresh_tables()
            self._update_progress(f"ERROR: {value}")
            return
        self._refresh_tables()
        self._update_progress()

    def action_stop_run(self) -> None:
        if self.run_active:
            self.stop_requested.set()
            self._update_progress()

    def action_save_report(self) -> None:
        if self.run_active or self.report is None:
            return
        path = self.query_one("#report-path", Input).value.strip()
        if not path:
            self.notify("Enter a JSON output path", severity="warning")
            return
        try:
            path = str(Path(path).with_suffix(".json")) if Path(path).suffix.lower() in {".html", ".htm"} else path
            write_json(self.report, Path(path))
        except OSError as exc:
            self.notify(str(exc), severity="error")
        else:
            self.notify(f"Saved {path}")

    def action_export_html(self) -> None:
        if self.run_active or self.report is None:
            return
        path = self.query_one("#report-path", Input).value.strip()
        if not path:
            self.notify("Enter a report output path", severity="warning")
            return
        try:
            output = Path(path).with_suffix(".html")
            write_html(self.report, output)
        except (OSError, ValueError) as exc:
            self.notify(str(exc), severity="error")
        else:
            self.notify(f"Saved {output}")

    def action_quit(self) -> None:
        if self.run_active:
            self.action_stop_run()
            self.notify("Stopping after current table. Quit when the run has finished.", severity="warning")
        else:
            self.exit()
