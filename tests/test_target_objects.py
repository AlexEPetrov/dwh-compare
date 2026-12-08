"""Registry mappings and report compatibility without a database."""
from datetime import datetime, timezone

import pytest

from dwh_compare.html_report import render_html
from dwh_compare.models import Registry, RunReport, TableEntry, TableResult


@pytest.mark.parametrize(('overrides', 'expected'), [
    ({}, ('mart', 'orders')),
    ({'target_schema': 'test'}, ('test', 'orders')),
    ({'target_table': 'orders_new'}, ('mart', 'orders_new')),
    ({'target_schema': 'New Schema', 'target_table': 'Order View'}, ('New Schema', 'Order View')),
])
def test_target_inheritance_and_policy(overrides, expected):
    entry = TableEntry(schema='mart', table='orders', keys=['nk'], date_column='d',
                       where='active', ignore_columns=['id'], mode='unique_key', **overrides)
    target = entry.for_target()
    assert (target.schema_name, target.table) == expected
    assert entry.full_name == 'mart.orders'
    assert entry.target_full_name == '.'.join(expected)
    assert target.target_schema is target.target_table is None
    for name in ('keys', 'date_column', 'where', 'ignore_columns', 'mode'):
        assert getattr(target, name) == getattr(entry, name)
    if not overrides:
        assert entry.display_name == entry.full_name
    else:
        assert entry.display_name == f'{entry.full_name} → {entry.target_full_name}'


@pytest.mark.parametrize('field', ['target_schema', 'target_table'])
@pytest.mark.parametrize('value', ['', '   '])
def test_blank_override_is_not_inheritance(field, value):
    with pytest.raises(ValueError, match=field):
        TableEntry(schema='mart', table='orders', **{field: value})


def test_registry_pairs_and_selection():
    a = TableEntry(schema='mart', table='orders', target_table='old')
    b = TableEntry(schema='mart', table='orders', target_table='new', label='regression')
    registry = Registry(tables=[a, b])
    assert registry.enabled_tables(only=['mart.orders']) == [a, b]
    assert registry.enabled_tables(only=['regression']) == [b]
    assert registry.enabled_tables(only=[a.display_name]) == [a]
    assert registry.enabled_tables(schemas=['mart']) == [a, b]
    with pytest.raises(ValueError, match='Duplicate'):
        Registry(tables=[a, a.model_copy(update={'label': 'duplicate'})])
    with pytest.raises(ValueError, match='Duplicate'):
        Registry(tables=[TableEntry(schema='mart', table='orders'),
                         TableEntry(schema='mart', table='orders', target_schema='mart', target_table='orders')])


def test_report_names_escaped_and_old_report_accepted():
    old = RunReport(started_at=datetime.now(timezone.utc), results=[TableResult(table='legacy', status='ok')])
    old_json = old.model_dump(mode='json')
    old_json.pop('shared_snapshot')
    old_json['results'][0].pop('source_object')
    old_json['results'][0].pop('target_object')
    assert RunReport.model_validate(old_json).shared_snapshot is None
    old.shared_snapshot = True
    old.results[0].source_object = 'mart.v_old'
    old.results[0].target_object = 'mart.<img src=x>'
    html = render_html(old)
    assert 'SOURCE: mart.v_old' in html
    assert 'TARGET: mart.&lt;img src=x&gt;' in html
    assert '<img src=x>' not in html
    assert 'share one read-only database snapshot' in html
    assert RunReport.model_validate_json(old.model_dump_json()).results[0].target_object == 'mart.<img src=x>'
