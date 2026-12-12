"""One open per database: the reader that verifies a key is the reader that the adapter reads through."""
import pytest

from tests.integration.test_kept_source import counting, required_paths
from tests.integration.test_live_repository import live_case
from wechat_bridge.adapters import wechat_4_1
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.live import LiveRepository
from wechat_bridge.source import keys


def count_opens(monkeypatch):
    """Every SourceReader opened, by path, through the key check or the adapter."""
    opened = []
    for module in (keys, wechat_4_1):
        real = module.open_source

        def counted(db, *args, real=real, **kwargs):
            reader = real(db, *args, **kwargs)
            opened.append((db.relative_path, reader))
            return reader
        monkeypatch.setattr(module, "open_source", counted)
    return opened


def test_a_first_open_opens_each_required_database_once(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened = count_opens(monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=counting([]))
    kept.list_contacts()
    paths = [path for path, _ in opened]
    required = required_paths(cfg)
    assert {path: paths.count(path) for path in required} == {path: 1 for path in required}
    # The adapter reads through the readers that verified the keys, and no other reader stays open.
    assert {id(r) for r in kept._adapter._readers.values()} == {id(r) for p, r in opened if p in required}
    assert all(not reader.ptr for path, reader in opened if path not in required)
    kept.close()
    assert all(not reader.ptr for _, reader in opened)


def test_the_key_check_keeps_only_readers_of_verified_required_databases(tmp_path, monkeypatch):
    from wechat_bridge.source.discovery import discover
    cfg, _ = live_case(tmp_path, monkeypatch)
    inventory = discover(cfg)
    kept = {}
    coverage = keys.verify_keys(inventory, keys.load_manifest(cfg.state_dir / "keys.json"), cfg, keep=kept)
    try:
        verified = {db.relative_path for db, item in zip(inventory.databases, coverage.databases) if item.status == "verified"}
        assert set(kept) == {db.relative_path for db in inventory.databases if db.required} & verified
        assert kept and all(reader.ptr for reader in kept.values())
    finally:
        for reader in kept.values():
            reader.close()


def test_a_failed_open_closes_the_readers_that_verified_keys(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened = count_opens(monkeypatch)

    def failing(*args, **kwargs):
        raise BridgeError("unsupported_build")
    monkeypatch.setattr(wechat_4_1, "select_adapter", failing)
    with pytest.raises(BridgeError):
        wechat_4_1.open_adapter(cfg, build="270102")
    assert opened and all(not reader.ptr for _, reader in opened)
