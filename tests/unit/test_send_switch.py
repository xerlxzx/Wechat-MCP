"""The enable-send switch: only a person at a terminal turns it on, with a typed phrase; off needs nothing."""
import json
import os
import stat

import pytest

from wechat_bridge.cli import main
from wechat_bridge.core.config import write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.core.switches import (SEND_PHRASE, SEND_RISKS, SEND_STATE_FILE, disable_send, enable_send,
                                         send_switch_on)


class Terminal:
    def __init__(self, text="", tty=True):
        self.text, self.tty, self.written = text, tty, ""

    def isatty(self):
        return self.tty

    def readline(self, size=-1):
        return self.text

    def write(self, text):
        self.written += text

    def flush(self):
        pass


def code_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


@pytest.fixture
def state(tmp_path):
    return tmp_path / "state"


def test_the_switch_is_off_by_default(state):
    assert send_switch_on(state) is False and send_switch_on(None) is False


@pytest.mark.parametrize("stdin_tty, stderr_tty", [(False, True), (True, False), (False, False)])
def test_enable_refuses_without_a_terminal(state, stdin_tty, stderr_tty):
    stdin, stderr = Terminal(SEND_PHRASE + "\n", stdin_tty), Terminal(tty=stderr_tty)
    assert code_of(lambda: enable_send(state, stdin=stdin, stderr=stderr)) == "send_enable_requires_terminal"
    assert stderr.written == "" and send_switch_on(state) is False and not (state / SEND_STATE_FILE).exists()


@pytest.mark.parametrize("answer", ["", "yes\n", "send\n", SEND_PHRASE.lower() + "\n", " " + SEND_PHRASE + "\n",
                                    SEND_PHRASE + ".\n"])
def test_enable_needs_the_exact_phrase(state, answer):
    assert code_of(lambda: enable_send(state, stdin=Terminal(answer), stderr=Terminal())) == "send_enable_cancelled"
    assert send_switch_on(state) is False


def test_enable_shows_every_risk_writes_a_private_file_and_disable_needs_no_terminal(state):
    stderr = Terminal()
    assert enable_send(state, stdin=Terminal(SEND_PHRASE + "\n"), stderr=stderr) == {"send_switch": {"turned_on": True}}
    assert all(risk in stderr.written for risk in SEND_RISKS) and SEND_PHRASE in stderr.written
    path = state / SEND_STATE_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(state.stat().st_mode) == 0o700
    assert send_switch_on(state) is True
    assert disable_send(state) == {"send_switch": {"turned_on": False}}
    assert json.loads(path.read_text()) == {"version": 1, "enabled": False}


def test_a_symlinked_switch_file_is_off_and_never_written_through(state, tmp_path):
    target = tmp_path / "elsewhere.json"
    write_private_json(target, {"version": 1, "enabled": True})
    state.mkdir(mode=0o700)
    (state / SEND_STATE_FILE).symlink_to(target)
    assert send_switch_on(state) is False
    assert code_of(lambda: enable_send(state, stdin=Terminal(SEND_PHRASE + "\n"), stderr=Terminal())) == \
        "unsafe_state_path"
    assert code_of(lambda: disable_send(state)) == "unsafe_state_path"
    assert json.loads(target.read_text()) == {"version": 1, "enabled": True}


def test_a_switch_file_that_others_can_read_is_off(state):
    write_private_json(state / SEND_STATE_FILE, {"version": 1, "enabled": True})
    os.chmod(state / SEND_STATE_FILE, 0o644)
    assert send_switch_on(state) is False


def test_cli_enable_prints_one_json_result_and_the_prompt_on_stderr(state, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", Terminal(SEND_PHRASE + "\n"))
    stderr = Terminal()
    monkeypatch.setattr("sys.stderr", stderr)
    assert main(["--state-dir", str(state), "enable-send"]) == 0
    assert json.loads(capsys.readouterr().out) == {"send_switch": {"turned_on": True}}
    assert SEND_PHRASE in stderr.written
    monkeypatch.setattr("sys.stdin", Terminal(tty=False))
    assert main(["--state-dir", str(state), "disable-send"]) == 0
    assert json.loads(capsys.readouterr().out) == {"send_switch": {"turned_on": False}}


def test_cli_enable_from_a_pipe_is_refused(state, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", Terminal(SEND_PHRASE + "\n", tty=False))
    assert main(["--state-dir", str(state), "enable-send"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "send_enable_requires_terminal", "next_action": "ask_user"}
    assert send_switch_on(state) is False
