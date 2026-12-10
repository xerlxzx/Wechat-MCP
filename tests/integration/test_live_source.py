"""Source layer for live reads: the call budget, busy databases and state files written only on change."""
import os

import pytest

from tests.integration.test_reader import source_case
from tests.support.encrypted import KEY
from tests.support.schemas import account_case
from wechat_bridge.core import budget
from wechat_bridge.core.errors import BridgeError

SLOW = "WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT sum(x) FROM n"


def test_call_deadline_raises_call_timeout_and_statement_deadline_stays_query_timeout(tmp_path):
    from wechat_bridge.source.reader import open_source
    _, writer, cfg, db = source_case(tmp_path); writer.close()
    with open_source(db, KEY, config=cfg) as reader:
        with budget.call_budget(0.05), reader.transaction() as tx:
            with pytest.raises(BridgeError, match="call_timeout"):
                tx.query(SLOW)
        reader.query_timeout = 0.05
        with budget.call_budget(30), reader.transaction() as tx:
            with pytest.raises(BridgeError, match="query_timeout"):
                tx.query(SLOW)


def test_a_spent_budget_refuses_the_next_statement_before_it_runs(tmp_path, monkeypatch):
    from wechat_bridge.source.reader import open_source
    _, writer, cfg, db = source_case(tmp_path); writer.close()
    with open_source(db, KEY, config=cfg) as reader, reader.transaction() as tx:
        with budget.call_budget(1):
            clock = budget.now() + 2
            monkeypatch.setattr(budget, "now", lambda: clock)
            with pytest.raises(BridgeError, match="call_timeout"):
                tx.query("SELECT 1 AS one")
            assert budget.soft_expired() and budget.remaining() < 0
            with pytest.raises(BridgeError, match="call_timeout"):
                budget.check()


def test_budgets_nest_and_end_with_their_block():
    assert budget.deadline() is None and budget.remaining() == float("inf") and not budget.soft_expired()
    with budget.call_budget(10):
        outer = budget.deadline()
        with budget.call_budget(60):
            assert budget.deadline() == outer
        with budget.call_budget(1):
            assert budget.deadline() < outer
        assert budget.deadline() == outer
    assert budget.deadline() is None


@pytest.mark.parametrize("code", ["source_busy", "query_timeout"])
def test_a_locked_database_verifies_as_busy_not_unreadable(tmp_path, monkeypatch, code):
    from tests.integration.test_key_coverage import case
    from wechat_bridge.source import keys
    cfg, inventory, manifest = case(tmp_path)

    def locked(*args, **kwargs):
        raise BridgeError(code)
    monkeypatch.setattr(keys, "open_source", locked)
    assert set(keys.verify_keys(inventory, manifest, cfg).statuses()) == {"busy"}


def test_call_timeout_is_never_hidden_as_a_key_status(tmp_path, monkeypatch):
    from tests.integration.test_key_coverage import case
    from wechat_bridge.source import keys
    cfg, inventory, manifest = case(tmp_path)

    def spent(*args, **kwargs):
        raise BridgeError("call_timeout")
    monkeypatch.setattr(keys, "open_source", spent)
    with pytest.raises(BridgeError, match="call_timeout"):
        keys.verify_keys(inventory, manifest, cfg)


@pytest.mark.parametrize("build", ["270102", None])
def test_open_reports_a_busy_required_database_as_source_busy(tmp_path, monkeypatch, build):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import keys
    cfg = account_case(tmp_path)
    wechat_4_1.open_adapter(cfg, build="270102").close()
    real = keys.open_source

    def contact_locked(db, *args, **kwargs):
        if db.relative_path == "contact/contact.db":
            raise BridgeError("source_busy")
        return real(db, *args, **kwargs)
    monkeypatch.setattr(keys, "open_source", contact_locked)
    with pytest.raises(BridgeError, match="source_busy"):
        wechat_4_1.open_adapter(cfg, build=build)


def test_open_on_a_provisional_build_passes_source_busy_through(tmp_path, monkeypatch):
    import plistlib
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import keys
    cfg = account_case(tmp_path)
    wechat_4_1.open_adapter(cfg, build="270102").close()
    plist = tmp_path / "Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleVersion": "279999", "CFBundleShortVersionString": "4.3.0"}))
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", plist)

    def locked(*args, **kwargs):
        raise BridgeError("source_busy")
    monkeypatch.setattr(keys, "open_source", locked)
    with pytest.raises(BridgeError) as raised:
        wechat_4_1.open_adapter(cfg)
    assert raised.value.code == "source_busy" and raised.value.reason is None


def test_repeated_opens_leave_inventory_and_schema_records_untouched(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    open_adapter(cfg, build="270102").close()
    paths = [cfg.state_dir / "inventory.json", cfg.state_dir / "adapter-schemas.json"]
    before = [os.stat(p) for p in paths]
    for _ in range(2):
        open_adapter(cfg, build="270102").close()
    after = [os.stat(p) for p in paths]
    assert [(s.st_ino, s.st_mtime_ns) for s in before] == [(s.st_ino, s.st_mtime_ns) for s in after]


def test_a_changed_source_still_updates_the_inventory(tmp_path):
    from wechat_bridge.core.config import read_private_json
    from wechat_bridge.source.discovery import discover
    from tests.support.encrypted import create_database
    cfg = account_case(tmp_path)
    create_database(cfg.account_root / "db_storage/message/message_7.db", wal=False).close()
    discover(cfg)
    assert "message/message_7.db" in read_private_json(cfg.state_dir / "inventory.json")["databases"]


def test_an_unreadable_schema_record_is_replaced(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.core.config import read_private_json
    cfg = account_case(tmp_path)
    path = cfg.state_dir / "adapter-schemas.json"
    open_adapter(cfg, build="270102").close()
    path.write_text("not json"); path.chmod(0o600)
    open_adapter(cfg, build="270102").close()
    assert read_private_json(path)["version"] == 1
