"""next_action: one fixed word per result, a mapping for every reachable code, and no setup command."""
import ast
import json
import re
from pathlib import Path

import pytest

import wechat_bridge
from tests.support.errors import tool_error
from wechat_bridge.core.next_action import ACTIONS, DEFAULT_ACTION, ERROR_ACTIONS, for_error, for_state

PACKAGE = Path(wechat_bridge.__file__).parent
# Helpers whose argument at this position is an error code.
CODE_ARGUMENTS = {"BridgeError": 0, "reject_symlinks": 1, "require_int_range": 3}
# Codes built at run time or written outside a BridgeError call.
BOUNDARY_CODES = {"internal_error", "invalid_arguments", "command_removed", "operation_cancelled",
                  "ui_automation_failed", "capture_failed", "attachment_unavailable",
                  "contact_not_found", "conversation_not_found", "message_not_found", "attachment_not_found"}
# Values of `setup run` and `setup recover` that are not BridgeError codes.
SETUP_STATUSES = {"partial_coverage", "cancelled", "setup_io_failed", "journal_write_failed",
                  "manual_restore_required", "original_signature_changed", "copy_cleanup_failed"}


def _strings(node):
    """String constants in an expression, skipping subscript keys such as metadata['diagnostic_code']."""
    if isinstance(node, ast.Subscript):
        return set()
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    return set().union(*(_strings(child) for child in ast.iter_child_nodes(node)))


def source_codes():
    """Every error code literal passed to a code-taking helper anywhere in the package."""
    codes = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            position = CODE_ARGUMENTS.get(name)
            if position is not None and len(node.args) > position:
                codes |= {c for c in _strings(node.args[position]) if re.fullmatch(r"[a-z][a-z_]+", c)}
    return codes


def reader_codes():
    """The SQLite result-code names that source/reader.py raises from _check."""
    tree = ast.parse((PACKAGE / "source/reader.py").read_text(encoding="utf-8"))
    check = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_check")
    return {c for d in ast.walk(check) if isinstance(d, ast.Dict) for v in d.values for c in _strings(v)} | {"source_query_failed"}


def dynamic_codes():
    from wechat_bridge.setup.lldb_capture import EXIT_CODES
    from wechat_bridge.setup.system import CAPTURE_EXIT_STATUS
    from wechat_bridge.ui_automation import OUTCOMES
    from wechat_bridge.send.sender import UI_REFUSALS
    # OUTCOMES maps a script result to (code, reason); only the code needs an action.
    outcome_codes = {value[0] if isinstance(value, tuple) else value for value in OUTCOMES.values()}
    return set(EXIT_CODES) | set(CAPTURE_EXIT_STATUS.values()) | outcome_codes | set(UI_REFUSALS.values())


def test_every_reachable_code_has_an_explicit_action():
    codes = source_codes() | reader_codes() | dynamic_codes() | BOUNDARY_CODES | SETUP_STATUSES
    assert len(codes) > 150  # The scan found the codes; an empty scan would pass vacuously.
    assert sorted(codes - set(ERROR_ACTIONS)) == []


def test_vocabulary_is_fixed_words_and_every_mapping_uses_it():
    assert DEFAULT_ACTION in ACTIONS and "none" in ACTIONS
    assert set(ERROR_ACTIONS.values()) <= ACTIONS
    assert all(re.fullmatch(r"[a-z_]+", action) for action in ACTIONS)


def test_unknown_code_gets_the_safe_default_that_runs_nothing():
    assert for_error("a_code_nobody_defined") == DEFAULT_ACTION == "stop_and_report"


def test_no_action_runs_key_capture():
    # The only setup words: ask for consent, or recover an earlier plan. None runs `setup run`.
    assert {a for a in ACTIONS if "setup" in a or "capture" in a} == {"ask_user_consent_for_setup", "run_setup_recover"}


def test_every_capture_code_needs_consent_recovery_or_a_stop():
    from wechat_bridge.setup.system import CAPTURE_EXIT_STATUS
    capture = set(CAPTURE_EXIT_STATUS.values()) | {"capture_failed"} | SETUP_STATUSES
    assert {ERROR_ACTIONS[c] for c in capture} <= {"ask_user_consent_for_setup", "run_setup_recover", "stop_and_report"}
    for code in ("setup_required", "capture_timeout", "capture_process_ended", "debug_launch_failed",
                 "partial_coverage", "client_exit_required", "setup_plan_stale", "invalid_setup_plan"):
        assert for_error(code) == "ask_user_consent_for_setup", code


@pytest.mark.parametrize("code", ["setup_required", "capture_timeout", "partial_coverage"])
def test_setup_on_a_build_that_setup_refuses_becomes_wait_for_project_update(code):
    assert for_error(code, setup_allowed=False) == "wait_for_project_update"
    assert for_error(code, setup_allowed=None) == "ask_user_consent_for_setup"


def test_state_priority_is_requirements_config_keys_source():
    assert for_state(requirements_met=False, configured=False, key_error="setup_required") == "install_requirements"
    assert for_state(configured=False, key_error="setup_required") == "run_discover"
    assert for_state(key_error="setup_required", source_error="source_unreadable", setup_allowed=True) == "ask_user_consent_for_setup"
    assert for_state(key_error="setup_required", setup_allowed=False) == "wait_for_project_update"
    assert for_state(source_error="unsupported_build") == "wait_for_project_update"
    assert for_state(source_error="source_unreadable") == "ask_user"
    assert for_state() == "none"


def test_archive_codes_and_actions_of_v0_2_0_are_gone():
    assert not {"run_archive_refresh", "restart_server"} & ACTIONS
    assert not {c for c in ERROR_ACTIONS if "archive" in c and c != "archive_in_use"}
    assert "invalid_generation" not in ERROR_ACTIONS
    assert (for_error("command_removed"), for_error("confirmation_required"), for_error("archive_in_use")) == (
        "fix_request", "ask_user", "ask_user")


ENVIRONMENT = {"python_version": "3.14.0", "architecture": "arm64", "sqlcipher_available": True,
               "configured": True, "wechat_version": "4.1.15", "wechat_build": "270102"}


@pytest.mark.parametrize("change,keys,expected", [
    ({"sqlcipher_available": False}, True, "install_requirements"),
    ({"wechat_version": None, "wechat_build": None}, True, "install_requirements"),
    ({"configured": False}, False, "run_discover"),
    ({}, False, "ask_user_consent_for_setup"),
    ({"wechat_version": "4.2.0", "wechat_build": "270348"}, False, "wait_for_project_update"),
    ({"wechat_version": "4.9.0", "wechat_build": "999999"}, False, "wait_for_project_update"),
    ({"wechat_version": "4.2.0", "wechat_build": "270348"}, True, "run_verify_keys"),
    ({}, True, "run_verify_keys"),
])
def test_doctor_action_follows_the_setup_pipeline(tmp_path, change, keys, expected):
    from wechat_bridge.cli import doctor_action
    if keys:
        (tmp_path / "keys.json").write_text("{}")
    assert doctor_action(ENVIRONMENT | change, tmp_path) == expected


def test_doctor_cli_prints_next_action(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    monkeypatch.setattr("wechat_bridge.cli.doctor", lambda state_dir: dict(ENVIRONMENT, configured=False))
    assert main(["--state-dir", str(tmp_path / "state"), "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_discover"


def test_cli_errors_carry_next_action_and_discover_never_loops(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.core.errors import BridgeError
    state = ["--state-dir", str(tmp_path / "state")]
    assert main(state + ["inspect-schema"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "invalid_private_state", "next_action": "run_discover"}

    def broken(*args, **kwargs):
        raise BridgeError("invalid_private_state")
    monkeypatch.setattr("wechat_bridge.cli.create_config", broken)
    assert main(state + ["discover"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "invalid_private_state", "next_action": "stop_and_report"}


def test_cli_setup_required_on_an_unvalidated_build_says_wait(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.core.config import write_private_json
    monkeypatch.setattr("wechat_bridge.environment.doctor",
                        lambda state_dir: ENVIRONMENT | {"wechat_version": "4.2.0", "wechat_build": "270348"})
    state = tmp_path / "state"
    account = tmp_path / "account"; (account / "db_storage").mkdir(parents=True)
    write_private_json(state / "config.json", {"version": 1, "account_root": str(account),
                                               "sqlcipher_library": str(tmp_path / "lib.dylib")})
    assert main(["--state-dir", str(state), "verify-keys"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "setup_required", "next_action": "wait_for_project_update"}


def test_reason_actions_use_the_vocabulary_and_known_reasons():
    from wechat_bridge.core.errors import REFUSAL_REASONS
    from wechat_bridge.core.next_action import REASON_ACTIONS
    assert set(REASON_ACTIONS.values()) <= ACTIONS
    assert {reason for _, reason in REASON_ACTIONS} <= REFUSAL_REASONS
    assert {code for code, _ in REASON_ACTIONS} <= set(ERROR_ACTIONS)


@pytest.mark.parametrize("reason, expected", [
    ("not_present", "ask_user"), ("key_missing", "run_verify_keys"),
    ("unsupported_schema", "wait_for_project_update"), ("unreadable", "run_verify_keys"), (None, "run_verify_keys")])
def test_text_index_action_depends_on_the_reason(reason, expected):
    assert for_error("text_index_unavailable", reason=reason) == expected


def test_a_tool_error_on_a_build_that_setup_refuses_never_suggests_setup(tmp_path, monkeypatch):
    from tests.support.proof import installed_build
    from wechat_bridge.mcp.server import _error
    assert _error("setup_required").structured_content["next_action"] == "ask_user_consent_for_setup"
    installed_build(monkeypatch, tmp_path, "280001", "4.3.0")
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import release
    monkeypatch.setattr(release, "INFO_PLIST", wechat_4_1.INFO_PLIST)
    assert _error("setup_required").structured_content == tool_error("setup_required", "wait_for_project_update")
    reply = _error("text_index_unavailable", reason="key_missing").structured_content
    assert reply == tool_error("text_index_unavailable", "run_verify_keys", reason="key_missing")


def test_index_building_asks_for_the_same_call_again():
    assert for_error("index_building") == "call_again"
    assert {code for code, action in ERROR_ACTIONS.items() if action == "call_again"} == {"index_building"}


def test_every_action_word_is_described_in_the_docs():
    root = PACKAGE.resolve().parents[1]
    for doc in ("docs/mcp.md", "docs/troubleshooting.md"):
        rows = set(re.findall(r"^\| `([a-z_]+)` \|", (root / doc).read_text(encoding="utf-8"), re.MULTILINE))
        assert ACTIONS <= rows, (doc, sorted(ACTIONS - rows))
    # The agent install prompt, with its list of action words, lives in docs/install.md.
    install = (root / "docs/install.md").read_text(encoding="utf-8")
    assert all(f"`{action}`" in install for action in ACTIONS - {"none", "fix_request"})
