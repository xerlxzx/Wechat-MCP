"""The send switch: on by default, `disable-send` turns it off, and only a person at a terminal turns it on again."""
import json
import os
import stat

import pytest

from wechat_bridge.cli import main
from wechat_bridge.core.config import write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.core.switches import (SEND_PHRASE, SEND_RISKS, SEND_STATE_FILE, disable_send, enable_send,
                                         send_allowed, send_state, send_switch_on)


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


def test_sending_is_on_by_default_and_the_switch_has_three_states(state):
    """No file: the default, on. `disable-send`: off, and it stays off. `enable-send`: on again."""
    assert (send_state(state), send_allowed(state)) == ("default", True)
    state.mkdir(mode=0o700)
    assert (send_state(state), send_allowed(state)) == ("default", True)
    disable_send(state)
    assert (send_state(state), send_allowed(state), send_switch_on(state)) == ("turned_off", False, False)
    enable_send(state, stdin=Terminal(SEND_PHRASE + "\n"), stderr=Terminal())
    assert (send_state(state), send_allowed(state), send_switch_on(state)) == ("turned_on", True, True)


@pytest.mark.parametrize("written, expected", [
    ('{"enabled": false, "version": 1}', ("turned_off", False)),
    ('{"enabled": true, "enabled_at": "2026-12-12T00:00:00.000000+00:00", "version": 1}', ("turned_on", True))])
def test_a_switch_file_written_by_0_3_keeps_its_meaning(state, written, expected):
    """The exact files that `disable-send` and `enable-send` of 0.3.2 wrote (mode 0600): an install that was
    turned off stays off after the upgrade, and one that was turned on stays on."""
    state.mkdir(mode=0o700)
    path = state / SEND_STATE_FILE
    path.write_text(written)
    path.chmod(0o600)
    assert (send_state(state), send_allowed(state)) == expected


def test_a_switch_path_that_is_not_a_regular_file_is_off_and_does_not_block(tmp_path):
    """A pipe at the switch path would block a plain read for ever. A folder or a pipe there is read as off."""
    import os
    import threading
    from wechat_bridge.core.switches import SEND_STATE_FILE, send_allowed, send_state
    for make in (os.mkfifo, os.mkdir):
        state_dir = tmp_path / make.__name__
        state_dir.mkdir(mode=0o700)
        make(state_dir / SEND_STATE_FILE, 0o600)
        seen = []
        reader = threading.Thread(target=lambda: seen.append((send_state(state_dir), send_allowed(state_dir))), daemon=True)
        reader.start()
        reader.join(5)
        assert seen == [('unreadable', False)]


def test_a_state_folder_that_cannot_be_searched_is_off(state):
    """No answer about the switch file is not the same as no switch file."""
    state.mkdir(mode=0o700)
    disable_send(state)
    state.chmod(0o000)
    try:
        if os.access(state, os.X_OK):
            pytest.skip("this user can search any folder")
        assert (send_state(state), send_allowed(state)) == ("unreadable", False)
    finally:
        state.chmod(0o700)


def test_no_state_folder_to_look_in_is_off():
    assert (send_state(None), send_allowed(None)) == ("unreadable", False)


@pytest.mark.parametrize("content", ['{"version": 2, "enabled": true}', '{"version": 1, "enabled": "true"}',
                                     '{"version": 1, "enabled": 1}', '{"version": 1}', '[]', 'not json', ''])
def test_a_switch_file_that_is_not_a_valid_switch_is_off(state, content):
    """Fail closed: only a file that is absent means the default. Anything unclear means read-only."""
    state.mkdir(mode=0o700)
    path = state / SEND_STATE_FILE
    path.write_text(content)
    path.chmod(0o600)
    assert (send_state(state), send_allowed(state), send_switch_on(state)) == ("unreadable", False, False)


def test_a_symlinked_or_shared_switch_file_is_off_even_when_it_says_on(state, tmp_path):
    target = tmp_path / "elsewhere.json"
    write_private_json(target, {"version": 1, "enabled": True})
    state.mkdir(mode=0o700)
    (state / SEND_STATE_FILE).symlink_to(target)
    assert (send_state(state), send_allowed(state)) == ("unreadable", False)
    (state / SEND_STATE_FILE).unlink()
    (state / SEND_STATE_FILE).symlink_to(tmp_path / "nowhere.json")   # a dangling link is not "no file"
    assert (send_state(state), send_allowed(state)) == ("unreadable", False)
    (state / SEND_STATE_FILE).unlink()
    write_private_json(state / SEND_STATE_FILE, {"version": 1, "enabled": True})
    os.chmod(state / SEND_STATE_FILE, 0o644)
    assert (send_state(state), send_allowed(state)) == ("unreadable", False)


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
