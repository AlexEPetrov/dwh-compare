from dwh_compare.diff import pick_date_column, resolve_key_and_payload
from dwh_compare.models import AppConfig, TableEntry
import pytest


def test_ignored_pk_dropped_from_keys():
    entry = TableEntry(schema="s", table="t")
    keys, payload = resolve_key_and_payload(
        ["rid", "order_nk", "amount", "created_at"],
        entry,
        global_ignore=["rid", "created_at"],
        key_columns=["rid"],
    )
    assert keys == []  # rid ignored ⇒ no match key
    assert payload == ["amount", "order_nk"]


def test_natural_key_kept():
    entry = TableEntry(schema="s", table="t")
    keys, payload = resolve_key_and_payload(
        ["rid", "order_nk", "amount"],
        entry,
        global_ignore=["rid"],
        key_columns=["order_nk"],
    )
    assert keys == ["order_nk"]
    assert payload == ["amount"]



def test_pick_date_auto():
    entry = TableEntry(schema="s", table="t", auto_date_column=True)
    assert pick_date_column(entry, ["id", "created_at", "amount"]) == "created_at"


def test_single_server_config():
    cfg = AppConfig.model_validate(
        {
            "server": {"host": "db", "user": "u", "password": "p", "port": 5432},
            "source_database": "prod",
            "target_database": "test",
        }
    )
    assert cfg.source_db.database == "prod"


def test_partial_composite_key_is_rejected():
    with pytest.raises(ValueError, match="intersects ignore"):
        resolve_key_and_payload(["rid", "nk", "amount"], TableEntry(schema="s", table="t"), ["rid"], ["rid", "nk"])


def test_explicit_ignored_key_rejected_and_include_restores():
    with pytest.raises(ValueError, match="intersects ignore"):
        resolve_key_and_payload(["id", "amount"], TableEntry(schema="s", table="t", keys=["id"]), ["id"], ["id"])
    entry = TableEntry(schema="s", table="t", keys=["id"], include_columns=["id"])
    assert resolve_key_and_payload(["id", "amount"], entry, ["id"], ["id"]) == (["id"], ["amount"])


def test_date_explicit_by_default_and_auto_ambiguity():
    assert pick_date_column(TableEntry(schema="s", table="t"), ["created_at"]) is None
    with pytest.raises(ValueError, match="Ambiguous"):
        pick_date_column(TableEntry(schema="s", table="t", auto_date_column=True), ["created_at", "updated_at"])


def test_no_payload_or_key_rejected():
    with pytest.raises(ValueError, match="No comparable"):
        resolve_key_and_payload(["rid"], TableEntry(schema="s", table="t"), ["rid"], ["rid"])
