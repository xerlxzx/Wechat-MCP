"""A setup run stopped by SIGTERM, SIGHUP or SIGINT still recovers, and every report names the plan to recover."""
import asyncio
import json
import os
import signal

import pytest

from tests.support.errors import tool_error
from tests.unit.test_setup import prepared
from wechat_bridge.core.config import write_private_json

KEY_COPIES = ("captured.json", "captured.new", "candidates.json")


def assert_recovered(plan, backend):
    assert not plan.copy_path.exists() and not (plan.directory / "WeChat.disabled").exists()
    assert not (plan.config.state_dir / "setup/active.json").exists()
    assert not any(os.path.lexists(plan.directory / name) for name in KEY_COPIES)
    assert backend.launched == 1


@pytest.fixture
def handlers():
    """The handlers before the test; the test checks that setup run put them back."""
    numbers = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    original = {number: signal.getsignal(number) for number in numbers}
    # A shell starts a background job with SIGINT ignored, and setup keeps an ignored signal ignored.
    # Give each signal a live handler, so the test checks the same thing however pytest was started.
    for number in numbers:
        if original[number] is signal.SIG_IGN:
            signal.signal(number, signal.default_int_handler if number == signal.SIGINT else signal.SIG_DFL)
    before = {number: signal.getsignal(number) for number in numbers}
    yield before
    for number, handler in original.items():
        signal.signal(number, handler)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_during_capture_runs_the_recovery(tmp_path, handlers, number):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False

    def capture(plan):
        # The helper wrote its raw keys, then the terminal closed or the parent process stopped setup.
        write_private_json(plan.directory / "captured.json", {"keys": backend.candidates})
        signal.raise_signal(number)
        raise AssertionError("the signal did not interrupt setup run")
    backend.capture = capture
    result = run_capture(plan, backend=backend)
    assert (result.status, result.recovery_status, result.key_copies_removed) == ("cancelled", "recovered", True)
    assert_recovered(plan, backend)
    assert {n: signal.getsignal(n) for n in handlers} == handlers


def test_a_second_signal_cannot_stop_the_recovery_halfway(tmp_path, handlers):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    signals = []

    def capture(plan):
        signal.raise_signal(signal.SIGTERM)
    stop_owned = backend.stop_owned

    def stop_again(plan):
        signals.append("sent")
        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGHUP)
        return stop_owned(plan)
    backend.capture, backend.stop_owned = capture, stop_again
    result = run_capture(plan, backend=backend)
    assert signals == ["sent"]
    assert (result.status, result.recovery_status) == ("cancelled", "recovered")
    assert_recovered(plan, backend)


def test_a_first_signal_during_recovery_is_held_until_recovery_ends(tmp_path, handlers):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    stop_owned = backend.stop_owned

    def stop_with_signal(plan):
        signal.raise_signal(signal.SIGTERM)
        return stop_owned(plan)
    backend.stop_owned = stop_with_signal
    result = run_capture(plan, backend=backend)
    assert (result.status, result.recovery_status) == ("verified", "recovered")
    assert_recovered(plan, backend)


def test_a_signal_while_the_active_marker_is_written_still_reaches_recovery(tmp_path, handlers, monkeypatch):
    from wechat_bridge.setup import capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    write = capture.write_private_json

    def write_then_signal(path, value):
        write(path, value)
        if path.name == "active.json":
            signal.raise_signal(signal.SIGTERM)
    monkeypatch.setattr(capture, "write_private_json", write_then_signal)
    result = capture.run_capture(plan, backend=backend)
    assert (result.status, result.recovery_status) == ("cancelled", "recovered")
    assert not (plan.config.state_dir / "setup/active.json").exists()


def test_an_ignored_hangup_stays_ignored(tmp_path, handlers):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    signal.signal(signal.SIGHUP, signal.SIG_IGN)   # as under nohup
    seen = []

    def capture(plan):
        seen.append(signal.getsignal(signal.SIGHUP))
        write_private_json(plan.directory / "captured.json", {"keys": backend.candidates})
    backend.capture = capture
    assert run_capture(plan, backend=backend).status == "verified"
    assert seen == [signal.SIG_IGN] and signal.getsignal(signal.SIGHUP) is signal.SIG_IGN


def test_a_signal_before_the_active_marker_leaves_nothing_to_recover(tmp_path, handlers):
    from wechat_bridge.setup.capture import SetupInterrupted, run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False

    def signature(app):
        signal.raise_signal(signal.SIGTERM)
    backend.signature = signature
    with pytest.raises(SetupInterrupted):
        run_capture(plan, backend=backend)
    assert not (plan.config.state_dir / "setup/active.json").exists() and not plan.copy_path.exists()
    assert {n: signal.getsignal(n) for n in handlers} == handlers


def test_setup_run_outside_the_main_thread_installs_no_handler(tmp_path, handlers):
    from concurrent.futures import ThreadPoolExecutor
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(run_capture, plan, backend=backend).result().status == "verified"
    assert {n: signal.getsignal(n) for n in handlers} == handlers


# Reports while a plan waits for recovery: a killed setup run left setup/active.json behind.

def leave_active(plan):
    write_private_json(plan.config.state_dir / "setup/active.json", {"plan_id": plan.plan_id})


def test_doctor_reports_the_unrecovered_plan_first(tmp_path, capsys):
    from wechat_bridge.cli import main
    plan, _, _ = prepared(tmp_path)
    leave_active(plan)
    assert main(["--state-dir", str(plan.config.state_dir), "doctor"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["setup_recovery_required"] is True and result["setup_plan_id"] == plan.plan_id
    assert result["next_action"] == "run_setup_recover"


def test_doctor_without_a_plan_reports_none(tmp_path):
    from wechat_bridge.cli import doctor
    result = doctor(tmp_path / "state")
    assert result["setup_recovery_required"] is False and result["setup_plan_id"] is None


def test_an_unreadable_marker_still_asks_for_recovery_without_an_id(tmp_path):
    from wechat_bridge.cli import doctor, doctor_action
    state = tmp_path / "state"
    write_private_json(state / "setup/active.json", {"plan_id": "../not-a-plan"})
    result = doctor(state)
    assert result["setup_recovery_required"] is True and result["setup_plan_id"] is None
    assert doctor_action(result, state) == "run_setup_recover"


def test_verify_keys_on_a_first_setup_names_the_plan_to_recover(tmp_path, capsys):
    from wechat_bridge.cli import main
    plan, _, _ = prepared(tmp_path)
    assert not (plan.config.state_dir / "keys.json").exists()   # a first setup: no keys yet
    leave_active(plan)
    assert main(["--state-dir", str(plan.config.state_dir), "verify-keys"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "error": "setup_required", "next_action": "run_setup_recover", "setup_plan_id": plan.plan_id}


def test_verify_keys_with_old_keys_still_names_the_plan_to_recover(tmp_path, capsys, monkeypatch):
    from tests.unit.test_next_action import ENVIRONMENT
    from wechat_bridge import cli
    from wechat_bridge.source.discovery import discover
    from wechat_bridge.source.keys import publish_verified_manifest, verify_keys
    plan, _, manifest = prepared(tmp_path)
    inventory = discover(plan.config)
    publish_verified_manifest(manifest, verify_keys(inventory, manifest, plan.config), plan.config)
    leave_active(plan)
    doctor = cli.doctor
    monkeypatch.setattr(cli, "doctor", lambda state_dir: doctor(state_dir) | {
        k: ENVIRONMENT[k] for k in ("sqlcipher_available", "wechat_version", "wechat_build")})
    cli.main(["--state-dir", str(plan.config.state_dir), "verify-keys"])
    result = json.loads(capsys.readouterr().out)
    assert result["ready"] is True
    assert result["next_action"] == "run_setup_recover" and result["setup_plan_id"] == plan.plan_id


def test_a_new_setup_run_names_the_plan_that_blocks_it(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.setup.prepare import prepare_setup
    from wechat_bridge.source.discovery import discover
    plan, backend, _ = prepared(tmp_path)
    leave_active(plan)
    other = prepare_setup(plan.config, discover(plan.config), backend=backend)
    monkeypatch.setattr("wechat_bridge.setup.system.SystemBackend", lambda: backend)
    # The fake app is not at the standard install path, so load_setup would refuse the plan file.
    monkeypatch.setattr("wechat_bridge.setup.prepare.load_setup", lambda config, plan_id: other)
    assert main(["--state-dir", str(plan.config.state_dir), "setup", "run", "--plan-id", other.plan_id]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "error": "setup_recovery_required", "next_action": "run_setup_recover", "setup_plan_id": plan.plan_id}


def test_the_status_tool_reports_the_plan_to_recover(tmp_path):
    from mcp import Client
    from wechat_bridge.mcp.server import create_server
    plan, _, _ = prepared(tmp_path)
    leave_active(plan)

    async def status():
        async with Client(create_server(plan.config)) as client:
            return (await client.call_tool("status", {})).structured_content
    result = asyncio.run(status())
    assert result["next_action"] == "run_setup_recover"
    assert result["environment"]["setup_plan_id"] == plan.plan_id


DRIVER = """
import signal, sys, time
from pathlib import Path
# A parent that ignores a signal (nohup, a background job) passes that on, and setup keeps an ignored signal
# ignored. Give both signals their default action, so the test checks the same thing however pytest was started.
for number in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(number, signal.SIG_DFL)
from tests.unit.test_setup import prepared
from wechat_bridge.core.config import write_private_json
from wechat_bridge.setup.capture import run_capture
plan, backend, _ = prepared(Path(sys.argv[1])); backend.running = False
def capture(plan):
    write_private_json(plan.directory / "captured.json", {"keys": backend.candidates})
    print(plan.directory, flush=True)
    time.sleep(30)
backend.capture = capture
result = run_capture(plan, backend=backend)
print(result.status, result.recovery_status, result.key_copies_removed, flush=True)
"""


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_real_signal_from_another_process_still_recovers(tmp_path, number):
    """A closed terminal or a stopped parent process: another process signals setup run."""
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    child = subprocess.Popen([sys.executable, "-c", DRIVER, str(tmp_path)], cwd=root,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        directory = Path(child.stdout.readline().strip())
        assert (directory / "captured.json").exists() and (directory / "WeChat-trial.app").exists()
        child.send_signal(number)
        out, err = child.communicate(timeout=30)
    finally:
        if child.poll() is None:
            child.kill()
    assert child.returncode == 0, err
    assert out.split() == ["cancelled", "recovered", "True"]
    assert not any(os.path.lexists(directory / name) for name in KEY_COPIES + ("WeChat-trial.app", "WeChat.disabled"))
    assert not (directory.parent / "active.json").exists()


async def _call(server, name, arguments):
    from mcp import Client
    async with Client(server) as client:
        return (await client.call_tool(name, arguments)).structured_content


def test_a_tool_error_that_would_ask_for_setup_names_the_plan_to_recover(tmp_path):
    from wechat_bridge.mcp.server import create_server
    plan, _, _ = prepared(tmp_path)   # no keys.json yet: every tool needs setup
    server = create_server(plan.config)
    assert asyncio.run(_call(server, "list_conversations", {}))["next_action"] in (
        "ask_user_consent_for_setup", "wait_for_project_update")
    leave_active(plan)
    result = asyncio.run(_call(server, "list_conversations", {}))
    assert result == tool_error("setup_required", "run_setup_recover", setup_plan_id=plan.plan_id)


def test_a_tool_error_without_a_setup_step_keeps_its_action(tmp_path):
    from wechat_bridge.mcp.server import create_server
    plan, _, _ = prepared(tmp_path)
    leave_active(plan)
    result = asyncio.run(_call(create_server(plan.config), "get_message", {"message_id": "not-an-id"}))
    assert result["next_action"] != "run_setup_recover" and "setup_plan_id" not in result


def test_a_failed_marker_write_does_not_swallow_a_kept_signal(tmp_path, handlers, monkeypatch):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.setup import capture
    plan, backend, _ = prepared(tmp_path); backend.running = False
    write = capture.write_private_json

    def signal_then_fail(path, value):
        if path.name == "active.json":
            signal.raise_signal(signal.SIGTERM)
            raise BridgeError("state_write_failed")
        write(path, value)
    monkeypatch.setattr(capture, "write_private_json", signal_then_fail)
    with pytest.raises(capture.SetupInterrupted):
        capture.run_capture(plan, backend=backend)
    assert not (plan.config.state_dir / "setup/active.json").exists() and not plan.copy_path.exists()
    assert {n: signal.getsignal(n) for n in handlers} == handlers


def test_an_interrupt_with_a_plan_left_to_recover_names_it(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    plan, _, _ = prepared(tmp_path)
    leave_active(plan)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr("wechat_bridge.setup.prepare.load_setup", interrupted)
    assert main(["--state-dir", str(plan.config.state_dir), "setup", "recover", "--plan-id", plan.plan_id]) == 130
    assert json.loads(capsys.readouterr().out) == {
        "error": "operation_cancelled", "next_action": "run_setup_recover", "setup_plan_id": plan.plan_id}


def test_an_interrupt_without_a_plan_keeps_its_action(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    plan, _, _ = prepared(tmp_path)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr("wechat_bridge.setup.prepare.load_setup", interrupted)
    assert main(["--state-dir", str(plan.config.state_dir), "setup", "recover", "--plan-id", plan.plan_id]) == 130
    assert json.loads(capsys.readouterr().out) == {"error": "operation_cancelled", "next_action": "retry_later"}
