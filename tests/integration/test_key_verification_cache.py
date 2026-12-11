"""The live layer verifies each database key once per file state, not on every call."""
import os

import pytest

from tests.integration.test_live_repository import live_case
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.source import keys


@pytest.fixture
def opens(monkeypatch):
    """Count the key checks that verify_keys makes (one open_source call each)."""
    calls = []
    real = keys.open_source

    def counted(db, *args, **kwargs):
        calls.append(db.relative_path)
        return real(db, *args, **kwargs)
    monkeypatch.setattr(keys, "open_source", counted)
    return calls


def test_a_second_call_does_no_verification(tmp_path, monkeypatch, opens):
    _, repository = live_case(tmp_path, monkeypatch)
    opens.clear()  # The fixture's own key publication is not a live call.
    repository.list_contacts()
    first = len(opens)
    assert first > 0 and len(repository._verified) == first
    repository.list_contacts()
    repository.list_conversations()
    assert len(opens) == first


def test_a_changed_file_is_verified_again(tmp_path, monkeypatch, opens):
    cfg, repository = live_case(tmp_path, monkeypatch)
    repository.list_contacts()
    opens.clear()
    path = cfg.account_root / "db_storage/contact/contact.db"
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
    repository.list_contacts()
    assert opens == []  # A data write leaves the kept adapter current: nothing is opened or verified.
    repository.close()
    repository.list_contacts()
    assert opens == ["contact/contact.db"]  # The next open verifies only the changed file.


def test_a_key_failure_clears_the_cache(tmp_path, monkeypatch, opens):
    from wechat_bridge.search.live import LiveRepository
    _, repository = live_case(tmp_path, monkeypatch)
    opens.clear()  # The fixture's own key publication is not a live call.
    repository.list_contacts()
    first = len(opens)
    real = LiveRepository._people

    def fail_once(self, adapter):
        monkeypatch.setattr(LiveRepository, "_people", real)
        raise BridgeError("key_or_format_mismatch")
    monkeypatch.setattr(LiveRepository, "_people", fail_once)
    with pytest.raises(BridgeError):
        repository.list_conversations()
    assert len(repository._verified) == 0
    opens.clear()
    repository.list_conversations()
    assert len(opens) == first


def test_a_failed_check_drops_the_entry_of_that_file(tmp_path, monkeypatch):
    from dataclasses import replace
    from wechat_bridge.source.discovery import discover
    cfg, _ = live_case(tmp_path, monkeypatch)
    inventory = discover(cfg)
    manifest = keys.load_manifest(cfg.state_dir / "keys.json")
    cache = keys.VerificationCache()
    with keys.use_verification_cache(cache):
        assert keys.verify_keys(inventory, manifest, cfg).ready
        size = len(cache)
        wrong = keys.KeyManifest(tuple(replace(e, raw_key=bytes(32)) if e.relative_path == "contact/contact.db" else e
                                       for e in manifest.entries))
        coverage = keys.verify_keys(inventory, wrong, cfg)
    assert not coverage.ready
    assert len(cache) == size - 1 and all(k[0] != "contact/contact.db" for k in cache._entries)


def test_the_cache_is_bounded():
    cache = keys.VerificationCache(limit=2)
    entry = keys.KeyEntry("account", "a.db", "id", "00" * 16, b"k" * 32)
    for name in ("a.db", "b.db", "c.db"):
        cache.put((name, "salt", 1, 2, 3), entry)
    assert len(cache) == 2 and ("a.db", "salt", 1, 2, 3) not in cache._entries
