"""Schema inspection runs once per database file state, not on every adapter open."""
import pytest

from tests.integration.test_live_repository import factory, live_case, write
from wechat_bridge.adapters import schema as schema_module
from wechat_bridge.adapters import wechat_4_1
from wechat_bridge.adapters.schema import SchemaCache


@pytest.fixture
def inspections(monkeypatch):
    """Count inspect_schema calls by database path, on a fresh cache."""
    calls = []
    real = wechat_4_1.inspect_schema

    def counted(reader):
        calls.append(reader.db.relative_path)
        return real(reader)
    monkeypatch.setattr(wechat_4_1, "inspect_schema", counted)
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


def test_the_cache_is_bounded_and_skips_unreadable_files(tmp_path):
    from types import SimpleNamespace
    cache = SchemaCache(limit=2)
    db = SimpleNamespace(database_id="db", salt_hex="00")
    assert cache.signature(db, tmp_path / "missing.db") is None
    assert schema_module.cached_schema(db, tmp_path / "missing.db", lambda: "inspected", cache) == "inspected"
    assert len(cache) == 0
    for name in ("a.db", "b.db", "c.db"):
        (tmp_path / name).write_bytes(b"x")
        assert schema_module.cached_schema(db, tmp_path / name, lambda: name, cache) == name
    assert len(cache) == 2
    assert schema_module.cached_schema(db, tmp_path / "a.db", lambda: "again", cache) == "again"
    (tmp_path / "b.db-wal").write_bytes(b"w")
    assert schema_module.cached_schema(db, tmp_path / "b.db", lambda: "after wal", cache) == "after wal"
