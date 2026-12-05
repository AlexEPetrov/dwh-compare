"""Optional E2E evidence capture and static, self-contained HTML publication."""
from __future__ import annotations

import argparse
from contextvars import ContextVar
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import quote


CURRENT_CASE: ContextVar[Path | None] = ContextVar("e2e_case", default=None)


def root() -> Path | None:
    value = os.getenv("DWH_COMPARE_E2E_ARTIFACTS")
    return Path(value).resolve() if value else None


def case_dir(base: Path, nodeid: str) -> Path:
    name = nodeid.rsplit("::", 1)[-1]
    if "[" in name:
        name = name.split("[", 1)[1].removesuffix("]")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")[:90] or "case"
    return base / "cases" / f"{slug}-{sha256(nodeid.encode()).hexdigest()[:10]}"


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def redact(value: str, env: dict[str, str]) -> str:
    # Never export complete DSNs or passwords. The checked-in test YAML uses placeholders.
    secrets = {v for k, v in env.items() if v and (
        k.endswith("_PASSWORD") or k in {"DWH_COMPARE_TEST_SOURCE_DSN", "DWH_COMPARE_TEST_TARGET_DSN", "PGPASSWORD"}
    )}
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, "<redacted>")
    # Also handle literal password fields if a future scenario adds one.
    def yaml_password(match):
        raw = match[2].strip().strip("'\"")
        return match[0] if raw.startswith("${") and raw.endswith("}") and ":-" not in raw else match[1] + "<redacted>"
    value = re.sub(r"(?im)^([ \t]*password[ \t]*:[ \t]*)([^\r\n]*)", yaml_password, value)
    value = re.sub(r"(?i)(\bpassword\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)", r"\1<redacted>", value)
    return value


def _arg_path(args: list[str], *flags: str) -> Path | None:
    for i, arg in enumerate(args[:-1]):
        if arg in flags:
            return Path(args[i + 1])
    return None


def capture_cli(env: dict[str, str], args, invoke):
    """Capture the exact CLI invocation before assertions; leave test semantics unchanged."""
    directory = CURRENT_CASE.get()
    if directory is None:
        return invoke()
    args = list(map(str, args))
    folder = directory / f"invocation-{len(list(directory.glob('invocation-*'))) + 1:02d}"
    folder.mkdir(parents=True, exist_ok=False)
    paths = {
        "config.yaml": _arg_path(args, "-c", "--config"),
        "registry.yaml": _arg_path(args, "-r", "--registry"),
        "report.json": _arg_path(args, "--json-out"),
        "summary.json": _arg_path(args, "--json-summary"),
    }
    # Files are the actual materialized inputs, including deliberately malformed YAML.
    def copy(name):
        path = paths[name]
        if path is not None and path.is_file():
            (folder / name).write_text(redact(path.read_text(encoding="utf-8"), env), encoding="utf-8")
    for name in ("config.yaml", "registry.yaml"):
        copy(name)
    safe_args = [next((name for name, path in paths.items() if path is not None and str(path) == arg), arg)
                 for arg in args]
    (folder / "command.txt").write_text(redact(shlex.join(["python", "-m", "dwh_compare", *safe_args]), env) + "\n", encoding="utf-8")
    # Only show variables required to interpret the YAML; never dump the process environment.
    variables = {k: ("<redacted>" if k.endswith("_PASSWORD") else redact(v, env))
                 for k, v in sorted(env.items()) if k == "E2E_SCHEMA" or re.fullmatch(
                     r"E2E_(SOURCE|TARGET)_(HOST|PORT|DATABASE|USER|PASSWORD|SSLMODE)", k)}
    write_json(folder / "environment.json", variables)
    meta = {"exit_code": None, "cli_status": None}
    try:
        proc = invoke()
        meta["exit_code"] = proc.returncode
        for name, value in (("stdout.txt", proc.stdout), ("stderr.txt", proc.stderr)):
            (folder / name).write_text(redact(value or "", env), encoding="utf-8")
        return proc
    except subprocess.TimeoutExpired as exc:
        meta["error"] = f"CLI timed out after {exc.timeout}s"
        for name, value in (("stdout.txt", exc.stdout), ("stderr.txt", exc.stderr)):
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            (folder / name).write_text(redact(value or "", env), encoding="utf-8")
        raise
    finally:
        for name in ("report.json", "summary.json"):
            copy(name)
        report = paths["report.json"]
        if report is not None and report.is_file():
            try:
                meta["cli_status"] = json.loads(report.read_text(encoding="utf-8")).get("status")
            except (ValueError, AttributeError):
                pass
        write_json(folder / "invocation.json", meta)


STYLE = """
:root{color-scheme:light dark}body{font:15px/1.55 system-ui,sans-serif;max-width:1240px;margin:2rem auto;padding:0 1.2rem}a{color:#2676c6}h1,h2,h3{line-height:1.2}table{border-collapse:collapse;width:100%}th,td{padding:.55rem;text-align:left;border-bottom:1px solid #8885;vertical-align:top}th{position:sticky;top:0;background:Canvas}pre{overflow:auto;padding:1rem;background:color-mix(in srgb,CanvasText 5%,Canvas);border:1px solid #8885;border-radius:6px;white-space:pre-wrap;overflow-wrap:anywhere}details{margin:.6rem 0;border:1px solid #8885;border-radius:6px;padding:.6rem}summary{cursor:pointer;font-weight:600}code{overflow-wrap:anywhere}.passed{color:#16803c}.failed{color:#d34a40}.skipped{color:#a07816}.muted{opacity:.75}.badge{font-weight:700}input,select{padding:.5rem;margin:.3rem}nav{margin:1rem 0}.scroll{overflow:auto}td:first-child{overflow-wrap:anywhere}footer{margin:2rem 0;color:GrayText}
"""


def html_page(title: str, body: str) -> str:
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>\n")


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return default


def file_panel(path: Path, *, opened=False) -> str:
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    content = escape(text) if text else "<em>(empty)</em>"
    href = quote(path.parent.name) + "/" + quote(path.name)
    return (f"<details{' open' if opened else ''}><summary>{escape(path.name)}</summary>"
            f"<a href='{href}'>Open raw file</a><pre>{content}</pre></details>")


def render(base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    run = {k: os.getenv(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")}
    run_url = (f"https://github.com/{run['GITHUB_REPOSITORY']}/actions/runs/{run['GITHUB_RUN_ID']}"
               if run["GITHUB_REPOSITORY"] and run["GITHUB_RUN_ID"] else "")
    provenance = (f"<p>Commit: <code>{escape(run['GITHUB_SHA'])}</code> · "
                  f"Run: <a href='{escape(run_url, quote=True)}'>{escape(run['GITHUB_RUN_ID'])}</a> "
                  f"(attempt {escape(run['GITHUB_RUN_ATTEMPT'])})</p>" if run_url else "<p>Local E2E run</p>")
    rows = []
    counts: dict[str, int] = {}
    for folder in sorted((base / "cases").glob("*")):
        if not folder.is_dir():
            continue
        data = read_json(folder / "test.json", {})
        node = data.get("nodeid", folder.name)
        status = data.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
        parts = ["<nav><a href='../../index.html'>← All scenarios</a></nav>", f"<h1>{escape(node)}</h1>", provenance,
                 f"<p>pytest: <strong class='{escape(status)}'>{escape(status.upper())}</strong> · "
                 f"{data.get('duration', 0):.3f}s</p>"]
        expected = data.get("expected", {})
        if expected:
            parts.append(f"<p>Expected CLI exit: <b>{escape(str(expected.get('exit', '—')))}</b> · "
                         f"expected application status: <b>{escape(str(expected.get('status', '—')))}</b></p>")
        for phase in data.get("phases", {}).values():
            if phase.get("detail"):
                parts.append(f"<details open><summary>pytest diagnostic</summary><pre>{escape(phase['detail'])}</pre></details>")
        invocations = sorted(folder.glob("invocation-*"))
        summaries = []
        for inv in invocations:
            meta = read_json(inv / "invocation.json", {})
            summary = f"exit {meta.get('exit_code', '—')} / {meta.get('cli_status') or 'no report'}"
            summaries.append(summary)
            parts.append(f"<h2>{escape(inv.name)} · {escape(summary)}</h2>")
            if meta.get("error"):
                parts.append(f"<p>{escape(meta['error'])}</p>")
            for name in ("command.txt", "config.yaml", "registry.yaml", "environment.json", "stdout.txt", "stderr.txt", "report.json", "summary.json"):
                parts.append(file_panel(inv / name, opened=name in {"config.yaml", "registry.yaml", "stdout.txt"}))
            if not (inv / "report.json").exists():
                parts.append("<p class='muted'>No JSON report was produced (e.g. validation rejection or CLI list command).</p>")
        if not invocations:
            parts.append("<p>No CLI invocation captured; see pytest outcome above.</p>")
        (folder / "index.html").write_text(html_page(node, "".join(parts)), encoding="utf-8")
        title = node.rsplit("::", 1)[-1]
        rows.append(f"<tr data-status='{escape(status, quote=True)}'><td><a href='cases/{quote(folder.name)}/index.html'>"
                    f"{escape(title)}</a></td><td class='badge {escape(status)}'>{escape(status.upper())}</td>"
                    f"<td>{escape(' · '.join(summaries) or '—')}</td><td>{data.get('duration', 0):.3f}s</td></tr>")
    count_text = " · ".join(f"{n} {name}" for name, n in sorted(counts.items())) or "No scenarios captured"
    links = "<a href='e2e-results.xml'>JUnit XML</a>" if (base / "e2e-results.xml").exists() else ""
    body = ("<h1>DWH Compare · E2E evidence</h1>" + provenance +
            "<p>Actual CLI input and output from synthetic PostgreSQL fixtures. pytest PASS and application FAIL are different: expected differences are valid tests. Passwords are redacted.</p>"
            f"<h2>{len(rows)} scenarios · {escape(count_text)}</h2><nav>{links}</nav>"
            "<label>Find scenario <input id='search' placeholder='ignore, grouped, date…'></label>"
            "<label>pytest status <select id='status'><option value=''>All</option><option>passed</option><option>failed</option><option>skipped</option><option>unknown</option></select></label>"
            "<div class='scroll'><table><thead><tr><th>Scenario</th><th>pytest</th><th>Actual CLI result(s)</th><th>Duration</th></tr></thead><tbody>" + "".join(rows) +
            "</tbody></table></div><script>const q=document.getElementById('search'),s=document.getElementById('status');function filter(){for(const r of document.querySelectorAll('tbody tr'))r.hidden=!r.textContent.toLowerCase().includes(q.value.toLowerCase())||!!s.value&&r.dataset.status!==s.value;}q.addEventListener('input',filter);s.addEventListener('change',filter);</script>"
            "<footer>Generated from actual test subprocesses. No credentials or production data intended.</footer>")
    (base / "index.html").write_text(html_page("DWH Compare E2E results", body), encoding="utf-8")
    (base / ".nojekyll").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    render(parser.parse_args().directory)
