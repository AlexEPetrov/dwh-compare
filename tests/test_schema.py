from dwh_compare.diff import ColumnSpec, schema_diffs


def test_schema_checks_columns_types_nullable_and_pk():
    integer = ColumnSpec("integer", "pg_catalog", "int4", "integer", False)
    nullable = ColumnSpec("integer", "pg_catalog", "int4", "integer", True)
    numeric = ColumnSpec("numeric", "pg_catalog", "numeric", "numeric(12,2)", True)
    different_scale = ColumnSpec("numeric", "pg_catalog", "numeric", "numeric(12,3)", True)
    src = {"id": integer, "amount": numeric, "deleted": integer, "nk": integer}
    tgt = {"id": integer, "amount": different_scale, "extra": integer, "nk": nullable}
    diffs = schema_diffs(src, tgt, {"id"}, ["id"], ["nk"])
    assert {(x.kind, x.column) for x in diffs} == {
        ("missing_in_target", "deleted"), ("missing_in_source", "extra"),
        ("column_definition", "amount"), ("column_definition", "nk"), ("primary_key", None),
    }


def test_column_order_irrelevant_but_case_exact():
    col = ColumnSpec("text", "pg_catalog", "text", "text", True)
    assert not schema_diffs({"a": col, "b": col}, {"b": col, "a": col}, set(), [], [])
    assert len(schema_diffs({"a": col}, {"A": col}, set(), [], [])) == 2
