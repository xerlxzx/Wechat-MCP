"""A new process reuses the schemas that adapter-schemas.json saved, only for the same file and schema version.

Synthetic data only. A fresh SCHEMA_CACHE stands for a new process.
"""
import os
import shutil

import pytest

from tests.integration.test_live_repository import factory, live_case, write
from tests.integration.test_schema_cache import inspections  # noqa: F401 (fixture)
from tests.support.encrypted import Engine
from wechat_bridge.adapters import schema as schema_module
from wechat_bridge.adapters import wechat_4_1
from wechat_bridge.adapters.schema import SchemaCache
from wechat_bridge.core.config import read_private_json, write_private_json


def new_process(monkeypatch):
    monkeypatch.setattr(schema_module, "SCHEMA_CACHE", SchemaCache())


def saved_path(cfg):
    return cfg.state_dir / "adapter-schemas.json"


def opened_schemas(cfg):
    with factory(cfg) as adapter:
        return dict(adapter._schemas)


def inspected_schemas(cfg, monkeypatch):
    """The schemas that a process without any saved or cached schema reads."""
    with monkeypatch.context() as patch:
        patch.setattr(schema_module, "SCHEMA_CACHE", SchemaCache())
        patch.setattr(wechat_4_1._SavedSchemas, "__call__", lambda self, db, version, digest: None)
        with factory(cfg) as adapter:
            return {p: s.tables for p, s in adapter._schemas.items()}


def test_a_new_process_reuses_the_saved_schemas_and_writes_nothing(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    first = opened_schemas(cfg)
    assert inspections
    inspections.clear()
    new_process(monkeypatch)
    records, real = [], wechat_4_1._record_schemas
    monkeypatch.setattr(wechat_4_1, "_record_schemas", lambda config, value: (records.append(1), real(config, value)))
    before = os.stat(saved_path(cfg)).st_mtime_ns
    assert opened_schemas(cfg) == first
    assert inspections == [] and records == [] and os.stat(saved_path(cfg)).st_mtime_ns == before


def test_a_changed_schema_is_inspected_and_saved_again(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened_schemas(cfg)
    inspections.clear()
    new_process(monkeypatch)
    write(cfg, "session/session.db", "CREATE TABLE bridge_test_extra(id INTEGER PRIMARY KEY)")
    assert opened_schemas(cfg)["session/session.db"].table("bridge_test_extra") is not None
    assert inspections == ["session/session.db"]
    inspections.clear()
    new_process(monkeypatch)
    opened_schemas(cfg)
    assert inspections == []


def test_a_replaced_file_is_inspected_again(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened_schemas(cfg)
    inspections.clear()
    new_process(monkeypatch)
    path = cfg.account_root / "db_storage" / "contact/contact.db"
    copy = path.with_name("contact.copy")
    shutil.copy2(path, copy)
    os.replace(copy, path)  # the same bytes and salt under a new inode
    opened_schemas(cfg)
    assert inspections == ["contact/contact.db"]


def rewrite(cfg, change):
    value = read_private_json(saved_path(cfg))
    change(value)
    write_private_json(saved_path(cfg), value)


def strip_keys(value):
    for item in value["schemas"]:
        for key in ("salt_hex", "file_identity", "schema_version", "schema_digest", "inspection"):
            del item[key]


def contact_entry(value):
    return next(item for item in value["schemas"] if item["relative_path"] == "contact/contact.db")


def rename_column(value):
    table = contact_entry(value)["tables"][0]
    table["columns"][0][0] = "renamed"  # the fingerprint no longer matches


def bad_version_type(value):
    contact_entry(value)["schema_version"] = str(contact_entry(value)["schema_version"])


DAMAGE = {
    "not_json": None,
    "v0.3.0_format": strip_keys,
    "tampered_tables": rename_column,
    "other_inspection": lambda value: [item.update(inspection=0) for item in value["schemas"]],
    "other_adapter": lambda value: value.update(adapter_version="other"),
    "version_as_text": bad_version_type,
    "tables_not_a_list": lambda value: contact_entry(value).update(tables={"a": 1}),
    "columns_malformed": lambda value: contact_entry(value)["tables"][0].update(columns=[["a"]]),
}
EVERY = {"not_json", "v0.3.0_format", "other_inspection", "other_adapter"}


@pytest.mark.parametrize("damage", sorted(DAMAGE))
def test_a_damaged_or_older_saved_file_falls_back_to_inspection(tmp_path, monkeypatch, inspections, damage):
    cfg, _ = live_case(tmp_path, monkeypatch)
    expected = inspected_schemas(cfg, monkeypatch)
    opened_schemas(cfg)
    if DAMAGE[damage] is None:
        saved_path(cfg).write_text("{")
    else:
        rewrite(cfg, DAMAGE[damage])
    inspections.clear()
    new_process(monkeypatch)
    with factory(cfg) as adapter:
        assert {p: s.tables for p, s in adapter._schemas.items()} == expected
    required = set(expected)
    assert set(inspections) == (required if damage in EVERY else {"contact/contact.db"})
    inspections.clear()
    new_process(monkeypatch)
    opened_schemas(cfg)
    assert inspections == []  # the open saved a valid file again


def test_the_baseline_reader_of_earlier_versions_reads_the_new_file(tmp_path, monkeypatch, inspections):
    """Provisional builds compare against this file (_recorded_signature); the added keys must not disturb it."""
    cfg, _ = live_case(tmp_path, monkeypatch)
    schemas = opened_schemas(cfg)
    value = read_private_json(saved_path(cfg))
    assert {"salt_hex", "file_identity", "schema_version", "schema_digest", "inspection"} <= set(value["schemas"][0])
    assert wechat_4_1._recorded_signature(cfg) == wechat_4_1._schema_signature([s.private_dict() for s in schemas.values()])


def test_a_new_table_in_the_same_process_is_inspected_without_reading_the_file(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened_schemas(cfg)
    loads, real = [], wechat_4_1._SavedSchemas._load
    monkeypatch.setattr(wechat_4_1._SavedSchemas, "_load", lambda self: (loads.append(1), real(self))[1])
    inspections.clear()
    with Engine(cfg.account_root / "db_storage" / "session/session.db") as writer:
        writer.run("CREATE TABLE bridge_test_extra(id INTEGER PRIMARY KEY)")
    opened_schemas(cfg)
    assert inspections == ["session/session.db"] and loads == []


def test_the_parsed_saved_file_is_freed_before_the_record_is_written(tmp_path, monkeypatch, inspections):
    import gc
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened_schemas(cfg)
    new_process(monkeypatch)
    write(cfg, "session/session.db", "CREATE TABLE bridge_test_extra(id INTEGER PRIMARY KEY)")
    alive, real = [], wechat_4_1._record_schemas

    def record(config, value):
        gc.collect()
        alive.extend(o for o in gc.get_objects() if isinstance(o, wechat_4_1._SavedSchemas) and o._found is not None)
        return real(config, value)
    monkeypatch.setattr(wechat_4_1, "_record_schemas", record)
    opened_schemas(cfg)
    # The parsed file holds every saved descriptor: it must not be in memory while the record reads the file again.
    assert alive == []


def test_tables_created_out_of_name_order_give_the_same_digest_on_the_next_start(tmp_path, monkeypatch, inspections):
    """schema_digest reads in rowid order and inspect_tables in name order: both must hash to the same value."""
    cfg, _ = live_case(tmp_path, monkeypatch)
    with Engine(cfg.account_root / "db_storage" / "session" / "session.db") as writer:
        for name in ("zz_last", "\u804a\u5929_cjk", "AA_upper", "aa_lower", "m_middle"):
            writer.run(f'CREATE TABLE "{name}"(id INTEGER PRIMARY KEY)')
    opened_schemas(cfg)
    new_process(monkeypatch)
    inspections.clear()
    assert opened_schemas(cfg)["session/session.db"].table("\u804a\u5929_cjk") is not None
    assert inspections == []


def test_another_schema_at_the_same_schema_version_is_inspected_again(tmp_path, monkeypatch, inspections):
    """schema_version can repeat for another schema on the same file (a lost -wal, then a later change)."""
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened_schemas(cfg)
    with Engine(cfg.account_root / "db_storage" / "session" / "session.db") as writer:
        version = writer.run("PRAGMA schema_version")[0]["schema_version"]
        writer.run("CREATE TABLE bridge_test_other(id INTEGER PRIMARY KEY)")
        writer.run(f"PRAGMA schema_version={version}")
    new_process(monkeypatch)
    inspections.clear()
    assert opened_schemas(cfg)["session/session.db"].table("bridge_test_other") is not None
    assert inspections == ["session/session.db"]
