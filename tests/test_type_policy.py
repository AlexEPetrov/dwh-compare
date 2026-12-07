from dwh_compare.type_policy import describe_types, scalar_base, supported_type


def rows(offset=0, labels=None, constraints=None):
    def row(oid, name, kind, schema='adm', **kwargs):
        return dict(oid=oid + offset, schema=schema, name=name, kind=kind, **kwargs)
    return [
        row(1, 'numeric', 'b', 'pg_catalog'),
        row(2, 'ent_types', 'e', labels=labels or ['sum', 'avg']),
        row(3, 'amount', 'd', child_oid=1 + offset, typmod=-1, not_null=False,
            constraints=constraints or [], collation=None),
        row(4, '_ent_types', 'a', child_oid=2 + offset),
        row(5, '_amount', 'a', child_oid=3 + offset),
        row(6, 'point', 'b', 'pg_catalog'),
        row(7, 'bad', 'd', child_oid=6 + offset, typmod=-1, not_null=False,
            constraints=[], collation=None),
        row(8, 'numeric', 'b'),  # same name, untrusted namespace
        row(9, 'nested_amount', 'd', child_oid=3 + offset, typmod=-1, not_null=False,
            constraints=[], collation=None),
    ]


def test_supported_categories_and_recursive_domains():
    types = describe_types(rows())
    assert all(supported_type(types[i]) for i in (1, 2, 3, 4, 5, 9))
    assert not any(supported_type(types[i]) for i in (6, 7, 8))
    assert scalar_base(types[9]) == types[1]
    assert scalar_base(types[5]) == types[5]


def test_metadata_ignores_oids_but_not_enum_order_or_domain_constraints():
    source = describe_types(rows())
    target = describe_types(rows(100))
    assert all(source[i] == target[i + 100] for i in source)
    changed = describe_types(rows(labels=['avg', 'sum'], constraints=[{'definition': 'CHECK (VALUE > 0)'}]))
    assert source[2] != changed[2] and source[4] != changed[4]
    assert source[3] != changed[3] and source[5] != changed[5] and source[9] != changed[9]


def test_unsupported_column_detection_is_symmetric_and_exact():
    from dwh_compare.diff import ColumnSpec, unsupported_columns
    point = ColumnSpec('point', 'pg_catalog', 'point', 'point', True,
                       type_definition={'kind': 'b', 'schema': 'pg_catalog', 'name': 'point'})
    text = ColumnSpec('text', 'pg_catalog', 'text', 'text', True,
                      type_definition={'kind': 'b', 'schema': 'pg_catalog', 'name': 'text'})
    source = {'Shape': point, 'shape': text, 'only_source': point}
    target = {'Shape': text, 'shape': text, 'only_target': point}
    assert unsupported_columns(source, target, set(), set()) == {
        'Shape': 'Unsupported type for Shape: source=point; column skipped',
        'only_source': 'Unsupported type for only_source: source=point; column skipped',
        'only_target': 'Unsupported type for only_target: target=point; column skipped',
    }
    assert not unsupported_columns(source, target, {'shape', 'only_source', 'only_target'}, set())
    assert set(unsupported_columns(source, target, {'shape', 'only_source', 'only_target'}, {'Shape'})) == {'Shape'}


def test_warning_visible_in_console_and_both_json_reports(tmp_path, capsys):
    from datetime import datetime, timezone
    import json
    from dwh_compare.models import RunReport, TableResult
    from dwh_compare.report import print_report, write_json, write_json_summary
    warning = 'Unsupported type for shape: source=point; column skipped'
    report = RunReport(started_at=datetime.now(timezone.utc), results=[TableResult(
        table='mart.orders', status='ok', schema_status='pass', data_status='pass',
        skipped_columns=['shape'], warnings=[warning], compared_columns=['amount'])])
    print_report(report)
    output = capsys.readouterr().out
    assert 'WARNING mart.orders:' in output and 'RESULT: PASS' in output
    for writer in (write_json, write_json_summary):
        path = tmp_path / 'report.json'
        writer(report, path)
        payload = json.loads(path.read_text())
        assert payload['status'] == 'PASS'
        assert payload['results'][0]['skipped_columns'] == ['shape']
        assert payload['results'][0]['warnings'] == [warning]
