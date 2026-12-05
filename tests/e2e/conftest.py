"""Record pytest outcomes (including setup failures) separately from CLI results."""
import os

import pytest

from . import evidence


@pytest.fixture(autouse=True)
def capture_case(request):
    base = evidence.root()
    if base is None or request.node.get_closest_marker("e2e") is None:
        yield
        return
    folder = evidence.case_dir(base, request.node.nodeid)
    folder.mkdir(parents=True, exist_ok=True)
    token = evidence.CURRENT_CASE.set(folder)
    try:
        yield
    finally:
        evidence.CURRENT_CASE.reset(token)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    base = evidence.root()
    if base is None or item.get_closest_marker("e2e") is None:
        return
    path = evidence.case_dir(base, item.nodeid) / "test.json"
    data = evidence.read_json(path, {"nodeid": item.nodeid, "phases": {}})
    params = getattr(getattr(item, "callspec", None), "params", {})
    case = params.get("case", {})
    if isinstance(case, dict):
        data["expected"] = {k: case[k] for k in ("exit", "status") if k in case}
    detail = evidence.redact(report.longreprtext, os.environ) if not report.passed else ""
    data["phases"][report.when] = {"outcome": report.outcome, "duration": report.duration, "detail": detail}
    phases = data["phases"]
    results = {p["outcome"] for p in phases.values()}
    data["status"] = ("failed" if "failed" in results else "skipped" if "skipped" in results
                      else "passed" if phases.get("call", {}).get("outcome") == "passed" else "unknown")
    data["duration"] = sum(p["duration"] for p in phases.values())
    evidence.write_json(path, data)
