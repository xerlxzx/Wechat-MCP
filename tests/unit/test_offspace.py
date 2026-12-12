"""The offspace reveal path against a fake Accessibility layer: one press, confirmed, one code per failure."""
import json
import os
import re
from pathlib import Path

import pytest

from tests.integration.test_mcp_service import service_case
from wechat_bridge import macos_ax, offspace
from wechat_bridge.core.errors import BridgeError

NAME = "Fictional group"
WECHAT_PID = 4242
# Synthetic row texts. None of them may reach a result, an error or stdout.
PRIVATE_TEXTS = ("Synthetic Alice", "preview one", "Synthetic Bob", "latest synthetic preview", "draft text")


class El:
    """One fake Accessibility element."""
    def __init__(self, role, *children, subrole=None, value=None, title=None, description=None,
                 actions=(), size=None, label=""):
        self.role, self.children, self.subrole = role, list(children), subrole
        self.value, self.title, self.description = value, title, description
        self.actions, self.size, self.label = list(actions), size, label


def row(text, label=""):
    return El("AXStaticText", value=text, actions=("AXPress", "AXShowMenu"), label=label)


def main_window(*rows, list_width=260.0):
    """A main window: sidebar buttons, the recent-chat list at the side, and a chat pane with a message box."""
    sidebar = El("AXGroup", *[El("AXButton", actions=("AXPress",)) for _ in range(4)])
    recent = El("AXList", *rows, size=(list_width, 600.0), label="recent")
    pane = El("AXGroup", El("AXStaticText", value="Synthetic Alice"),
              El("AXTextArea", value="draft text " + NAME, label="message_box"))
    return El("AXWindow", El("AXSplitGroup", sidebar, recent, pane), subrole="AXStandardWindow",
              title="WeChat", size=(1000.0, 700.0), label="main")


def chat_window(header, label="chat"):
    """A standalone chat window: a header, a wide message list with pressable rows, and a message box."""
    messages = El("AXList", row(NAME + "\nlatest synthetic preview"), row("Synthetic Bob"), size=(580.0, 500.0))
    return El("AXWindow", El("AXStaticText", value=header), messages, El("AXTextArea", value="draft text"),
              subrole="AXStandardWindow", size=(600.0, 700.0), label=label)


def standard_rows():
    return [row("Synthetic Alice\npreview one"), row(NAME + "\nlatest synthetic preview", label="target"),
            row("Synthetic Bob")]


class Clock:
    def __init__(self, step=0.0):
        self.now, self.step = 0.0, step

    def __call__(self):
        self.now += self.step
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeAX:
    """Records every call. It offers reads and press only, like the real layer."""
    def __init__(self, windows, *, private=True, trusted=True, pids=(WECHAT_PID,), front=(100, 100),
                 press_result=0, on_press=None, clock=None):
        self.windows, self.private, self.is_trusted, self.pids = dict(windows), private, trusted, list(pids)
        self.front, self.press_result, self.on_press, self.clock = list(front), press_result, on_press, clock
        self.calls, self.presses, self.reads = [], [], []

    def private_api_available(self):
        self.calls.append("private_api_available")
        return self.private

    def trusted(self):
        self.calls.append("trusted")
        return self.is_trusted

    def app_pids(self, bundle_id):
        self.calls.append("app_pids")
        assert bundle_id == "com.tencent.xinWeChat"
        return self.pids

    def frontmost_pid(self):
        self.calls.append("frontmost_pid")
        return self.front.pop(0) if self.front else None

    def element(self, pid, element_id):
        assert pid == WECHAT_PID
        if self.clock is not None:
            self.clock.now += self.clock.step
        return self.windows.get(element_id)

    def attribute(self, element, name):
        assert name in macos_ax.ATTRIBUTES, name
        self.reads.append((element.label, element.role, name))
        return {"AXRole": element.role, "AXSubrole": element.subrole, "AXChildren": element.children,
                "AXValue": element.value, "AXTitle": element.title, "AXDescription": element.description,
                "AXSize": element.size}.get(name)

    def action_names(self, element):
        return element.actions

    def press(self, element):
        self.calls.append("press")
        self.presses.append(element)
        if self.on_press:
            self.on_press(self)
        return self.press_result


def run(ax, name=NAME, clock=None):
    clock = clock or Clock()
    return offspace.reveal_offspace(name, ax, clock=clock, sleep=clock.sleep)


def error_of(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.public_dict()


def opens_new_window(header=NAME + " (3)"):
    def on_press(ax):
        ax.windows[7] = chat_window(header, label="new")
    return on_press


def offspace_case(tmp_path):
    from wechat_bridge.ui_automation import set_ui_automation
    case, service = service_case(tmp_path)
    set_ui_automation(case.config, True, "offspace")
    message = service.queries.search_messages("Known message")["items"][0]
    return case, message["message_id"]


def test_reveal_presses_the_one_row_and_confirms_the_new_window(tmp_path):
    from wechat_bridge.ui_automation import reveal
    case, message_id = offspace_case(tmp_path)
    ax = FakeAX({50: main_window(*standard_rows())}, on_press=opens_new_window())
    result = reveal(case.config, message_id, ax=ax)
    assert (result["status"], result["confirmed"], result["path"], result["action"]) == \
        ("conversation_opened", True, "offspace", "press")
    assert result["new_window"] is True and result["focus_changed"] is False
    assert result["conversation_name"] == NAME and "one more chat window" in result["next_step"]
    assert [element.label for element in ax.presses] == ["target"] and ax.calls.count("press") == 1
    text = json.dumps(result)
    assert not any(private in text for private in PRIVATE_TEXTS)


def test_a_chat_that_already_has_a_window_is_confirmed_without_a_new_one():
    ax = FakeAX({50: main_window(*standard_rows()), 60: chat_window(NAME, label="existing")})
    assert run(ax) == {"new_window": False, "focus_changed": False}
    assert [element.label for element in ax.presses] == ["target"]


def test_the_wide_message_list_of_a_chat_window_is_never_a_candidate():
    # The chat window's message list also has pressable rows that start with the name.
    ax = FakeAX({50: main_window(*standard_rows()), 60: chat_window("Synthetic Bob")}, on_press=opens_new_window(NAME))
    assert run(ax)["new_window"] is True
    assert [element.label for element in ax.presses] == ["target"]


def test_only_reads_and_one_press_reach_the_layer_and_the_message_box_is_never_read():
    ax = FakeAX({50: main_window(*standard_rows())}, on_press=opens_new_window())
    run(ax)
    assert set(ax.calls) == {"private_api_available", "trusted", "app_pids", "frontmost_pid", "press"}
    assert ax.calls.count("press") == 1
    # Editable controls: only their role and children are read, never a label or value.
    box_reads = {name for label, role, name in ax.reads if role == "AXTextArea"}
    assert box_reads <= {"AXRole", "AXChildren"}
    # The layer offers no setter, raise, move, close or key method at all.
    for layer in (FakeAX, macos_ax.MacAX):
        public = {name for name in dir(layer) if not name.startswith("_")}
        assert public <= {"private_api_available", "trusted", "app_pids", "frontmost_pid", "element", "attribute",
                          "action_names", "press"}, public


def test_the_real_layer_can_only_press():
    source = Path(macos_ax.__file__).read_text(encoding="utf-8")
    for forbidden in ("SetAttributeValue", "AXRaise", "kAXRaise", "AXMain", "AXFocused\"", "CGEvent", "PostKeyboard",
                      "AXPosition", "activateWithOptions", "AXClose", "AXMinimized"):
        assert forbidden not in source, forbidden
    assert source.count("self._perform(") == 1 and 'PRESS = "AXPress"' in source
    assert "self._perform(element.pointer, self._name(PRESS))" in source


@pytest.mark.parametrize("ax,expected", [
    (FakeAX({}, private=False), {"error": "ui_automation_unavailable", "reason": "private_api_missing"}),
    (FakeAX({}, trusted=False), {"error": "ui_automation_permission_missing"}),
    (FakeAX({}, pids=()), {"error": "wechat_window_unavailable", "reason": "wechat_not_running"}),
    (FakeAX({}, pids=(WECHAT_PID, 4343)), {"error": "wechat_window_unavailable", "reason": "wechat_process_ambiguous"}),
    (FakeAX({}), {"error": "wechat_window_unavailable", "reason": "window_not_found"}),
    (FakeAX({50: El("AXWindow", El("AXGroup"), subrole="AXStandardWindow", size=(1000.0, 700.0))}),
     {"error": "ui_automation_unverified", "reason": "chat_list_not_found"}),
    (FakeAX({50: main_window(*standard_rows(), list_width=900.0)}),
     {"error": "ui_automation_unverified", "reason": "chat_list_not_found"}),
    (FakeAX({50: main_window(El("AXStaticText", value=NAME))}),
     {"error": "ui_automation_unverified", "reason": "chat_list_not_found"}),
    (FakeAX({50: main_window(*standard_rows()), 51: main_window(*standard_rows())}),
     {"error": "ui_automation_unverified", "reason": "main_window_ambiguous"}),
    (FakeAX({50: main_window(row("Synthetic Alice"), row(NAME.lower()), row("x " + NAME))}),
     {"error": "ui_automation_unverified", "reason": "chat_not_in_recent_list"}),
    (FakeAX({50: main_window(row(NAME), row(NAME + "\tpreview"))}),
     {"error": "ui_automation_unverified", "reason": "row_ambiguous"}),
    (FakeAX({50: main_window(row(NAME + "\npreview"), row(NAME + "ie\npreview"))}),
     {"error": "ui_automation_unverified", "reason": "row_ambiguous"}),
])
def test_each_failure_before_the_press_has_its_own_code_and_presses_nothing(ax, expected):
    assert error_of(lambda: run(ax)) == expected
    assert ax.presses == []


def test_a_window_that_is_not_a_standard_window_is_ignored():
    dialog = main_window(*standard_rows())
    dialog.subrole = "AXDialog"
    ax = FakeAX({50: dialog})
    assert error_of(lambda: run(ax)) == {"error": "wechat_window_unavailable", "reason": "window_not_found"}


def test_rows_inside_editable_controls_are_never_candidates():
    box = El("AXTextArea", value=NAME, actions=("AXPress",), label="box_row")
    ax = FakeAX({50: main_window(box, row("Synthetic Alice"))})
    assert error_of(lambda: run(ax)) == {"error": "ui_automation_unverified", "reason": "chat_not_in_recent_list"}
    assert ax.presses == []


def test_the_name_matches_in_nfc_and_a_row_label_in_a_child():
    composed, decomposed = "Café synthetic", "Café synthetic"
    nested = El("AXGroup", El("AXStaticText", value=decomposed + "\npreview"), actions=("AXPress",), label="target")
    ax = FakeAX({50: main_window(row("Synthetic Alice"), nested)}, on_press=opens_new_window(decomposed))
    assert run(ax, name=composed)["new_window"] is True
    assert [element.label for element in ax.presses] == ["target"]


def test_a_timed_out_press_that_opened_the_chat_is_confirmed():
    ax = FakeAX({50: main_window(*standard_rows())}, press_result=-25204, on_press=opens_new_window())
    assert run(ax) == {"new_window": True, "focus_changed": False}
    assert ax.calls.count("press") == 1


def test_confirmation_survives_renumbered_windows():
    # Element ids are not creation ordered: the new window may take an id the main window had.
    def on_press(ax):
        ax.windows = {7: ax.windows[50], 50: chat_window(NAME, label="new")}
    ax = FakeAX({50: main_window(*standard_rows())}, on_press=on_press)
    assert run(ax)["new_window"] is True


def test_an_existing_window_that_moves_to_a_new_id_is_not_a_new_window():
    def on_press(ax):
        ax.windows = {50: ax.windows[50], 61: ax.windows[60]}
    ax = FakeAX({50: main_window(*standard_rows()), 60: chat_window(NAME, label="existing")}, on_press=on_press)
    assert run(ax) == {"new_window": False, "focus_changed": False}


@pytest.mark.parametrize("result,expected", [
    (1, {"error": "ui_automation_failed", "reason": "press_failed"}),
    (-25200, {"error": "ui_automation_failed", "reason": "press_failed"}),
    (-25204, {"error": "ui_automation_unverified", "reason": "press_not_confirmed"}),
    (-25211, {"error": "ui_automation_permission_missing"}),
])
def test_a_press_error_has_its_own_code_and_is_never_retried(result, expected):
    ax = FakeAX({50: main_window(*standard_rows())}, press_result=result)
    assert error_of(lambda: run(ax)) == expected
    assert ax.calls.count("press") == 1


def test_a_slow_scan_is_a_timeout_before_any_press():
    clock = Clock()
    clock.step = 0.001  # 4000 ids at 1 ms each pass the 2 s scan limit.
    ax = FakeAX({3999: main_window(*standard_rows())}, clock=clock)
    assert error_of(lambda: run(ax, clock=clock)) == {"error": "ui_automation_timeout"}
    assert ax.presses == []


def test_no_window_with_the_name_is_not_confirmed_and_the_press_is_not_repeated():
    clock = Clock()
    ax = FakeAX({50: main_window(*standard_rows())})
    assert error_of(lambda: run(ax, clock=clock)) == {"error": "ui_automation_unverified", "reason": "open_not_confirmed"}
    assert ax.calls.count("press") == 1
    assert clock.now >= offspace.CONFIRM_SECONDS


def test_a_new_window_for_another_chat_is_not_confirmed():
    ax = FakeAX({50: main_window(*standard_rows())}, on_press=opens_new_window("Synthetic Bob"))
    assert error_of(lambda: run(ax)) == {"error": "ui_automation_unverified", "reason": "open_not_confirmed"}


def test_a_row_that_changes_before_the_press_is_refused_and_nothing_is_pressed(monkeypatch):
    ax = FakeAX({50: main_window(*standard_rows())})
    original = offspace._Session.leading_text
    reads = []

    def changing(session, element):
        text = original(session, element)
        if element.label == "target":
            reads.append(text)
            if len(reads) > 1:
                return "Synthetic Bob"  # The list moved: this row now shows another chat.
        return text
    monkeypatch.setattr(offspace._Session, "leading_text", changing)
    assert error_of(lambda: run(ax)) == {"error": "ui_automation_unverified", "reason": "chat_not_in_recent_list"}
    assert len(reads) == 2 and ax.presses == []


def test_the_main_window_header_never_confirms():
    # The chat pane of the main window may show the name; only a separate chat window confirms.
    window = main_window(*standard_rows())
    window.children[0].children[2].children[0].value = NAME
    ax = FakeAX({50: window})
    assert error_of(lambda: run(ax)) == {"error": "ui_automation_unverified", "reason": "open_not_confirmed"}


def test_a_window_that_appears_late_is_confirmed():
    clock = Clock()
    ax = FakeAX({50: main_window(*standard_rows())})
    original = ax.element

    def element(pid, element_id):
        if clock.now >= 1.0 and 7 not in ax.windows:
            ax.windows[7] = chat_window(NAME, label="new")
        return original(pid, element_id)
    ax.element = element
    assert run(ax, clock=clock)["new_window"] is True


def test_a_change_of_the_front_app_is_reported_and_nothing_is_pressed_again():
    ax = FakeAX({50: main_window(*standard_rows())}, front=(100, 200), on_press=opens_new_window())
    assert run(ax) == {"new_window": True, "focus_changed": True}
    assert ax.calls.count("press") == 1


def test_an_unknown_front_app_is_not_a_change():
    ax = FakeAX({50: main_window(*standard_rows())}, front=(None, 200), on_press=opens_new_window())
    assert run(ax)["focus_changed"] is False


def test_errors_carry_no_row_text(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    case, message_id = offspace_case(tmp_path)
    for windows, on_press in (({50: main_window(row(NAME), row(NAME + "\nlatest synthetic preview"))}, None),
                              ({50: main_window(*standard_rows())}, None),
                              ({50: main_window(*standard_rows())}, opens_new_window())):
        ax = FakeAX(windows, on_press=on_press)
        monkeypatch.setattr(offspace, "system_layer", lambda ax=ax: ax)
        main(["--state-dir", str(case.config.state_dir), "reveal", message_id])
        out = capsys.readouterr()
        assert not any(private in out.out + out.err for private in PRIVATE_TEXTS)
        assert "Synthetic" not in out.out + out.err


def test_cli_turns_on_the_offspace_mode(tmp_path, capsys, monkeypatch):
    from wechat_bridge import ui_automation
    from wechat_bridge.cli import main
    from wechat_bridge.ui_automation import ui_automation_status
    confirmed = []  # The typed confirmation: tests/unit/test_ui_automation.py.
    monkeypatch.setattr(ui_automation, "confirm_ui_automation", confirmed.append)
    case, _ = service_case(tmp_path)
    state = ["--state-dir", str(case.config.state_dir)]
    assert main(state + ["ui-automation", "on", "--mode", "offspace"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": True, "mode": "offspace"}}
    assert ui_automation_status(case.config) == {"enabled": True, "mode": "offspace"}
    assert main(state + ["ui-automation", "off"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ui_automation": {"enabled": False, "mode": "background"}}
    assert confirmed == ["offspace"]


def test_reveal_is_off_by_default_and_never_reaches_the_layer(tmp_path):
    from wechat_bridge.ui_automation import reveal
    case, service = service_case(tmp_path)
    message_id = service.queries.search_messages("Known message")["items"][0]["message_id"]
    ax = FakeAX({50: main_window(*standard_rows())})
    assert error_of(lambda: reveal(case.config, message_id, ax=ax)) == {"error": "ui_automation_disabled"}
    assert ax.calls == [] and ax.reads == []


def strings_in(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings_in(item)
    elif isinstance(value, str):
        yield value


def test_probe_reports_shapes_only_and_presses_nothing(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _ = offspace_case(tmp_path)
    ax = FakeAX({50: main_window(*standard_rows()), 60: chat_window(NAME)})
    result = probe(case.config, offspace=True, ax=ax)
    assert ax.presses == [] and "press" not in ax.calls
    assert result["windows"] == 2 and result["main_window_candidates"] == 1
    main, chat = result["window_details"]
    assert (main["recent_chat_list"], main["side_column"], main["rows"], main["rows_with_separator"]) == (True, True, 3, 2)
    assert (chat["recent_chat_list"], chat["side_column"], chat["pressable_lists"]) == (False, False, 1)
    assert main["roles"]["AXList"] == 1 and main["actions"]["AXPress"] >= 3
    keys = {"windows", "main_window_candidates", "window_details", "elements", "roles", "actions", "dropped",
            "lists", "pressable_lists", "side_column", "rows", "rows_with_text", "rows_with_separator",
            "recent_chat_list"}
    keys |= {"row_characters", "window_size_known", "list_size_known"}
    assert main["row_characters"] == {"U+000A": 2, "U+0020": 3} and chat["row_characters"] == {"U+000A": 1, "U+0020": 2}
    assert (main["window_size_known"], main["list_size_known"]) == (True, True)
    for text in strings_in(result):
        assert text in keys or re.fullmatch(r"AX[A-Za-z]{1,48}|U\+[0-9A-F]{4,6}", text), text
    assert not any(private in json.dumps(result) for private in PRIVATE_TEXTS + (NAME,))


def test_probe_offspace_needs_the_switch(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _ = service_case(tmp_path)
    ax = FakeAX({50: main_window(*standard_rows())})
    assert error_of(lambda: probe(case.config, offspace=True, ax=ax)) == {"error": "ui_automation_disabled"}
    assert ax.calls == []


def test_the_default_layer_is_refused_in_tests():
    with pytest.raises(AssertionError):
        offspace.reveal_offspace(NAME)


def test_token_layout_is_twenty_bytes():
    import struct
    token = struct.pack(macos_ax.TOKEN_FORMAT, WECHAT_PID, 0, macos_ax.TOKEN_MAGIC, 1234)
    assert len(token) == 20 and token[8:12] == b"ococ" and token[:4] == WECHAT_PID.to_bytes(4, "little")


def test_real_layer_reads_only_this_process():
    # Read-only checks of the ctypes binding: no WeChat process, no window, no action.
    layer = macos_ax.MacAX()
    assert isinstance(layer.private_api_available(), bool) and isinstance(layer.trusted(), bool)
    assert layer.app_pids("org.example.synthetic-missing-app") == []
    element = layer.element(os.getpid(), 1) if layer.private_api_available() else None
    if element is not None:
        assert layer.attribute(element, "AXSubrole") is None
        with pytest.raises(ValueError):
            layer.attribute(element, "AXFocused")


def test_real_layer_converts_strings_arrays_booleans_and_sizes():
    # Values built in this process only: the conversions that every real read goes through.
    import ctypes
    layer = macos_ax.MacAX()
    cf = ctypes.CDLL(macos_ax.CORE_FOUNDATION)
    ax = ctypes.CDLL(macos_ax.APPLICATION_SERVICES)
    text = layer._string_create(None, "Caf\u00e9 synthetic".encode("utf-8"), macos_ax.UTF8)
    assert layer._convert(text) == "Caf\u00e9 synthetic"
    create_array = cf.CFArrayCreate
    create_array.restype, create_array.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                                                      ctypes.c_long, ctypes.c_void_p]
    items = (ctypes.c_void_p * 2)(layer._string_create(None, b"AXPress", macos_ax.UTF8),
                                  layer._string_create(None, b"AXShowMenu", macos_ax.UTF8))
    callbacks = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeArrayCallBacks"))
    array = create_array(None, items, 2, callbacks)
    for item in items:
        layer._release(item)
    assert layer._convert(array) == ["AXPress", "AXShowMenu"]
    true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue").value
    assert layer._convert(layer._retain(true)) is True
    create_value = ax.AXValueCreate
    create_value.restype, create_value.argtypes = ctypes.c_void_p, [ctypes.c_uint32, ctypes.c_void_p]
    size = macos_ax._CGPair(260.0, 600.0)
    assert layer._convert(create_value(macos_ax.AX_SIZE, ctypes.byref(size))) == (260.0, 600.0)


def alice_window(*rows):
    return {50: main_window(*rows)}


@pytest.mark.parametrize("rows", [
    [row("Synthetic Alice Smith\npreview")],
    [row("Synthetic Alice\npreview", label="target"), row("Synthetic Alice Smith\npreview")],
    [row("Synthetic Alice Smith"), row("Synthetic Alice", label="target")],
    [row("Synthetic Alice\tpreview"), row("Synthetic Alice\npreview")],
    [row("Synthetic Alice"), row("Synthetic Alice")],
])
def test_a_name_that_starts_another_row_or_repeats_is_refused(rows):
    # "Alice" must never open "Alice Smith": a space is not a separator, and any longer row stops the helper.
    ax = FakeAX(alice_window(*rows), on_press=opens_new_window("Synthetic Alice"))
    assert error_of(lambda: run(ax, name="Synthetic Alice")) == {"error": "ui_automation_unverified",
                                                                  "reason": "row_ambiguous"}
    assert ax.presses == []


@pytest.mark.parametrize("text", ["Synthetic Alice", "Synthetic Alice\tpreview", "Synthetic Alice\npreview 12:00",
                                  "Synthetic Alice\r\npreview"])
def test_the_exact_name_or_the_name_and_a_line_break_or_tab_matches(text):
    ax = FakeAX(alice_window(row("Synthetic Bob"), row(text, label="target")),
                on_press=opens_new_window("Synthetic Alice"))
    assert run(ax, name="Synthetic Alice")["new_window"] is True
    assert [element.label for element in ax.presses] == ["target"]


def test_the_name_label_element_is_matched_alone():
    # The row's own text joins name, preview and time with spaces; its first child is the name label.
    structured = El("AXGroup", El("AXStaticText", value="Synthetic Alice"), El("AXStaticText", value="preview one"),
                    value="Synthetic Alice preview one 12:00", actions=("AXPress",), label="target")
    longer = El("AXGroup", El("AXStaticText", value="Synthetic Alice Smith"), actions=("AXPress",))
    ax = FakeAX(alice_window(structured, row("Synthetic Bob")), on_press=opens_new_window("Synthetic Alice"))
    assert run(ax, name="Synthetic Alice")["new_window"] is True
    assert [element.label for element in ax.presses] == ["target"]
    ax = FakeAX(alice_window(structured, longer), on_press=opens_new_window("Synthetic Alice"))
    assert error_of(lambda: run(ax, name="Synthetic Alice"))["reason"] == "row_ambiguous"
    assert ax.presses == []
