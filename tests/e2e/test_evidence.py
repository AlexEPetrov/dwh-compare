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


def test_fixture_and_expectations_render(tmp_path):
    folder = tmp_path / 'cases' / 'fixture'
    cfg = tmp_path / 'config.yaml'
    cfg.write_text('password: ${E2E_SOURCE_PASSWORD}\n')
    full = tmp_path / 'report.json'
    env = {'E2E_SOURCE_PASSWORD': 'secret-123'}
    snapshot = {'scope': 'Full before filters', 'row_limit': 200, 'tables': [{
        'schema': 'demo', 'table': 'no_pk', 'enabled': True,
        'source': {'exists': True, 'columns': [{'name': 'amount', 'type': 'numeric', 'not_null': False, 'default': None}],
                   'constraints': [], 'ddl': 'CREATE TABLE demo.no_pk (amount numeric);',
                   'row_count': 3, 'rows': [['10.00'], [None], ['<script>secret-123</script>']], 'truncated': False},
        'target': {'exists': False},
    }]}
    expected = {'exit': 1, 'status': 'FAIL', 'result': {'matched': 2, 'ignored_columns': ['rid'], 'column_diff_counts': {'amount': 1}}}
    def invoke():
        full.write_text('{"status":"FAIL","results":[{"matched":1,"ignored_columns":["rid"],"column_diff_counts":{}}]}')
        return subprocess.CompletedProcess([], 1, 'RESULT: FAIL', '')
    token = evidence.CURRENT_CASE.set(folder)
    try:
        evidence.capture_cli(env, ['run', '-c', cfg, '--json-out', full], invoke, fixture=lambda: snapshot, expected=expected)
    finally:
        evidence.CURRENT_CASE.reset(token)
    evidence.render(tmp_path)
    inv = folder / 'invocation-01'
    data = evidence.read_json(inv / 'fixture-data.json', {})
    assert data['tables'][0]['source']['rows'][:2] == [['10.00'], [None]]
    assert 'secret-123' not in (inv / 'fixture-data.json').read_text()
    page = (folder / 'index.html').read_text()
    for value in ('SOURCE', 'TARGET', '10.00', '<em>NULL</em>', 'Table does not exist', 'CREATE TABLE',
                  'Expected vs Actual', 'results[0].matched', 'MISMATCH', 'NOT AVAILABLE', 'MATCH',
                  'invocation-01/fixture-data.json', 'invocation-01/expected.json', '&lt;script&gt;', '../../fixtures/source.sql'):
        assert value in page
    assert 'secret-123' not in page
    assert (tmp_path / 'fixtures/source.sql').is_file()


def test_validation_and_sample_count_expectations():
    rows = evidence.expectation_rows({'exit': 2, 'error': 'bad config', 'no_report': True}, {},
                                    {'exit_code': 2, 'summary_exists': False}, '', 'bad config: invalid YAML')
    assert len(rows) == 4 and all(r[-1] == 'MATCH' for r in rows)
    rows = evidence.expectation_rows({'sample_counts': {'values_differ': 1}},
                                    {'results': [{'samples': [{'status': 'values_differ'}, {'status': 'missing_in_source'}]}]}, {}, '', '')
    assert rows[0][-1] == 'MISMATCH'


@pytest.mark.parametrize('html_secret', ['safe report', 'test-secret-123', 'a&amp;b-secret'])
def test_named_view_and_html_evidence(tmp_path, html_secret):
    folder = tmp_path / 'cases' / 'named-view'
    html = tmp_path / 'report.html'
    env = {'E2E_SOURCE_PASSWORD': 'test-secret-123', 'E2E_TARGET_PASSWORD': 'a&b-secret',
           'E2E_TARGET_SCHEMA': 'demo_target'}
    source = {'exists': True, 'kind': 'VIEW', 'columns': [{'name': 'v', 'type': 'integer',
              'not_null': False, 'default': None}], 'constraints': [],
              'ddl': 'CREATE VIEW demo.old_view AS SELECT 1 AS v;', 'row_count': 1,
              'rows': [['1']], 'truncated': False}
    target = {**source, 'ddl': 'CREATE VIEW demo_target.new_view AS SELECT 2 AS v;', 'rows': [['2']]}
    fixture = {'scope': 'synthetic', 'row_limit': 200, 'tables': [{'schema': 'demo', 'table': 'old_view',
               'target_schema': 'demo_target', 'target_table': 'new_view', 'enabled': True,
               'source': source, 'target': target}]}
    content = '<!doctype html><p>' + html_secret + '</p>'

    def invoke():
        html.write_text(content, encoding='utf-8')
        return subprocess.CompletedProcess([], 1, 'RESULT: FAIL', '')

    token = evidence.CURRENT_CASE.set(folder)
    try:
        evidence.capture_cli(env, ['run', '--html-out', html], invoke, fixture=lambda: fixture)
    finally:
        evidence.CURRENT_CASE.reset(token)
    evidence.render(tmp_path)
    inv = folder / 'invocation-01'
    page = (folder / 'index.html').read_text()
    assert 'demo.old_view → demo_target.new_view' in page
    assert 'CREATE VIEW demo_target.new_view AS SELECT 2 AS v;' in page
    assert (tmp_path / 'fixtures/same_database.sql').is_file()
    if html_secret != 'safe report':
        assert not (inv / 'comparison-report.html').exists()
        assert 'HTML withheld' in page
        assert 'test-secret-123' not in page
    else:
        assert (inv / 'comparison-report.html').read_text() == content
        assert 'invocation-01/comparison-report.html' in page


def test_shared_snapshot_and_multiple_results_expectations():
    expected = {'shared_snapshot': True, 'results': [{'matched': 4}, {'values_differ': 1}]}
    actual = {'shared_snapshot': True, 'results': [{'matched': 4, 'extra': 1}, {'values_differ': 1}]}
    rows = evidence.expectation_rows(expected, actual, {}, '', '')
    assert len(rows) == 3 and all(r[-1] == 'MATCH' for r in rows)
    actual['shared_snapshot'] = False
    assert any(r[0] == 'shared_snapshot' and r[-1] == 'MISMATCH'
               for r in evidence.expectation_rows(expected, actual, {}, '', ''))


def test_materialized_view_unpopulated_is_not_empty(tmp_path):
    common = {'exists': True, 'kind': 'MATERIALIZED VIEW', 'columns': [
        {'name': 'nk', 'type': 'integer', 'not_null': False, 'default': None}],
        'constraints': [], 'rows': [], 'truncated': False}
    snapshot = {'scope': 'Synthetic MATVIEW states', 'tables': [{
        'schema': 'demo', 'table': 'mv_empty', 'target_table': 'mv_unpopulated',
        'enabled': True,
        'source': {**common, 'populated': True, 'row_count': 0,
                   'ddl': 'CREATE MATERIALIZED VIEW demo.mv_empty AS SELECT 1 AS nk WHERE false;'},
        'target': {**common, 'populated': False, 'row_count': None,
                   'ddl': 'CREATE MATERIALIZED VIEW demo.mv_unpopulated AS SELECT 1 AS nk WITH NO DATA;'},
    }]}
    evidence.write_json(tmp_path / 'fixture-data.json', snapshot)
    panel = evidence.fixture_panel(tmp_path)
    assert panel.count('0 of 0 rows shown') == 1
    assert 'not populated (WITH NO DATA)' in panel
    assert '0 of None rows shown' not in panel
    assert 'CREATE MATERIALIZED VIEW demo.mv_unpopulated' in panel
