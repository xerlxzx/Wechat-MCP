"""A master secret derives per-salt keys in the CLI only; it never leaves private state.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import replace
import json
import stat

import pytest

from tests.support.encrypted import create_database
from wechat_bridge.core.config import create_config, write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.source.discovery import discover
from wechat_bridge.source import keys as k

PASSPHRASE = b"synthetic shared passphrase"
PATHS = ("contact/contact.db", "session/session.db", "message/message_resource.db",
         "hardlink/hardlink.db", "message/message_0.db")


def account(tmp_path, passphrase=PASSPHRASE):
    root = tmp_path / "account"
    for relative in PATHS:
        create_database(root / "db_storage" / relative, wal=False, passphrase=passphrase).close()
    return create_config(tmp_path / "state", root)


def rebuild(cfg, relative, passphrase=PASSPHRASE):
    """Replace one database with a new file: same path, new salt."""
    target = cfg.account_root / "db_storage" / relative
    new = target.with_suffix(".new")
    create_database(new, wal=False, passphrase=passphrase).close()
    new.replace(target)


def published_keys(cfg):
    """What an earlier capture left in keys.json: one derived key per database."""
    inventory = discover(cfg)
    manifest = k.KeyManifest(tuple(k.derive_entry(db, PASSPHRASE) for db in inventory.databases))
    k.publish_verified_manifest(manifest, k.verify_keys(inventory, manifest, cfg), cfg)
    return k.load_manifest(cfg.state_dir / "keys.json")


def account_id(cfg):
    return discover(cfg).databases[0].account_id


def test_rebuilt_database_with_new_salt_is_opened_from_the_master_secret(tmp_path):
    cfg = account(tmp_path)
    manifest = published_keys(cfg)
    rebuild(cfg, "contact/contact.db")
    inventory = discover(cfg)
    stale = k.verify_keys(inventory, manifest, cfg)
    assert not stale.ready and "replaced" in stale.statuses()
    manifest, coverage = k.verify_with_master_secrets(inventory, manifest, stale, {account_id(cfg): PASSPHRASE}, cfg)
    assert coverage.ready and set(coverage.statuses()) == {"verified"}
    k.publish_verified_manifest(manifest, coverage, cfg)
    assert k.verify_keys(discover(cfg), k.load_manifest(cfg.state_dir / "keys.json"), cfg).ready


def test_new_shard_is_opened_but_a_rotated_passphrase_is_not(tmp_path):
    cfg = account(tmp_path)
    manifest = published_keys(cfg)
    create_database(cfg.account_root / "db_storage/message/message_1.db", wal=False, passphrase=PASSPHRASE).close()
    rebuild(cfg, "session/session.db", passphrase=b"another synthetic passphrase")
    inventory = discover(cfg)
    stale = k.verify_keys(inventory, manifest, cfg)
    manifest, coverage = k.verify_with_master_secrets(inventory, manifest, stale, {account_id(cfg): PASSPHRASE}, cfg)
    by_path = {db.relative_path: item.status for db, item in zip(inventory.databases, coverage.databases)}
    assert by_path["message/message_1.db"] == "verified"
    assert by_path["session/session.db"] == "key_or_format_mismatch"
    assert not coverage.ready
    k.publish_verified_manifest(manifest, coverage, cfg)
    saved = {e.relative_path for e in k.load_manifest(cfg.state_dir / "keys.json").entries}
    assert "message/message_1.db" in saved


def test_new_optional_database_is_derived_when_required_databases_are_ready(tmp_path):
    cfg = account(tmp_path)
    manifest = published_keys(cfg)
    create_database(cfg.account_root / "db_storage/emoticon/emoticon.db", wal=False, passphrase=PASSPHRASE).close()
    inventory = discover(cfg)
    stale = k.verify_keys(inventory, manifest, cfg)
    assert stale.ready and "missing_key" in stale.statuses()
    _, coverage = k.verify_with_master_secrets(inventory, manifest, stale, {account_id(cfg): PASSPHRASE}, cfg)
    assert set(coverage.statuses()) == {"verified"}


def test_a_key_that_still_verifies_is_never_removed(tmp_path):
    cfg = account(tmp_path)
    manifest = published_keys(cfg)
    before = {e.identity: e.raw_key for e in manifest.entries}
    rebuild(cfg, "session/session.db", passphrase=b"another synthetic passphrase")
    inventory = discover(cfg)
    stale = k.verify_keys(inventory, manifest, cfg)
    manifest, coverage = k.verify_with_master_secrets(inventory, manifest, stale, {account_id(cfg): PASSPHRASE}, cfg)
    k.publish_verified_manifest(manifest, coverage, cfg)
    after = {e.identity: e.raw_key for e in k.load_manifest(cfg.state_dir / "keys.json").entries}
    assert all(after[identity] == key for identity, key in before.items())


def test_another_accounts_secret_derives_nothing(tmp_path):
    cfg = account(tmp_path)
    inventory = discover(cfg)
    coverage = k.verify_keys(inventory, k.KeyManifest(()), cfg)
    manifest, after = k.verify_with_master_secrets(inventory, k.KeyManifest(()), coverage, {"other": PASSPHRASE}, cfg)
    assert after is coverage and manifest.entries == ()


def test_rotated_id_with_the_same_salt_is_not_overridden_by_derivation(tmp_path):
    cfg = account(tmp_path)
    manifest = published_keys(cfg)
    inventory = discover(cfg)
    target = manifest.entries[0]
    manifest = k.KeyManifest(tuple(replace(e, database_id="old-incarnation") if e is target else e
                                   for e in manifest.entries))
    stale = k.verify_keys(inventory, manifest, cfg)
    assert "replaced" in stale.statuses()
    after, coverage = k.verify_with_master_secrets(inventory, manifest, stale, {account_id(cfg): PASSPHRASE}, cfg)
    assert after is manifest and coverage is stale
    assert not coverage.ready


def test_secret_file_is_private_and_round_trips(tmp_path):
    cfg = account(tmp_path)
    k.save_master_secret(cfg, "account-a", PASSPHRASE)
    k.save_master_secret(cfg, "account-b", b"another")
    path = cfg.state_dir / k.MASTER_SECRETS_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert k.load_master_secrets(cfg) == {"account-a": PASSPHRASE, "account-b": b"another"}
    assert k.load_master_secrets(account(tmp_path / "empty")) == {}


@pytest.mark.parametrize("content", [{"version": 2, "secrets": {}}, {"version": 1, "secrets": []},
                                     {"version": 1, "secrets": {"a": "zz"}}, {"version": 1, "secrets": {"a": ""}},
                                     {"version": 1, "secrets": {"a": 7}}, {"version": 1},
                                     {"version": 1, "secrets": {"a": "00" * 257}}])
def test_invalid_secret_file_is_rejected(tmp_path, content):
    cfg = account(tmp_path)
    write_private_json(cfg.state_dir / k.MASTER_SECRETS_FILE, content)
    with pytest.raises(BridgeError, match="^invalid_master_secrets$"):
        k.load_master_secrets(cfg)


def test_saving_replaces_an_invalid_file(tmp_path):
    cfg = account(tmp_path)
    write_private_json(cfg.state_dir / k.MASTER_SECRETS_FILE, {"version": 9})
    k.save_master_secret(cfg, "account-a", PASSPHRASE)
    assert k.load_master_secrets(cfg) == {"account-a": PASSPHRASE}


def test_a_symlinked_secret_file_is_refused(tmp_path):
    cfg = account(tmp_path)
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"version": 1, "secrets": {}}))
    (cfg.state_dir / k.MASTER_SECRETS_FILE).symlink_to(target)
    with pytest.raises(BridgeError, match="^unsafe_state_path$"):
        k.load_master_secrets(cfg)
    with pytest.raises(BridgeError, match="^unsafe_state_path$"):
        k.save_master_secret(cfg, "account-a", PASSPHRASE)


def test_confirmation_needs_two_databases(tmp_path):
    cfg = account(tmp_path)
    inventory = discover(cfg)
    assert k.confirm_master_secret(inventory, [b"wrong", PASSPHRASE], cfg) == (account_id(cfg), PASSPHRASE)
    assert k.confirm_master_secret(inventory, [b"wrong"], cfg) is None
    solo = account(tmp_path / "solo")
    for i, relative in enumerate(PATHS[1:]):  # only one database keeps the shared passphrase
        rebuild(solo, relative, passphrase=b"own passphrase %d" % i)
    assert k.confirm_master_secret(discover(solo), [PASSPHRASE], solo) is None


def test_cli_verify_keys_reopens_a_rebuilt_database(tmp_path, capsys):
    from wechat_bridge.cli import main
    cfg = account(tmp_path)
    published_keys(cfg)
    rebuild(cfg, "message/message_0.db")
    args = ["--state-dir", str(cfg.state_dir), "verify-keys"]
    assert main(args) == 2
    capsys.readouterr()
    k.save_master_secret(cfg, account_id(cfg), PASSPHRASE)
    assert main(args) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["ready"] is True
    assert PASSPHRASE.decode() not in output and PASSPHRASE.hex() not in output


def test_cli_verify_keys_does_not_read_the_secret_when_every_key_verifies(tmp_path, capsys):
    from wechat_bridge.cli import main
    cfg = account(tmp_path)
    published_keys(cfg)
    write_private_json(cfg.state_dir / k.MASTER_SECRETS_FILE, {"version": 9})
    assert main(["--state-dir", str(cfg.state_dir), "verify-keys"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True


def test_cli_verify_keys_reports_an_invalid_secret_file(tmp_path, capsys):
    from wechat_bridge.cli import main
    cfg = account(tmp_path)
    published_keys(cfg)
    rebuild(cfg, "message/message_0.db")
    write_private_json(cfg.state_dir / k.MASTER_SECRETS_FILE, {"version": 9})
    assert main(["--state-dir", str(cfg.state_dir), "verify-keys"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["error"] == "invalid_master_secrets" and output["next_action"] == "stop_and_report"


def test_only_the_cli_and_setup_load_the_secret():
    """The MCP server and the read path never import the secret loader or the derivation."""
    from pathlib import Path
    import wechat_bridge
    package = Path(wechat_bridge.__file__).parent
    users = sorted(str(p.relative_to(package)) for p in package.rglob("*.py")
                   if p.name != "keys.py" and any(name in p.read_text(encoding="utf-8") for name in
                       ("load_master_secrets", "verify_with_master_secrets", "MASTER_SECRETS_FILE")))
    assert users == ["cli.py"]


def setup_case(tmp_path, secrets):
    """A prepared setup whose fake capture returns derived keys plus the given master-secret candidates."""
    from tests.support.setup import FakeBackend
    from wechat_bridge.setup.prepare import prepare_setup
    cfg = account(tmp_path)
    inventory = discover(cfg)
    backend = FakeBackend(tmp_path)
    backend.candidates = {db.relative_path: {"enc_key": k.derive_entry(db, PASSPHRASE).raw_key.hex()}
                          for db in inventory.databases}
    backend.master_secrets = [s.hex() for s in secrets]
    backend.running = False
    return prepare_setup(cfg, inventory, backend=backend), backend


def no_secret_in_plan(plan):
    return not any(PASSPHRASE.hex().encode() in p.read_bytes() or PASSPHRASE in p.read_bytes()
                   for p in plan.directory.rglob("*") if p.is_file() and not p.is_symlink())


def test_capture_stores_a_confirmed_secret_and_leaves_no_copy(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    assert run_capture(plan, backend=backend).status == "verified"
    assert k.load_master_secrets(plan.config) == {account_id(plan.config): PASSPHRASE}
    assert stat.S_IMODE((plan.config.state_dir / k.MASTER_SECRETS_FILE).stat().st_mode) == 0o600
    assert not (plan.directory / "captured.json").exists()
    assert no_secret_in_plan(plan)


def test_partial_capture_stores_the_secret_and_leaves_no_copy(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    backend.candidates.popitem()   # one database has no key: coverage stays partial
    assert run_capture(plan, backend=backend).status == "partial_coverage"
    assert not (plan.directory / "captured.json").exists()
    assert no_secret_in_plan(plan)
    assert list(k.load_master_secrets(plan.config).values()) == [PASSPHRASE]


def test_unconfirmed_candidate_is_dropped(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [b"not a real passphrase"])
    assert run_capture(plan, backend=backend).status == "verified"
    assert k.load_master_secrets(plan.config) == {}
    assert not (plan.config.state_dir / k.MASTER_SECRETS_FILE).exists()


@pytest.mark.parametrize("rows", [["zz"], "00ff", [7], ["00" * 257], [""]])
def test_malformed_candidates_fail_capture_without_storing(tmp_path, rows):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [])
    backend.master_secrets = rows
    assert run_capture(plan, backend=backend).status == "invalid_capture_output"
    assert k.load_master_secrets(plan.config) == {}


def test_secret_is_scrubbed_when_a_later_step_fails(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    backend.master_secrets = [PASSPHRASE.hex(), "zz"]      # one real secret beside a malformed row
    assert run_capture(plan, backend=backend).status == "invalid_capture_output"
    assert no_secret_in_plan(plan)
    assert k.load_master_secrets(plan.config) == {}


def test_secret_is_scrubbed_when_the_capture_step_itself_fails_after_writing(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    write = backend.capture
    def write_then_time_out(p):
        write(p)
        raise BridgeError("capture_timeout")
    backend.capture = write_then_time_out
    assert run_capture(plan, backend=backend).status == "capture_timeout"
    assert no_secret_in_plan(plan)
    assert k.load_master_secrets(plan.config) == {}


def test_secret_is_scrubbed_when_the_source_changed_mid_capture(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    write = backend.capture
    def write_then_rebuild(p):
        write(p)
        rebuild(p.config, "contact/contact.db")
    backend.capture = write_then_rebuild
    assert run_capture(plan, backend=backend).status == "source_changed"
    assert no_secret_in_plan(plan)
    assert k.load_master_secrets(plan.config) == {}


def test_a_killed_helpers_temp_file_is_removed_on_a_failed_capture(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    def die_mid_write(p):
        (p.directory / "captured.new").write_text(PASSPHRASE.hex())
        raise BridgeError("capture_timeout")
    backend.capture = die_mid_write
    assert run_capture(plan, backend=backend).status == "capture_timeout"
    assert not (plan.directory / "captured.new").exists()


def test_setup_run_output_holds_no_secret(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.setup import capture, prepare
    plan, backend = setup_case(tmp_path, [PASSPHRASE])
    real = capture.run_capture
    monkeypatch.setattr(capture, "run_capture", lambda p, **kw: real(p, backend=backend))
    monkeypatch.setattr(prepare, "load_setup", lambda cfg, plan_id: plan)  # the plan names a fake app
    main(["--state-dir", str(plan.config.state_dir), "setup", "run", "--plan-id", plan.plan_id])
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result.get("status") == "verified", result
    assert result["key_copies_removed"] is True
    assert PASSPHRASE.hex() not in output and PASSPHRASE.decode() not in output
