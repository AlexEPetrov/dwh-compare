"""Exercise evidence generation without PostgreSQL or the application."""
from pathlib import Path
import subprocess

import pytest

from . import evidence


def test_capture_and_render_actual_files(tmp_path):
    folder = evidence.case_dir(tmp_path, 'test_cli.py::test_case[<script>]')
    cfg, reg = tmp_path / 'config.yaml', tmp_path / 'registry.yaml'
    full = tmp_path / 'report.json'
    cfg.write_text('password: ${E2E_SOURCE_PASSWORD}\n', encoding='utf-8')
    reg.write_text('tables: [', encoding='utf-8')
    env = {'E2E_SOURCE_PASSWORD': 'secret-123', 'E2E_SCHEMA': 'synthetic'}
    args = ['run', '-c', cfg, '-r', reg, '--json-out', full]
    def invoke():
        full.write_text('{"status":"FAIL"}', encoding='utf-8')
        return subprocess.CompletedProcess([], 1, '<script>secret-123</script>', 'warning')
    token = evidence.CURRENT_CASE.set(folder)
    try:
        for _ in range(2):
            assert evidence.capture_cli(env, args, invoke).returncode == 1
    finally:
        evidence.CURRENT_CASE.reset(token)
    evidence.write_json(folder / 'test.json', {'nodeid': 'test_case[<script>]', 'status': 'passed', 'duration': 1})
    evidence.render(tmp_path)
    assert len(list(folder.glob('invocation-*'))) == 2
    inv = folder / 'invocation-01'
    assert (inv / 'config.yaml').read_text() == cfg.read_text()
    assert (inv / 'registry.yaml').read_text() == 'tables: ['
    assert evidence.read_json(inv / 'invocation.json', {}) == {'exit_code': 1, 'cli_status': 'FAIL'}
    assert 'secret-123' not in (inv / 'stdout.txt').read_text()
    page = (folder / 'index.html').read_text()
    assert 'exit 1 / FAIL' in page and '&lt;script&gt;' in page
    assert '<script>secret-123' not in page
    assert 'invocation-01/registry.yaml' in page
    assert folder.name in (tmp_path / 'index.html').read_text()


def test_capture_disabled_and_timeout(tmp_path):
    assert evidence.capture_cli({}, [], lambda: 7) == 7
    folder = tmp_path / 'case'
    token = evidence.CURRENT_CASE.set(folder)
    try:
        def invoke():
            raise subprocess.TimeoutExpired(['test'], 2, output=b'partial')
        with pytest.raises(subprocess.TimeoutExpired):
            evidence.capture_cli({}, ['run'], invoke)
    finally:
        evidence.CURRENT_CASE.reset(token)
    assert (folder / 'invocation-01/stdout.txt').read_text() == 'partial'
    assert 'timed out' in evidence.read_json(folder / 'invocation-01/invocation.json', {})['error']


def test_literal_passwords_redacted():
    assert 'literal-secret' not in evidence.redact('password: literal-secret', {})
    assert 'dsn-secret' not in evidence.redact('password=dsn-secret', {})
    assert 'fallback-secret' not in evidence.redact('password: ${VAR:-fallback-secret}', {})
