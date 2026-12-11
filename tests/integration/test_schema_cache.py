"""Schema inspection runs once per database file and schema version, not on every adapter open."""
from types import SimpleNamespace

import pytest

from tests.integration.test_live_repository import factory, live_case, write
from wechat_bridge.adapters import schema as schema_module
from wechat_bridge.adapters.schema import SchemaCache, SchemaDescriptor


@pytest.fixture
def inspections(monkeypatch):
    """Count inspect_tables calls by database path, on a fresh cache."""
    calls = []
    real = schema_module.inspect_tables

    def counted(tx, db, version):
        calls.append(db.relative_path)
        return real(tx, db, version)
    monkeypatch.setattr(schema_module, "inspect_tables", counted)
    monkeypatch.setattr(schema_module, "SCHEMA_CACHE", SchemaCache())
    return calls


def test_an_unchanged_file_reuses_its_schema(tmp_path, monkeypatch, inspections):
    cfg, repository = live_case(tmp_path, monkeypatch)
    factory(cfg).close()
    first = list(inspections)
    assert "contact/contact.db" in first and any(p.startswith("message/message_") for p in first)
    inspections.clear()
    with factory(cfg) as adapter:
        assert adapter.bind_text_index() == "available"
    assert inspections == ["message/message_fts.db"]  # Not inspected by the first open.
    inspections.clear()
    with factory(cfg) as adapter:
        assert adapter.bind_text_index() == "available"
    assert inspections == []
    repository.list_contacts()
    repository.search_messages("hello")
    assert inspections == []


def test_a_data_write_does_not_inspect_again(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    factory(cfg).close()
    inspections.clear()
    write(cfg, "session/session.db", "UPDATE SessionTable SET username=username")
    with factory(cfg) as adapter:
        assert adapter.schema_versions["session/session.db"] is not None
    assert inspections == []


def test_a_changed_file_is_inspected_again(tmp_path, monkeypatch, inspections):
    cfg, _ = live_case(tmp_path, monkeypatch)
    factory(cfg).close()
    inspections.clear()
    write(cfg, "session/session.db", "CREATE TABLE bridge_test_extra(id INTEGER PRIMARY KEY)")
    with factory(cfg) as adapter:
        assert adapter._schemas["session/session.db"].table("bridge_test_extra") is not None
    assert inspections == ["session/session.db"]
    inspections.clear()
    factory(cfg).close()
    assert inspections == []


def test_the_cache_is_bounded_and_keyed_on_file_and_version():
    cache = SchemaCache(limit=2)

    def db(path, inode=1, salt="00"):
        return SimpleNamespace(database_id="db-" + path, relative_path=path, salt_hex=salt, file_identity=(1, inode))

    def descriptor(path, version):
        return SchemaDescriptor("db-" + path, path, (), "f", "t", version)
    for path in ("a.db", "b.db", "c.db"):
        cache.put(db(path), descriptor(path, 7))
    assert len(cache) == 2 and cache.get(db("a.db"), 7) is None  # least recently used first out
    assert cache.get(db("b.db"), 7).schema_version == 7
    assert cache.get(db("b.db"), 8) is None  # a schema change
    assert cache.get(db("b.db", inode=2), 7) is None  # a replaced file
    assert cache.get(db("b.db", salt="01"), 7) is None  # a new incarnation
