"""Provisional acceptance of an installed build that is not in SUPPORTED_RELEASES."""
import pytest
from tests.support.encrypted import Engine
from tests.support.proof import installed_build
from tests.support.schemas import account_case
from wechat_bridge.core.config import read_private_json, write_private_json
from wechat_bridge.core.errors import BridgeError

UNKNOWN_BUILD, UNKNOWN_VERSION = "280001", "4.3.0"


def baseline_case(tmp_path):
    """A synthetic account whose last successful open ran under a listed build."""
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    open_adapter(cfg, build="270102")
    return cfg


def source(cfg, relative):
    return cfg.account_root / "db_storage" / relative


def edit_recorded(cfg, change):
    path = cfg.state_dir / "adapter-schemas.json"
    recorded = read_private_json(path)
    change(recorded)
    write_private_json(path, recorded)


def test_unlisted_build_with_matching_schema_is_accepted_and_marked(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import ADAPTER_VERSION, open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    adapter = open_adapter(cfg)
    assert (adapter.build, adapter.wechat_version) == (UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert adapter.version == ADAPTER_VERSION + "+provisional"
    assert adapter.parse_status == "ok"
    assert adapter.public_dict()["adapter_version"].endswith("+provisional")


def test_unlisted_build_without_recorded_schema_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


@pytest.mark.parametrize("value", [{"version": 2, "schemas": []}, {"version": 1, "schemas": "x"},
                                   {"version": 1, "schemas": [{"relative_path": 1}]}, {"version": 1, "schemas": []}])
def test_malformed_recorded_schema_is_refused(tmp_path, monkeypatch, value):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    write_private_json(cfg.state_dir / "adapter-schemas.json", value)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_added_known_column_is_refused_for_unlisted_build(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN alias TEXT")
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_unknown_column_is_refused_for_unlisted_build(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN mystery TEXT")
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def _set_type(recorded):
    table = next(t for s in recorded["schemas"] if s["relative_path"] == "contact/contact.db"
                 for t in s["tables"] if t["name"] == "contact")
    table["columns"] = [[n, "BLOB" if n == "nick_name" else ty] for n, ty in table["columns"]]


def _set_primary_key(recorded):
    table = next(t for s in recorded["schemas"] if s["relative_path"] == "session/session.db"
                 for t in s["tables"] if t["name"] == "SessionTable")
    table["primary_key"] = ["type"]


@pytest.mark.parametrize("change", [_set_type, _set_primary_key])
def test_shape_differing_from_recorded_schema_is_refused(tmp_path, monkeypatch, change):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    edit_recorded(cfg, change)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_schema_change_after_first_acceptance_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert open_adapter(cfg).build == UNKNOWN_BUILD
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN alias TEXT")
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


@pytest.mark.parametrize("version,build", [("5.0.0", UNKNOWN_BUILD), ("3.8.7", UNKNOWN_BUILD), ("4.3", UNKNOWN_BUILD),
                                           ("4.3.0 ", UNKNOWN_BUILD), ("4.3.0-beta", UNKNOWN_BUILD), (UNKNOWN_VERSION, "28a001"),
                                           (UNKNOWN_VERSION, ""), (UNKNOWN_VERSION, " 280001")])
def test_malformed_or_other_major_versions_are_refused(tmp_path, monkeypatch, version, build):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, build, version)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_unlisted_build_without_keys_never_asks_for_setup(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    (cfg.state_dir / "keys.json").unlink()
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_explicit_unlisted_build_stays_refused_with_a_baseline(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg, build=UNKNOWN_BUILD)


def test_listed_build_with_wrong_version_stays_refused_with_a_baseline(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, "270135", "4.2.0")
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_partial_schema_is_refused_even_when_recorded(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN mystery TEXT")
    assert open_adapter(cfg, build="270102").parse_status == "partial"
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_transient_failure_on_unlisted_build_keeps_its_code(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)

    def changed(_config):
        raise BridgeError("source_changed")
    monkeypatch.setattr(wechat_4_1, "discover", changed)
    with pytest.raises(BridgeError, match="source_changed"):
        wechat_4_1.open_adapter(cfg)


def test_key_coverage_gap_on_unlisted_build_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    from types import SimpleNamespace
    monkeypatch.setattr(wechat_4_1, "verify_keys", lambda *a, **k: SimpleNamespace(ready=False, databases=()))
    with pytest.raises(BridgeError, match="unsupported_build"):
        wechat_4_1.open_adapter(cfg)


def test_new_shard_without_key_on_unlisted_build_is_skipped_for_the_tools(tmp_path, monkeypatch):
    # The other shards stay readable; the skipped one is counted so status can name the gap.
    from tests.support.schemas import SCHEMAS
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "message/message_2.db")) as writer:
        writer.run(SCHEMAS["message/message_1.db"])
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)  # Callers outside the MCP tools still need every key.
    with open_adapter(cfg, skip_unreadable_shards=True) as adapter:
        assert adapter.build == UNKNOWN_BUILD and adapter.unreadable_shard_count == 1
        assert "message/message_2.db" not in adapter._dbs


def drop_key(cfg, relative):
    path = cfg.state_dir / "keys.json"
    manifest = read_private_json(path)
    manifest["entries"] = [e for e in manifest["entries"] if e["relative_path"] != relative]
    write_private_json(path, manifest)


def test_added_table_in_required_database_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("CREATE TABLE contact_v2(id INTEGER PRIMARY KEY, username TEXT)")
    assert open_adapter(cfg, build="270102").build == "270102"
    cfg2 = baseline_case(tmp_path / "other")
    write_private_json(cfg.state_dir / "adapter-schemas.json", read_private_json(cfg2.state_dir / "adapter-schemas.json"))
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_added_table_after_provisional_acceptance_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert open_adapter(cfg).build == UNKNOWN_BUILD
    with Engine(source(cfg, "message/message_0.db")) as writer:
        writer.run("CREATE TABLE MsgArchive(local_id INTEGER PRIMARY KEY, message_content TEXT)")
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_refused_open_leaves_recorded_schema_unchanged(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    path = cfg.state_dir / "adapter-schemas.json"
    before = path.read_bytes()
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN alias TEXT")
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)
    assert path.read_bytes() == before


def test_consecutive_provisional_opens_are_accepted(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert open_adapter(cfg).build == UNKNOWN_BUILD
    assert open_adapter(cfg).build == UNKNOWN_BUILD


@pytest.mark.parametrize("version,build", [(UNKNOWN_VERSION, "２８０００１"), (UNKNOWN_VERSION, "280001\n"),
                                           ("4.３.0", UNKNOWN_BUILD), ("4.3.0\n", UNKNOWN_BUILD)])
def test_unicode_digits_and_newlines_are_refused(tmp_path, monkeypatch, version, build):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, build, version)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_oversized_recorded_schema_is_refused(tmp_path, monkeypatch):
    import os
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    path = cfg.state_dir / "adapter-schemas.json"
    path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write('{"version": 1, "schemas": [], "pad": "' + "x" * (8 * 1024 * 1024) + '"}')
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def test_group_readable_recorded_schema_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    (cfg.state_dir / "adapter-schemas.json").chmod(0o640)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    with pytest.raises(BridgeError, match="unsupported_build"):
        open_adapter(cfg)


def _reason(cfg, monkeypatch, tmp_path, build=UNKNOWN_BUILD, version=UNKNOWN_VERSION):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    installed_build(monkeypatch, tmp_path, build, version)
    with pytest.raises(BridgeError, match="unsupported_build") as caught:
        open_adapter(cfg)
    return caught.value.reason


def test_reason_invalid_version(tmp_path, monkeypatch):
    assert _reason(baseline_case(tmp_path), monkeypatch, tmp_path, version="5.0.0") == "invalid_version"


def test_reason_no_baseline(tmp_path, monkeypatch):
    assert _reason(account_case(tmp_path), monkeypatch, tmp_path) == "no_baseline"


def test_reason_invalid_baseline(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    write_private_json(cfg.state_dir / "adapter-schemas.json", {"version": 1, "schemas": "x"})
    assert _reason(cfg, monkeypatch, tmp_path) == "invalid_baseline"


def test_reason_state_permissions(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    (cfg.state_dir / "adapter-schemas.json").chmod(0o640)
    assert _reason(cfg, monkeypatch, tmp_path) == "state_permissions"


def test_reason_missing_key(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    (cfg.state_dir / "keys.json").unlink()
    assert _reason(cfg, monkeypatch, tmp_path) == "missing_key"


def test_reason_key_coverage_incomplete(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    drop_key(cfg, "session/session.db")
    assert _reason(cfg, monkeypatch, tmp_path) == "key_coverage_incomplete"
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    with pytest.raises(BridgeError, match="unsupported_build") as caught:
        open_adapter(cfg, skip_unreadable_shards=True)  # A core database still blocks.
    assert caught.value.reason == "key_coverage_incomplete"


@pytest.mark.parametrize("sql", ["ALTER TABLE contact ADD COLUMN alias TEXT", "ALTER TABLE contact ADD COLUMN mystery TEXT"])
def test_reason_schema_changed(tmp_path, monkeypatch, sql):
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run(sql)
    assert _reason(cfg, monkeypatch, tmp_path) == "schema_changed"


def test_reason_new_table(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("CREATE TABLE contact_v2(id INTEGER PRIMARY KEY, username TEXT)")
    assert _reason(cfg, monkeypatch, tmp_path) == "new_table"


def test_listed_build_refusals_carry_no_reason(tmp_path, monkeypatch):
    assert _reason(baseline_case(tmp_path), monkeypatch, tmp_path, build="270135", version="4.2.0") is None


def test_reason_is_allow_listed_and_public():
    assert BridgeError("unsupported_build", reason="no_baseline").public_dict() == {"error": "unsupported_build", "reason": "no_baseline"}
    assert BridgeError("unsupported_build").public_dict() == {"error": "unsupported_build"}
    with pytest.raises(ValueError):
        BridgeError("unsupported_build", reason="message_0.db")


def test_status_reports_the_refusal_reason(tmp_path, monkeypatch):
    from wechat_bridge.mcp import service

    def refused(_cfg):
        raise BridgeError("unsupported_build", reason="schema_changed")
    monkeypatch.setattr(service, "_open_adapter", refused)
    status = service.ToolService(account_case(tmp_path)).status()
    assert (status["source_error"], status["source_error_reason"]) == ("unsupported_build", "schema_changed")


def test_status_without_reason_reports_none(tmp_path, monkeypatch):
    from wechat_bridge.mcp import service

    def changed(_cfg):
        raise BridgeError("source_changed")
    monkeypatch.setattr(service, "_open_adapter", changed)
    status = service.ToolService(account_case(tmp_path), sleep=lambda _: None).status()
    assert (status["source_error"], status["source_error_reason"]) == ("source_changed", None)


def test_live_status_reports_the_adapter_version(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import ADAPTER_VERSION, open_adapter
    from wechat_bridge.search.live import LiveRepository
    cfg = baseline_case(tmp_path)
    assert LiveRepository(cfg, adapter_factory=lambda c: open_adapter(c, build="270102")).source_status()["adapter_version"] == ADAPTER_VERSION
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert LiveRepository(cfg).source_status()["adapter_version"] == ADAPTER_VERSION + "+provisional"


def test_a_partial_open_leaves_the_recorded_baseline_alone(tmp_path, monkeypatch):
    from tests.support.schemas import SCHEMAS
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    before = (cfg.state_dir / "adapter-schemas.json").read_bytes()
    drop_key(cfg, "message/message_1.db")
    with open_adapter(cfg, build="270102", skip_unreadable_shards=True) as adapter:
        assert adapter.unreadable_shard_count == 1
    assert (cfg.state_dir / "adapter-schemas.json").read_bytes() == before


RED_TIPS = "CREATE TABLE SessionRedTipsTable(id INTEGER PRIMARY KEY, username TEXT, tips BLOB)"


def recorded_tables(cfg, relative):
    record = read_private_json(cfg.state_dir / "adapter-schemas.json")
    return {t["name"] for s in record["schemas"] if s["relative_path"] == relative for t in s["tables"]}


def add_red_tips(cfg, relative="session/session.db"):
    with Engine(source(cfg, relative)) as writer:
        writer.run(RED_TIPS)


def test_a_new_table_the_bridge_never_reads_in_session_db_is_ignored_and_reported_at_every_open(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    recorded = []
    for _ in range(2):
        adapter = open_adapter(cfg)
        assert adapter.build == UNKNOWN_BUILD and adapter.ignored_new_tables == {"session/session.db": 1}
        # Kept out of the saved record, so versions without this rule still refuse the table.
        assert "SessionRedTipsTable" not in recorded_tables(cfg, "session/session.db")
        assert "SessionTable" in recorded_tables(cfg, "session/session.db")
        recorded.append((cfg.state_dir / "adapter-schemas.json").read_bytes())
    assert recorded[0] == recorded[1]


@pytest.mark.parametrize("relative", ["contact/contact.db", "hardlink/hardlink.db", "message/message_resource.db",
                                      "message/message_0.db"])
def test_the_same_table_in_another_database_is_still_refused(tmp_path, monkeypatch, relative):
    cfg = baseline_case(tmp_path)
    before = (cfg.state_dir / "adapter-schemas.json").read_bytes()
    add_red_tips(cfg, relative)
    assert _reason(cfg, monkeypatch, tmp_path) == "new_table"
    assert (cfg.state_dir / "adapter-schemas.json").read_bytes() == before


@pytest.mark.parametrize("relative,sql", [
    ("message/message_0.db", "CREATE TABLE ChatLog(id INTEGER PRIMARY KEY, body TEXT)"),
    ("message/message_resource.db", "CREATE TABLE ResourceLog(id INTEGER PRIMARY KEY, body TEXT)"),
    ("session/session.db", "CREATE TABLE MsgArchive(local_id INTEGER PRIMARY KEY, message_content TEXT)"),
    ("session/session.db", "CREATE TABLE Msg_0123456789abcdef0123456789abcdef(local_id INTEGER PRIMARY KEY)"),
    ("session/session.db", "CREATE TABLE ChatMsg(local_id INTEGER PRIMARY KEY, body TEXT)"),
    ("session/session.db", "CREATE TABLE MessageTable(local_id INTEGER PRIMARY KEY, body TEXT)"),
    ("session/session.db", "CREATE TABLE ChatMessages(local_id INTEGER PRIMARY KEY, body TEXT)"),
    ("session/session.db", "CREATE TABLE SessionTable2(username TEXT PRIMARY KEY)"),
    ("session/session.db", "CREATE TABLE SessionTable_v2(username TEXT PRIMARY KEY)"),
    ("contact/contact.db", "CREATE TABLE contact_v2(id INTEGER PRIMARY KEY, username TEXT)"),
    ("contact/contact.db", "CREATE TABLE contact_label(id INTEGER PRIMARY KEY, name TEXT)"),
    ("hardlink/hardlink.db", "CREATE TABLE file_hardlink_info_v5(md5 TEXT PRIMARY KEY)"),
])
def test_a_new_table_that_could_hold_read_data_is_still_refused(tmp_path, monkeypatch, relative, sql):
    cfg = baseline_case(tmp_path)
    before = (cfg.state_dir / "adapter-schemas.json").read_bytes()
    with Engine(source(cfg, relative)) as writer:
        writer.run(sql)
    assert _reason(cfg, monkeypatch, tmp_path) == "new_table"
    assert (cfg.state_dir / "adapter-schemas.json").read_bytes() == before


def test_an_ignored_table_does_not_hide_another_new_table(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg)
    with Engine(source(cfg, "message/message_0.db")) as writer:
        writer.run("CREATE TABLE ChatLog(id INTEGER PRIMARY KEY, body TEXT)")
    assert _reason(cfg, monkeypatch, tmp_path) == "new_table"


def test_an_ignored_table_does_not_hide_a_changed_interpreted_table(tmp_path, monkeypatch):
    cfg = baseline_case(tmp_path)
    before = (cfg.state_dir / "adapter-schemas.json").read_bytes()
    add_red_tips(cfg)
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("ALTER TABLE contact ADD COLUMN alias TEXT")
    assert _reason(cfg, monkeypatch, tmp_path) == "schema_changed"
    assert (cfg.state_dir / "adapter-schemas.json").read_bytes() == before


def test_an_ignored_table_does_not_replace_a_missing_baseline(tmp_path, monkeypatch):
    cfg = account_case(tmp_path)
    add_red_tips(cfg)
    assert _reason(cfg, monkeypatch, tmp_path) == "no_baseline"


def test_a_listed_build_reports_no_ignored_table_and_records_every_table(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg)
    assert open_adapter(cfg, build="270102").ignored_new_tables == {}
    assert "SessionRedTipsTable" in recorded_tables(cfg, "session/session.db")


def test_a_table_recorded_by_a_listed_build_is_no_longer_reported(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg)
    open_adapter(cfg, build="270102")
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert open_adapter(cfg).ignored_new_tables == {}


def test_status_reports_the_ignored_tables(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import ToolService
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    status = ToolService(cfg).status()
    assert status["source_error"] is None and status["ignored_new_tables"] == {}
    add_red_tips(cfg)
    status = ToolService(cfg).status()
    assert status["source_error"] is None and status["ready_for_local_queries"] is True
    assert status["adapter_version"].endswith("+provisional")
    assert status["ignored_new_tables"] == {"session/session.db": 1}
    assert "SessionRedTipsTable" not in repr(status)


def test_status_reports_no_ignored_tables_when_the_source_is_refused(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import ToolService
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg, "contact/contact.db")
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    status = ToolService(cfg).status()
    assert (status["source_error"], status["source_error_reason"]) == ("unsupported_build", "new_table")
    assert status["ignored_new_tables"] == {}


def test_a_chat_missing_from_session_table_shows_as_unmapped_in_status(tmp_path, monkeypatch):
    # The documented residual risk: if sessions moved to an ignored table, a new one-to-one chat maps to no
    # conversation. The build is not refused; status counts the table in coverage.unmapped_message_tables.
    import hashlib
    from tests.support.schemas import TABLE
    from wechat_bridge.mcp.service import ToolService
    cfg = baseline_case(tmp_path)
    add_red_tips(cfg)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    assert ToolService(cfg).status()["coverage"]["unmapped_message_tables"] == 0
    table = "Msg_" + hashlib.md5(b"fictional-carol").hexdigest()
    with Engine(source(cfg, "message/message_0.db")) as writer:
        create = writer.run(f"SELECT sql FROM sqlite_master WHERE name='{TABLE}'")[0]["sql"]
        writer.run(create.replace(TABLE, table, 1))
    status = ToolService(cfg).status()
    assert status["source_error"] is None and status["ignored_new_tables"] == {"session/session.db": 1}
    assert status["coverage"]["unmapped_message_tables"] == 1


@pytest.mark.parametrize("version, expected", [("1.0+provisional", True), ("1.0", False)])
def test_tool_results_carry_provisional_only_on_the_provisional_path(monkeypatch, version, expected):
    from types import SimpleNamespace
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.mcp import server, service
    monkeypatch.setattr(wechat_4_1, "open_adapter", lambda config, **kw: SimpleNamespace(version=version))
    # The live layer reports the adapter that serves each call (on_call): one it opened, then the same one kept.
    kept = service._open_adapter(None)
    for _ in range(2):
        reply = server._invoke(lambda: (service._count_unreadable(kept), {"items": []})[1])
        assert ("provisional" in reply.structured_content) is expected
        assert reply.structured_content.get("provisional", True) is True
