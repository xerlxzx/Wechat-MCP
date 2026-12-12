"""Search without the text index scans the message tables and names why, and verify-keys never ends at none without an index key."""
import json

import pytest

from tests.integration.test_live_repository import live_case
from tests.integration.test_shard_key_gap import drop_key
from tests.unit.test_next_action import ENVIRONMENT
from wechat_bridge.cli import main

INDEX = "message/message_fts.db"


@pytest.fixture
def ready_environment(monkeypatch):
    monkeypatch.setattr("wechat_bridge.environment.doctor", lambda state_dir: ENVIRONMENT)


def run(cfg, capsys, *arguments):
    code = main(["--state-dir", str(cfg.state_dir), *arguments])
    return code, json.loads(capsys.readouterr().out)


def test_search_without_the_index_scans_and_names_the_reason(tmp_path, monkeypatch, capsys, ready_environment):
    for name, index, reason in (("bare", False, "not_present"), ("keyless", True, "key_missing")):
        cfg, _ = live_case(tmp_path / name, monkeypatch, index=index)
        if index:
            drop_key(cfg, INDEX)
        code, result = run(cfg, capsys, "search", "line")
        assert code == 0 and [i["excerpt"] for i in result["items"]] == ["Second shard line", "First golden line"]
        assert (result["search_source"], result["text_index_status"], result["diagnostic_codes"]) == (
            "message_scan", reason, ["text_index_unavailable"])


def test_verify_keys_on_a_build_that_setup_refuses_says_wait(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("wechat_bridge.environment.doctor",
                        lambda state_dir: ENVIRONMENT | {"wechat_version": "4.2.0", "wechat_build": "270348"})
    cfg, _ = live_case(tmp_path, monkeypatch)
    drop_key(cfg, INDEX)
    assert run(cfg, capsys, "verify-keys")[1]["next_action"] == "wait_for_project_update"


def test_verify_keys_asks_for_setup_while_the_index_has_no_key(tmp_path, monkeypatch, capsys, ready_environment):
    cfg, _ = live_case(tmp_path, monkeypatch)
    code, result = run(cfg, capsys, "verify-keys")
    assert (code, result["ready"], result["next_action"]) == (0, True, "none")
    drop_key(cfg, INDEX)
    code, result = run(cfg, capsys, "verify-keys")
    assert (code, result["ready"], result["next_action"]) == (0, True, "ask_user_consent_for_setup")


def test_verify_keys_is_done_when_no_index_exists(tmp_path, monkeypatch, capsys, ready_environment):
    cfg, _ = live_case(tmp_path, monkeypatch, index=False)
    code, result = run(cfg, capsys, "verify-keys")
    assert (code, result["next_action"]) == (0, "none")
