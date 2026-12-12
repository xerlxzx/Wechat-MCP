"""The optional Accessibility helper: off by default, verified before input, one fixed code per failure."""
import json
import stat
import subprocess
from types import SimpleNamespace

import pytest

from tests.integration.test_mcp_service import service_case
from wechat_bridge.core.errors import BridgeError


class Runner:
    """Stand-in for subprocess.run that records commands and replays one osascript outcome."""
    def __init__(self, stdout="ok", *, returncode=0, stderr="", raises=None, open_raises=None):
        self.calls, self.stdout, self.returncode, self.stderr = [], stdout, returncode, stderr
        self.raises, self.open_raises = raises, open_raises

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if command[0] == "/usr/bin/open":
            if self.open_raises:
                raise self.open_raises
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if self.raises:
            raise self.raises
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout + "\n", stderr=self.stderr)


def enabled_case(tmp_path, mode="focus"):
    from wechat_bridge.ui_automation import set_ui_automation
    case, service = service_case(tmp_path)
    set_ui_automation(case.config, True, mode)
    message = service.queries.search_messages("Known message")["items"][0]
    return case, message["message_id"]


def code_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


def test_off_by_default_and_toggle_is_private(tmp_path):
    from wechat_bridge.ui_automation import STATE_FILE, reveal, set_ui_automation, ui_automation_enabled
    case, service = service_case(tmp_path)
    message_id = service.queries.search_messages("Known message")["items"][0]["message_id"]
    runner = Runner()
    assert ui_automation_enabled(case.config) is False
    assert code_of(lambda: reveal(case.config, message_id, runner=runner)) == "ui_automation_disabled"
    assert runner.calls == []
    set_ui_automation(case.config, True)
    assert ui_automation_enabled(case.config) is True
    assert stat.S_IMODE((case.config.state_dir / STATE_FILE).stat().st_mode) == 0o600
    set_ui_automation(case.config, False)
    assert ui_automation_enabled(case.config) is False


def test_state_without_a_mode_uses_the_background_path(tmp_path):
    from wechat_bridge.core.config import write_private_json
    from wechat_bridge.ui_automation import STATE_FILE, set_ui_automation, ui_automation_status
    case, _ = service_case(tmp_path)
    write_private_json(case.config.state_dir / STATE_FILE, {"version": 1, "enabled": True})
    assert ui_automation_status(case.config) == {"enabled": True, "mode": "background"}
    with pytest.raises(BridgeError, match="^invalid_arguments$"):
        set_ui_automation(case.config, True, "keystrokes")


def test_background_path_never_activates_wechat_or_sends_keys(tmp_path):
    from wechat_bridge.ui_automation import BACKGROUND_SCRIPT, reveal
    text = "\n".join(BACKGROUND_SCRIPT)
    assert "keystroke" not in text and "key code" not in text and "frontmost" not in text and "activate" not in text
    # The value is set and checked before any action, and a result is pressed only on an exact, unique label.
    assert text.index('is not chatName then return "search_value_not_set"') < text.index('perform action "AXConfirm"')
    assert text.index('if (count of rows) > 1 then return "result_ambiguous"') < text.index('perform action "AXPress"')
    assert "return (my labels(k)) contains {wanted}" in text
    # The field is chosen by its name labels only, never by its current text, and must start empty.
    field_check = text[text.index('if kind is "field" then'):text.index('# A result must sit') if '# A result must sit' in text else text.index('if not inList')]
    assert "my names(k)" in field_check and "my labels(k)" not in field_check and "AXComboBox" not in field_check
    assert text.index('return "search_field_not_empty"') < text.index("set value of target to chatName")
    # Results: inside a list, exact case, and never one that existed before the search.
    assert "if not inList then return false" in text and "considering case" in text
    assert text.index("set baseline to") < text.index("set value of target to chatName")
    assert "if baseline does not contain {my signature(contents of r)}" in text
    case, message_id = enabled_case(tmp_path, "background")
    for outcome, action in (("ok_confirm", "confirm"), ("ok_press", "press")):
        runner = Runner(outcome)
        result = reveal(case.config, message_id, runner=runner)
        assert (result["path"], result["action"], result["status"]) == ("background", action, "search_submitted")
        # No `open -b`: the background path never brings WeChat forward.
        assert [c[0][0] for c in runner.calls] == ["/usr/bin/osascript"]
        assert runner.calls[0][0][-2:] == ["--", "Fictional group"]


@pytest.mark.parametrize("outcome,expected", [
    ("window_not_on_current_space", {"error": "wechat_window_unavailable", "reason": "window_not_on_current_space"}),
    ("search_field_ambiguous", {"error": "ui_automation_unverified", "reason": "search_field_ambiguous"}),
    ("search_field_not_empty", {"error": "ui_automation_unverified", "reason": "search_field_not_empty"}),
    ("result_ambiguous", {"error": "ui_automation_unverified", "reason": "result_ambiguous"}),
    ("no_ax_action", {"error": "ui_automation_unverified", "reason": "no_ax_action"}),
    ("search_field_not_found", {"error": "ui_automation_unverified", "reason": "search_field_not_found"}),
    ("accessibility_permission", {"error": "ui_automation_permission_missing"}),
])
def test_background_failures_have_fixed_codes_and_reasons(tmp_path, outcome, expected):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path, "background")
    with pytest.raises(BridgeError) as caught:
        reveal(case.config, message_id, runner=Runner(outcome))
    assert caught.value.public_dict() == expected


def test_corrupt_toggle_file_means_off(tmp_path):
    from wechat_bridge.core.config import write_private_json
    from wechat_bridge.ui_automation import STATE_FILE, ui_automation_enabled
    case, _ = service_case(tmp_path)
    write_private_json(case.config.state_dir / STATE_FILE, {"version": 1, "enabled": "yes"})
    assert ui_automation_enabled(case.config) is False


def test_reveal_opens_the_conversation_and_passes_the_name_as_an_argument(tmp_path):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    runner = Runner()
    result = reveal(case.config, message_id, runner=runner)
    assert result["status"] == "search_submitted" and result["conversation_name"] == "Fictional group"
    assert (result["path"], result["action"]) == ("focus", "return")
    (open_command, _), (script_command, options) = runner.calls
    assert open_command == ["/usr/bin/open", "-b", "com.tencent.xinWeChat"]
    assert script_command[0] == "/usr/bin/osascript" and script_command[-2:] == ["--", "Fictional group"]
    # The name is never part of the script text, so it cannot inject AppleScript.
    assert all("Fictional group" not in part for part in script_command[:-1])
    assert options["stdin"] is subprocess.DEVNULL and options["timeout"] > 0 and "shell" not in options


class NoAX:
    """An Accessibility layer that records any use; the name checks must stop reveal before it."""
    def __init__(self):
        self.used = []

    def __getattr__(self, name):
        self.used.append(name)
        raise AssertionError(name)


def contact_sql(case, statement):
    from tests.support.encrypted import Engine
    with Engine(case.config.account_root / "db_storage/contact/contact.db") as writer:
        writer.run(statement)


@pytest.mark.parametrize("mode", ["background", "focus", "offspace"])
@pytest.mark.parametrize("statement", [
    "INSERT INTO contact VALUES(4,'fictional-carol','Carol','Fictional group')",   # remark, no chat
    "INSERT INTO contact VALUES(4,'fictional-carol','fictional GROUP','')",        # a look-alike: case
])
def test_reveal_refuses_a_chat_name_that_another_contact_holds_before_any_step(tmp_path, mode, statement):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path, mode)
    contact_sql(case, statement)
    runner, ax = Runner(), NoAX()
    with pytest.raises(BridgeError) as caught:
        reveal(case.config, message_id, runner=runner, ax=ax)
    assert (caught.value.code, caught.value.reason) == ("ui_element_ambiguous", "chat_name_ambiguous")
    assert runner.calls == [] and ax.used == []


@pytest.mark.parametrize("mode", ["background", "focus", "offspace"])
@pytest.mark.parametrize("name", ["Fictional\u202egroup", "Fictional group\u200b"])
def test_reveal_refuses_a_chat_name_with_a_hidden_character_before_any_step(tmp_path, mode, name):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path, mode)
    contact_sql(case, f"UPDATE contact SET nick_name='{name}' WHERE username='fictional-room@chatroom'")
    runner, ax = Runner(), NoAX()
    with pytest.raises(BridgeError) as caught:
        reveal(case.config, message_id, runner=runner, ax=ax)
    assert (caught.value.code, caught.value.reason) == ("ui_element_ambiguous", "chat_name_unsafe")
    assert runner.calls == [] and ax.used == []


def test_an_unrelated_contact_does_not_stop_reveal(tmp_path):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    contact_sql(case, "INSERT INTO contact VALUES(4,'fictional-carol','Fictional group two','Carol')")
    assert reveal(case.config, message_id, runner=Runner())["conversation_name"] == "Fictional group"


def test_reveal_repeats_only_its_reads_while_an_index_builds(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    made, reads = [], []

    class Building(live.LiveRepository):
        def __init__(self, *args, **kwargs):
            made.append(self)
            super().__init__(*args, **kwargs)

        def get_context(self, *args, **kwargs):
            reads.append(1)
            if len(reads) <= 2:
                raise BridgeError("index_building")
            return super().get_context(*args, **kwargs)
    monkeypatch.setattr(live, "LiveRepository", Building)
    runner = Runner()
    assert reveal(case.config, message_id, runner=runner)["conversation_name"] == "Fictional group"
    assert len(made) == 1 and len(reads) == 3 and len(runner.calls) == 2


def test_a_name_that_looks_like_an_option_stays_data():
    from wechat_bridge.ui_automation import _run
    hostile = '-e return "injected"'
    script = ("on run argv", "return item 1 of argv", "end run")
    assert _run(script, hostile, subprocess.run) == hostile


@pytest.mark.parametrize("name", ["FOCUS_SCRIPT", "BACKGROUND_SCRIPT", "PROBE_SCRIPT"])
def test_script_compiles(tmp_path, name):
    from wechat_bridge import ui_automation
    command = ["/usr/bin/osacompile", "-o", str(tmp_path / "reveal.scpt")]
    for line in getattr(ui_automation, name):
        command += ["-e", line]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_script_checks_the_search_field_before_any_input():
    from wechat_bridge.ui_automation import FOCUS_SCRIPT as SCRIPT
    text = "\n".join(SCRIPT)
    check = text.index('label does not contain "Search"')
    assert text.index("set value of target") > check and text.index("key code 36") > check
    # The only key input is Cmd+F and one Return; no message text is ever typed.
    assert text.count("keystroke") == 1 and 'keystroke "f" using command down' in text
    assert text.count("key code") == 1
    # WeChat must be frontmost right before each key press, or the keys could reach another app.
    lines = list(SCRIPT)
    for key_line in ('keystroke "f" using command down', "key code 36"):
        index = lines.index(key_line)
        assert lines[index - 1] == 'if frontmost is false then return "not_frontmost"' or \
            lines[index - 2] == 'if frontmost is false then return "not_frontmost"'


@pytest.mark.parametrize("outcome,code", [
    ("accessibility_permission", "ui_automation_permission_missing"),
    ("no_window", "wechat_window_unavailable"),
    ("search_field_not_found", "ui_automation_unverified"),
    ("search_field_not_verified", "ui_automation_unverified"),
    ("search_value_not_set", "ui_automation_unverified"),
    ("not_frontmost", "ui_automation_unverified"),
    ("something else", "ui_automation_failed"),
    ("", "ui_automation_failed"),
])
def test_each_script_outcome_has_one_code(tmp_path, outcome, code):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    with pytest.raises(BridgeError) as caught:
        reveal(case.config, message_id, runner=Runner(outcome))
    expected = {"error": code} | ({"reason": outcome} if code == "ui_automation_unverified" else {})
    assert caught.value.public_dict() == expected


@pytest.mark.parametrize("runner,code", [
    (Runner(returncode=1, stderr="execution error: not allowed assistive access. (-25211)"), "ui_automation_permission_missing"),
    (Runner(returncode=1, stderr="Not authorized to send Apple events (-1743)"), "ui_automation_permission_missing"),
    (Runner(returncode=1, stderr="other failure"), "ui_automation_failed"),
    (Runner(raises=subprocess.TimeoutExpired("osascript", 20)), "ui_automation_timeout"),
    (Runner(raises=FileNotFoundError()), "ui_automation_unavailable"),
    (Runner(open_raises=OSError()), "wechat_window_unavailable"),
])
def test_process_failures_have_fixed_codes_without_stderr(tmp_path, runner, code):
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    with pytest.raises(BridgeError) as caught:
        reveal(case.config, message_id, runner=runner)
    assert caught.value.code == code and caught.value.public_dict() == {"error": code}


def test_conversation_without_a_name_stops_before_wechat_opens(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    from wechat_bridge.ui_automation import reveal
    case, message_id = enabled_case(tmp_path)
    monkeypatch.setattr(LiveRepository, "get_conversation", lambda self, cid: {"conversation_id": cid, "display_name": None})
    runner = Runner()
    assert code_of(lambda: reveal(case.config, message_id, runner=runner)) == "conversation_name_unavailable"
    assert runner.calls == []


def test_unknown_message_is_message_not_found(tmp_path):
    from wechat_bridge.ui_automation import reveal
    case, _ = enabled_case(tmp_path)
    assert code_of(lambda: reveal(case.config, "message_" + "0" * 64, runner=Runner())) == "message_not_found"


def test_cli_toggle_and_disabled_reveal(tmp_path, capsys, monkeypatch):
    from wechat_bridge import ui_automation
    from wechat_bridge.cli import main
    confirmed = []  # The typed confirmation itself: test_on_needs_the_typed_phrase_on_a_terminal.
    monkeypatch.setattr(ui_automation, "confirm_ui_automation", confirmed.append)
    case, service = service_case(tmp_path)
    message_id = service.queries.search_messages("Known message")["items"][0]["message_id"]
    state = ["--state-dir", str(case.config.state_dir)]
    assert main(state + ["ui-automation", "status"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": False, "mode": "background"}}
    assert main(state + ["reveal", message_id]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "ui_automation_disabled", "next_action": "ask_user"}
    assert main(state + ["ui-automation", "on"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": True, "mode": "background"}}
    assert main(state + ["ui-automation", "on", "--mode", "focus"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": True, "mode": "focus"}}
    assert main(state + ["ui-automation", "off"]) == 0
    capsys.readouterr()
    assert confirmed == ["background", "focus"]  # Every on asks; off never does.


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


@pytest.mark.parametrize("stdin_tty, stderr_tty", [(False, True), (True, False), (False, False)])
def test_on_needs_a_terminal(tmp_path, capsys, monkeypatch, stdin_tty, stderr_tty):
    from wechat_bridge.cli import main
    from wechat_bridge.ui_automation import ENABLE_PHRASE, ui_automation_status
    case, _ = service_case(tmp_path)
    stdin, stderr = Terminal(ENABLE_PHRASE + "\n", stdin_tty), Terminal(tty=stderr_tty)
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stderr", stderr)
    assert main(["--state-dir", str(case.config.state_dir), "ui-automation", "on"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "ui_automation_enable_requires_terminal",
                                                   "next_action": "ask_user"}
    assert stderr.written == "" and ui_automation_status(case.config)["enabled"] is False


@pytest.mark.parametrize("answer", ["", "yes\n", "on\n", "i allow the bridge to control the wechat app\n"])
def test_on_needs_the_exact_phrase(tmp_path, capsys, monkeypatch, answer):
    from wechat_bridge.cli import main
    from wechat_bridge.ui_automation import ui_automation_status
    case, _ = service_case(tmp_path)
    monkeypatch.setattr("sys.stdin", Terminal(answer))
    monkeypatch.setattr("sys.stderr", Terminal())
    assert main(["--state-dir", str(case.config.state_dir), "ui-automation", "on", "--mode", "offspace"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "ui_automation_enable_cancelled", "next_action": "ask_user"}
    assert ui_automation_status(case.config)["enabled"] is False


def test_on_needs_the_typed_phrase_on_a_terminal(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.ui_automation import ENABLE_PHRASE, RISKS, ui_automation_status
    case, _ = service_case(tmp_path)
    stderr = Terminal()
    monkeypatch.setattr("sys.stdin", Terminal(ENABLE_PHRASE + "\n"))
    monkeypatch.setattr("sys.stderr", stderr)
    assert main(["--state-dir", str(case.config.state_dir), "ui-automation", "on", "--mode", "focus"]) == 0
    # The risks and the phrase go to stderr; stdout stays one JSON result.
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": True, "mode": "focus"}}
    assert all(risk in stderr.written for risk in RISKS) and ENABLE_PHRASE in stderr.written
    assert ui_automation_status(case.config) == {"enabled": True, "mode": "focus"}
    monkeypatch.setattr("sys.stdin", Terminal(tty=False))
    assert main(["--state-dir", str(case.config.state_dir), "ui-automation", "off"]) == 0  # No terminal needed.
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": False, "mode": "background"}}


def strings_in(value):
    """Every string in a JSON-like value, keys included."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings_in(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings_in(item)
    elif isinstance(value, str):
        yield value


def test_probe_output_holds_only_role_and_action_names(tmp_path):
    import re
    from wechat_bridge.ui_automation import probe
    case, _ = enabled_case(tmp_path, "background")
    leaky = "\n".join(["windows:2", "R:AXWindow", "R:AXGroup", "R:AXGroup", "A:AXPress", "R:AXButton",
                       "R:Fictional group", "A:AXPress now", "R:AX secret", "A:AXRaise\textra", "plain message text",
                       "R:AXStaticText", "A:" + "AX" + "x" * 60])
    result = probe(case.config, runner=Runner(leaky))
    assert result == {"window_on_current_space": True, "windows": 2, "elements": 5,
                      "roles": {"AXButton": 1, "AXGroup": 2, "AXStaticText": 1, "AXWindow": 1},
                      "actions": {"AXPress": 1}, "dropped_lines": 6}
    keys = {"window_on_current_space", "windows", "elements", "roles", "actions", "dropped_lines"}
    for text in strings_in(result):
        assert text in keys or re.fullmatch(r"AX[A-Za-z]{1,48}", text), text
    assert "Fictional" not in json.dumps(result) and "message" not in json.dumps(result)


def test_probe_counts_are_exact(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _ = enabled_case(tmp_path, "background")
    result = probe(case.config, runner=Runner("windows:1\nR:AXWindow\nR:AXGroup\nR:AXGroup\nA:AXPress\nR:secret"))
    assert result == {"window_on_current_space": True, "windows": 1, "elements": 3,
                      "roles": {"AXGroup": 2, "AXWindow": 1}, "actions": {"AXPress": 1}, "dropped_lines": 1}


def test_probe_without_a_window_on_this_space(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _ = enabled_case(tmp_path, "background")
    result = probe(case.config, runner=Runner("windows:0"))
    assert result["window_on_current_space"] is False and result["roles"] == {} and result["elements"] == 0


def test_probe_is_off_with_the_switch_and_maps_permission(tmp_path):
    from wechat_bridge.ui_automation import probe, set_ui_automation
    case, _ = enabled_case(tmp_path, "background")
    assert code_of(lambda: probe(case.config, runner=Runner("accessibility_permission"))) == "ui_automation_permission_missing"
    set_ui_automation(case.config, False)
    runner = Runner("windows:1")
    assert code_of(lambda: probe(case.config, runner=runner)) == "ui_automation_disabled" and runner.calls == []


def test_probe_script_is_read_only():
    from wechat_bridge.ui_automation import PROBE_SCRIPT
    text = "\n".join(PROBE_SCRIPT)
    for forbidden in ("perform action", "set value", "keystroke", "key code", "frontmost", "activate",
                      "description", "title", "value of", "AXPlaceholderValue", "static text", "name of k"):
        assert forbidden not in text, forbidden
    assert text.count("name of every action") == 1 and "role of (contents of k)" in text
