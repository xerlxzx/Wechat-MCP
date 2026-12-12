"""verify-keys and a verified setup run record the schema baseline on a listed build, and only there."""
import json
import plistlib

import pytest

from tests.support.schemas import account_case

BASELINE = "adapter-schemas.json"


def installed(tmp_path, monkeypatch, build, version):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import release
    path = tmp_path / "Info.plist"
    path.write_bytes(plistlib.dumps({"CFBundleVersion": build, "CFBundleShortVersionString": version}))
    monkeypatch.setattr(release, "INFO_PLIST", path)
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", path)


def verify(cfg, capsys):
    from wechat_bridge.cli import main
    code = main(["--state-dir", str(cfg.state_dir), "verify-keys"])
    return code, json.loads(capsys.readouterr().out)


def test_verify_keys_on_a_listed_build_records_the_baseline(tmp_path, capsys):
    cfg = account_case(tmp_path)
    assert not (cfg.state_dir / BASELINE).exists()
    code, result = verify(cfg, capsys)
    assert code == 0 and result["ready"] is True
    recorded = json.loads((cfg.state_dir / BASELINE).read_text())
    assert recorded["version"] == 1 and recorded["schemas"]


def test_the_recorded_baseline_lets_a_later_unlisted_build_open_provisionally(tmp_path, capsys, monkeypatch):
    """The fresh-install case: keys verified on 4.1.15, then WeChat updates before the first tool call."""
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    verify(cfg, capsys)
    installed(tmp_path, monkeypatch, "279999", "4.9.9")
    adapter = open_adapter(cfg)
    try:
        assert adapter.wechat_version.startswith("4.9.9")
    finally:
        adapter.close()


@pytest.mark.parametrize("build,version", [("279999", "4.9.9"), ("270102", "4.2.0")])
def test_an_unlisted_build_records_nothing(tmp_path, capsys, monkeypatch, build, version):
    cfg = account_case(tmp_path)
    installed(tmp_path, monkeypatch, build, version)
    verify(cfg, capsys)
    assert not (cfg.state_dir / BASELINE).exists()


def test_partial_key_coverage_records_nothing(tmp_path, capsys):
    from wechat_bridge.core.config import read_private_json, write_private_json
    cfg = account_case(tmp_path)
    manifest = read_private_json(cfg.state_dir / "keys.json")
    entries = manifest["entries"]
    shard = next(e for e in entries if e["relative_path"].startswith("message/message_"))
    entries.remove(shard)
    write_private_json(cfg.state_dir / "keys.json", manifest)
    code, result = verify(cfg, capsys)
    assert code == 2 and result["ready"] is False
    assert not (cfg.state_dir / BASELINE).exists()


def test_a_failed_record_never_changes_the_verify_result(tmp_path, capsys, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    cfg = account_case(tmp_path)

    def broken(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(wechat_4_1, "_record_schemas", broken)
    code, result = verify(cfg, capsys)
    assert code == 0 and result["ready"] is True


def test_a_verified_setup_run_records_the_baseline(tmp_path, capsys, monkeypatch):
    from wechat_bridge import cli
    from wechat_bridge.setup import capture
    cfg = account_case(tmp_path)
    plan = type("Plan", (), {"unvalidated_build": None, "plan_id": "p"})()
    monkeypatch.setattr("wechat_bridge.setup.prepare.load_setup", lambda config, plan_id: plan)
    monkeypatch.setattr(capture, "run_capture", lambda plan: capture.CaptureResult("verified", "recovered", True))
    assert cli.main(["--state-dir", str(cfg.state_dir), "setup", "run", "--plan-id", "p"]) == 0
    assert (cfg.state_dir / BASELINE).exists()
