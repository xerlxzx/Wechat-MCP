"""fetch against a fake Accessibility layer: one row press, one download press, a live read confirms the file."""
import json
import re

import pytest

from tests.integration.test_mcp_service import attachment_id, service_case
from tests.unit.test_offspace import (NAME, PRIVATE_TEXTS, Clock, El, FakeAX, error_of, main_window, row,
                                      standard_rows, strings_in)
from wechat_bridge import ax_fetch, offspace
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.core.next_action import for_error

FILE_NAME = "test.bin"  # The synthetic file of the proof fixture.
CARD_TEXTS = ("4 B", "Synthetic caption")


def button(text, label="", role="AXButton", **attributes):
    return El(role, description=text, actions=("AXPress",), label=label, **attributes)


def card(*controls, name=FILE_NAME, label="card"):
    """A file bubble: the name, the size and its controls. The bubble itself is pressable (it opens the file)."""
    return El("AXGroup", El("AXStaticText", value=name), El("AXStaticText", value="4 B"), *controls,
              actions=("AXPress",), label=label)


def download_card(**kwargs):
    return card(button("Download", label="download"), **kwargs)


def file_window(*rows, header=NAME, label="chat", lists=1):
    message_lists = [El("AXList", *rows, size=(580.0, 500.0)) for _ in range(lists)]
    return El("AXWindow", El("AXStaticText", value=header), *message_lists, El("AXTextArea", value="draft text"),
              subrole="AXStandardWindow", size=(600.0, 700.0), label=label)


def text_row(text):
    return El("AXGroup", El("AXStaticText", value=text), label="text")


class StepAX(FakeAX):
    """FakeAX with one press result and one callback per press, in order."""
    def __init__(self, windows, *, results=(0, 0), callbacks=(), **kwargs):
        super().__init__(windows, **kwargs)
        self.results, self.callbacks = list(results), list(callbacks)

    def press(self, element):
        self.calls.append("press")
        self.presses.append(element)
        if self.callbacks:
            callback = self.callbacks.pop(0)
            if callback:
                callback(self)
        return self.results.pop(0) if self.results else 0


def fetch_case(tmp_path, mode="offspace", local=False):
    from wechat_bridge.ui_automation import set_ui_automation
    case, service = service_case(tmp_path)
    set_ui_automation(case.config, True, mode)
    aid = attachment_id(service, "file")
    path = case.config.account_root / "msg/file/2023-11" / FILE_NAME
    if not local:
        path.unlink()
    return case, aid, path


def opens(*rows, **kwargs):
    def callback(ax):
        ax.windows[7] = file_window(*rows, label="new", **kwargs)
    return callback


def writes(path, data=b"test"):
    def callback(ax):
        path.write_bytes(data)
    return callback


def run_fetch(case, aid, ax, clock=None, **kwargs):
    clock = clock or Clock()
    return ax_fetch.fetch(case.config, aid, ax=ax, clock=clock, sleep=clock.sleep, **kwargs)


def labels(ax):
    return [element.label for element in ax.presses]


def test_fetch_presses_the_row_then_the_one_download_control_and_confirms_the_file(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())},
                callbacks=(opens(text_row("Synthetic caption"), download_card()), writes(path)))
    result = run_fetch(case, aid, ax)
    assert (result["status"], result["confirmed"], result["action"], result["availability"]) == \
        ("downloaded", True, "press", "original_available")
    assert (result["kind"], result["path"], result["attachment_id"]) == ("file", "offspace", aid)
    assert result["new_window"] is True and result["focus_changed"] is False
    assert result["content_trust"] == "untrusted_external" and "marked read" in result["next_step"]
    assert labels(ax) == ["target", "download"]
    text = json.dumps(result)
    assert FILE_NAME not in text and not any(private in text for private in PRIVATE_TEXTS + CARD_TEXTS)


def test_only_reads_and_two_presses_reach_the_layer_and_the_message_box_is_never_read(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    run_fetch(case, aid, ax)
    assert set(ax.calls) == {"private_api_available", "trusted", "app_pids", "frontmost_pid", "press"}
    assert ax.calls.count("press") == 2
    assert {name for label, role, name in ax.reads if role == "AXTextArea"} <= {"AXRole", "AXChildren"}


def test_an_existing_chat_window_is_used_and_reported(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows()), 60: file_window(download_card(), label="existing")},
                callbacks=(None, writes(path)))
    assert run_fetch(case, aid, ax)["new_window"] is False
    assert labels(ax) == ["target", "download"]


@pytest.mark.parametrize("text", [FILE_NAME, FILE_NAME + "\n4 B", FILE_NAME + "\t4 B", FILE_NAME + "\r\n4 B"])
def test_a_label_that_is_the_file_name_or_the_name_and_a_line_break_or_tab_matches(tmp_path, text):
    case, aid, path = fetch_case(tmp_path)
    one_text = El("AXGroup", El("AXStaticText", value=text), button("Download", label="download"))
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(one_text), writes(path)))
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert labels(ax) == ["target", "download"]


@pytest.mark.parametrize("text,expected", [
    # The offspace rule: U+2028 and U+2029 are never separators, so the label only starts with the name.
    (FILE_NAME + "\u2028", {"error": "ui_element_ambiguous", "reason": "file_row_ambiguous"}),
    (FILE_NAME + "\u20284 B", {"error": "ui_element_ambiguous", "reason": "file_row_ambiguous"}),
    (FILE_NAME + "\u2029", {"error": "ui_element_ambiguous", "reason": "file_row_ambiguous"}),
    (FILE_NAME + " 4 B", {"error": "ui_element_ambiguous", "reason": "file_row_ambiguous"}),
    ("Synthetic Bob\n" + FILE_NAME, {"error": "ui_element_not_found", "reason": "file_not_in_loaded_messages"}),
    ("Synthetic Bob\u2028" + FILE_NAME, {"error": "ui_element_not_found", "reason": "file_not_in_loaded_messages"}),
])
def test_a_label_with_a_unicode_separator_or_a_space_after_the_name_never_matches(tmp_path, text, expected):
    case, aid, _ = fetch_case(tmp_path)
    one_text = El("AXGroup", El("AXStaticText", value=text), button("Download", label="download"))
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(one_text),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == expected
    assert labels(ax) == ["target"]


@pytest.mark.parametrize("label", ["Download\u2028", "Download\u2029", "\u2028Download", "Download ", "Download\n"])
def test_a_control_label_that_differs_by_a_separator_is_not_a_download_control(tmp_path, label):
    case, aid, _ = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(card(button(label))),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "download_control_missing"}
    assert labels(ax) == ["target"]


def test_the_package_and_test_source_hold_no_literal_invisible_separators():
    # Commit 3255f4f: a literal U+2028 read as a space in review. Separators are written as escapes only,
    # in the package and in the tests.
    from pathlib import Path
    import unicodedata
    import wechat_bridge
    roots = (Path(wechat_bridge.__file__).parent, Path(__file__).resolve().parents[1])
    # Every format character (Cf) and line or paragraph separator (Zl, Zp) is invisible in review.
    found = [(path.name, f"U+{ord(c):04X}") for root in roots for path in root.rglob("*")
             if path.is_file() and path.suffix in (".py", ".swift")
             for c in set(path.read_text(encoding="utf-8")) if unicodedata.category(c) in ("Cf", "Zl", "Zp")]
    assert found == []


def test_the_file_name_matches_in_nfc():
    composed, decomposed = "Café.pdf", "Café.pdf"
    session = offspace._Session(FakeAX({}), Clock(), Clock().sleep)
    assert ax_fetch._row_match(session, card(name=decomposed), ax_fetch._nfc(composed)) == (True, False)


@pytest.mark.parametrize("rows,expected", [
    ((text_row("Synthetic caption"),), {"reason": "file_not_in_loaded_messages", "error": "ui_element_not_found"}),
    ((card(name=FILE_NAME.upper()),), {"reason": "file_not_in_loaded_messages", "error": "ui_element_not_found"}),
    ((download_card(), download_card(label="other")), {"reason": "file_row_ambiguous", "error": "ui_element_ambiguous"}),
    ((download_card(), text_row(FILE_NAME)), {"reason": "file_row_ambiguous", "error": "ui_element_ambiguous"}),
    ((download_card(), card(name=FILE_NAME + " (1)")), {"reason": "file_row_ambiguous", "error": "ui_element_ambiguous"}),
    ((card(name=FILE_NAME + " 4 B"),), {"reason": "file_row_ambiguous", "error": "ui_element_ambiguous"}),
    ((card(),), {"error": "download_control_missing"}),
    ((card(button("Open")),), {"error": "download_control_missing"}),
    ((card(button("打开"), button("Synthetic caption")),), {"error": "download_control_missing"}),
    ((card(button("Download", role="AXStaticText")),), {"error": "download_control_missing"}),
    ((card(button("download")),), {"error": "download_control_missing"}),
    ((card(button("Download", title="Open")),), {"error": "download_control_missing"}),
    ((card(El("AXButton", description="Download")),), {"error": "download_control_missing"}),
    ((card(button("Download"), button("下载")),), {"reason": "download_control_ambiguous", "error": "ui_element_ambiguous"}),
    ((card(button("Download"), El("AXProgressIndicator")),), {"error": "download_in_progress"}),
    ((card(button("取消")),), {"error": "download_in_progress"}),
    ((card(button("Download"), button("Pause")),), {"error": "download_in_progress"}),
])
def test_each_refusal_in_the_chat_presses_only_the_chat_row(tmp_path, rows, expected):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(*rows),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == expected
    assert labels(ax) == ["target"]
    assert not path.exists()


def padded(*tail, pad=210):
    """A file bubble whose download control comes first and whose later parts lie past ROW_ELEMENTS."""
    return card(button("Download", label="download"), *(El("AXStaticText", value=f"x{i}") for i in range(pad)), *tail)


def nested(leaf, levels):
    for _ in range(levels):
        leaf = El("AXGroup", leaf)
    return leaf


TOO_LARGE = {"error": "ui_element_ambiguous", "reason": "row_too_large"}


@pytest.mark.parametrize("rows", [
    (padded(button("Cancel")),),                                  # a cancel control past the element cap
    (padded(button("Download", label="second")),),                # a second download control past the cap
    (card(button("Download", label="download"), nested(El("AXProgressIndicator"), 7)),),  # progress past the depth
    (download_card(), text_row("Synthetic caption"), El("AXGroup", *(text_row("x") for _ in range(120)))),
])
def test_a_row_too_large_to_read_whole_is_refused_before_the_download_press(tmp_path, rows):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(*rows),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == TOO_LARGE
    assert labels(ax) == ["target"]
    assert not path.exists()


def test_the_row_bounds_are_exact():
    session = offspace._Session(FakeAX({}), Clock(), Clock().sleep)
    # The card holds 3 elements before its controls: itself, the name and the size.
    full = card(*(El("AXStaticText", value=f"x{i}") for i in range(ax_fetch.ROW_ELEMENTS - 3)))
    nodes, truncated = ax_fetch._subtree(session, full)
    assert (len(nodes), truncated) == (ax_fetch.ROW_ELEMENTS, False)
    over = card(*(El("AXStaticText", value=f"x{i}") for i in range(ax_fetch.ROW_ELEMENTS - 2)))
    assert ax_fetch._subtree(session, over)[1] is True
    # The card is at depth 0 and its children at depth 1: a leaf at ROW_DEPTH is read, a child below it is not.
    assert ax_fetch._subtree(session, card(nested(El("AXStaticText"), ax_fetch.ROW_DEPTH - 1)))[1] is False
    assert ax_fetch._subtree(session, card(nested(El("AXStaticText"), ax_fetch.ROW_DEPTH)))[1] is True
    # A message box is never read into, so its children never make a row too large.
    assert ax_fetch._subtree(session, card(nested(El("AXTextArea", El("AXStaticText")), ax_fetch.ROW_DEPTH - 1)))[1] \
        is False


def test_a_row_at_the_bounds_still_downloads(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    # 4 elements of the card and its control, ROW_DEPTH in the chain down to depth ROW_DEPTH, and the rest flat.
    row = card(button("Download", label="download"), nested(El("AXStaticText", value="x"), ax_fetch.ROW_DEPTH - 1),
               *(El("AXStaticText", value=f"x{i}") for i in range(ax_fetch.ROW_ELEMENTS - 4 - ax_fetch.ROW_DEPTH)))
    assert ax_fetch._subtree(offspace._Session(FakeAX({}), Clock(), Clock().sleep), row)[1] is False
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(row), writes(path)))
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert labels(ax) == ["target", "download"]


def contact_sql(case, statement):
    from tests.support.encrypted import Engine
    with Engine(case.config.account_root / "db_storage/contact/contact.db") as writer:
        writer.run(statement)


@pytest.mark.parametrize("statement", [
    "INSERT INTO contact VALUES(4,'fictional-carol','Carol','Fictional group')",   # remark, no chat
    "INSERT INTO contact VALUES(4,'fictional-carol','Fictional group','Carol')",   # nickname, no chat
    "INSERT INTO contact VALUES(4,'fictional-carol','Fictional group ','')",       # a look-alike: trailing space
    "INSERT INTO contact VALUES(4,'fictional-carol','fictional GROUP','')",        # a look-alike: case
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_a_chat_name_that_another_contact_holds_is_refused_before_any_ax_access(tmp_path, statement, dry_run):
    case, aid, path = fetch_case(tmp_path)
    contact_sql(case, statement)
    ax = StepAX({50: main_window(*standard_rows()), 60: file_window(download_card())},
                callbacks=(opens(download_card()), writes(path)))
    assert error_of(lambda: run_fetch(case, aid, ax, dry_run=dry_run)) == \
        {"error": "ui_element_ambiguous", "reason": "chat_name_ambiguous"}
    assert ax.calls == [] and ax.reads == [] and not path.exists()


def test_an_unrelated_contact_does_not_make_the_chat_name_ambiguous(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    contact_sql(case, "INSERT INTO contact VALUES(4,'fictional-carol','Fictional group two','Carol')")
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert labels(ax) == ["target", "download"]


@pytest.mark.parametrize("name", ["Fictional\u202egroup", "Fictional group\u200b", "Fictional\u2028group"])
def test_a_chat_name_with_a_hidden_or_reordering_character_is_refused_before_any_ax_access(tmp_path, name):
    case, aid, path = fetch_case(tmp_path)
    contact_sql(case, f"UPDATE contact SET nick_name='{name}' WHERE username='fictional-room@chatroom'")
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "ui_element_ambiguous", "reason": "chat_name_unsafe"}
    assert ax.calls == [] and ax.reads == [] and not path.exists()


def test_the_pressable_bubble_itself_is_never_pressed_even_with_a_download_label(tmp_path):
    case, aid, _ = fetch_case(tmp_path)
    bubble = El("AXGroup", El("AXStaticText", value=FILE_NAME), description="Download", actions=("AXPress",),
                label="card")
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(bubble),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "download_control_missing"}
    assert labels(ax) == ["target"]


def test_a_control_inside_the_message_box_is_never_read_or_pressed(tmp_path):
    case, aid, _ = fetch_case(tmp_path)
    boxed = card(El("AXTextArea", button("Download", label="boxed"), value=FILE_NAME))
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(boxed),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "download_control_missing"}
    assert labels(ax) == ["target"]


@pytest.mark.parametrize("windows,callbacks,expected", [
    ({50: main_window(*standard_rows()), 60: file_window(download_card())}, (opens(download_card()),),
     {"error": "ui_element_ambiguous", "reason": "chat_window_ambiguous"}),
    ({50: main_window(*standard_rows())}, (opens(download_card(), lists=2),),
     {"error": "ui_element_ambiguous", "reason": "message_list_ambiguous"}),
    ({50: main_window(*standard_rows())}, (opens(lists=1),),
     {"error": "ui_element_not_found", "reason": "message_list_not_found"}),
])
def test_the_chat_window_and_its_message_list_must_be_unique(tmp_path, windows, callbacks, expected):
    case, aid, _ = fetch_case(tmp_path)
    ax = StepAX(windows, callbacks=callbacks)
    assert error_of(lambda: run_fetch(case, aid, ax)) == expected
    assert labels(ax) == ["target"]


def test_a_reveal_refusal_stops_before_any_press(tmp_path):
    case, aid, _ = fetch_case(tmp_path)
    ax = StepAX({50: main_window(row("Synthetic Alice"))})
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "ui_automation_unverified",
                                                           "reason": "chat_not_in_recent_list"}
    assert ax.presses == []


def test_a_row_that_changes_before_the_press_is_refused(tmp_path, monkeypatch):
    case, aid, _ = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()),))
    original, calls = ax_fetch._row_match, []

    def changing(session, element, file_name):
        calls.append(element.label)
        return (False, False) if calls.count("card") > 1 else original(session, element, file_name)
    monkeypatch.setattr(ax_fetch, "_row_match", changing)
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "ui_element_not_found",
                                                           "reason": "file_not_in_loaded_messages"}
    assert labels(ax) == ["target"]


@pytest.mark.parametrize("result,expected", [
    (1, {"error": "ui_automation_failed", "reason": "press_failed"}),
    (-25211, {"error": "ui_automation_permission_missing"}),
])
def test_a_failed_download_press_has_its_own_code_and_is_never_retried(tmp_path, result, expected):
    case, aid, _ = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, results=(0, result), callbacks=(opens(download_card()),))
    assert error_of(lambda: run_fetch(case, aid, ax)) == expected
    assert labels(ax) == ["target", "download"]


def test_a_timed_out_press_still_waits_for_the_file(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, results=(0, -25204),
                callbacks=(opens(download_card()), writes(path)))
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert ax.calls.count("press") == 2


def test_no_file_in_time_is_a_download_timeout_without_a_second_press(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    clock = Clock()
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()),))
    assert error_of(lambda: run_fetch(case, aid, ax, clock=clock)) == {"error": "download_timeout"}
    assert ax.calls.count("press") == 2 and clock.now >= ax_fetch.DOWNLOAD_SECONDS
    assert for_error("download_timeout") == "ask_user"


def test_a_partial_file_is_not_confirmed_and_a_late_file_is(tmp_path, monkeypatch):
    case, aid, path = fetch_case(tmp_path)
    clock = Clock()
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path, b"te")))
    original = ax_fetch._original_state

    def later(config, service, attachment_id):
        if clock.now >= 5.0:
            path.write_bytes(b"test")
        return original(config, service, attachment_id)
    monkeypatch.setattr(ax_fetch, "_original_state", later)
    assert run_fetch(case, aid, ax, clock=clock)["status"] == "downloaded"
    assert clock.now >= 5.0 and ax.calls.count("press") == 2


@pytest.mark.parametrize("code", ["source_busy", "index_building"])
def test_a_busy_source_while_waiting_is_not_yet(tmp_path, monkeypatch, code):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    original, seen = ax_fetch._original_state, []

    def busy_once(config, service, attachment_id):
        seen.append(1)
        if len(seen) == 2:
            raise BridgeError(code)
        return original(config, service, attachment_id)
    monkeypatch.setattr(ax_fetch, "_original_state", busy_once)
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert len(seen) == 3


def test_reads_before_the_press_repeat_while_an_index_builds(tmp_path, monkeypatch):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    original, seen = ax_fetch._original_state, []

    def building_twice(config, service, attachment_id):
        seen.append(service)
        if len(seen) <= 2:
            raise BridgeError("index_building")
        return original(config, service, attachment_id)
    monkeypatch.setattr(ax_fetch, "_original_state", building_twice)
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert len(seen) == 4 and len(set(map(id, seen))) == 1 and ax.calls.count("press") == 2


def test_an_index_that_is_still_building_after_the_press_ends_as_a_download_timeout(tmp_path, monkeypatch):
    case, aid, path = fetch_case(tmp_path)
    clock = Clock()
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    original, seen = ax_fetch._original_state, []

    def building(config, service, attachment_id):
        seen.append(1)
        if len(seen) > 1:
            raise BridgeError("index_building")
        return original(config, service, attachment_id)
    monkeypatch.setattr(ax_fetch, "_original_state", building)
    assert error_of(lambda: run_fetch(case, aid, ax, clock=clock)) == {"error": "download_timeout"}
    assert ax.calls.count("press") == 2 and len(seen) > 2 and for_error("download_timeout") != "call_again"


def test_a_local_original_is_refused_before_the_layer(tmp_path):
    case, aid, _ = fetch_case(tmp_path, local=True)
    ax = StepAX({50: main_window(*standard_rows())})
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "attachment_already_local"}
    assert ax.calls == [] and ax.reads == []


def test_an_image_is_refused_before_the_layer(tmp_path):
    case, _, _ = fetch_case(tmp_path)
    from wechat_bridge.mcp.service import ToolService
    image = attachment_id(ToolService(case.config), "image")
    ax = StepAX({50: main_window(*standard_rows())})
    assert error_of(lambda: run_fetch(case, image, ax)) == {"error": "unsupported_kind"}
    assert ax.calls == [] and ax.reads == []


def test_a_changed_local_file_is_not_fetched_over(tmp_path):
    case, aid, path = fetch_case(tmp_path, local=True)
    path.write_bytes(b"evil")
    ax = StepAX({50: main_window(*standard_rows())})
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "attachment_unavailable"}
    assert ax.calls == []


class NoService:
    def __getattr__(self, name):
        raise AssertionError("the service was used before the switch check")


@pytest.mark.parametrize("enabled,mode,expected", [
    (False, "offspace", {"error": "ui_automation_disabled"}),
    (True, "background", {"error": "ui_automation_unverified", "reason": "mode_not_offspace"}),
    (True, "focus", {"error": "ui_automation_unverified", "reason": "mode_not_offspace"}),
])
def test_the_switch_and_the_mode_are_checked_before_any_read(tmp_path, enabled, mode, expected):
    from wechat_bridge.ui_automation import set_ui_automation
    case, _ = service_case(tmp_path)
    set_ui_automation(case.config, enabled, mode)
    ax = StepAX({50: main_window(*standard_rows())})
    assert error_of(lambda: ax_fetch.fetch(case.config, "attachment_" + "a" * 64, ax=ax, service=NoService())) == expected
    assert ax.calls == [] and ax.reads == []


def test_dry_run_presses_nothing_and_needs_an_open_chat_window(tmp_path):
    case, aid, path = fetch_case(tmp_path)
    ax = StepAX({50: main_window(*standard_rows()), 60: file_window(download_card())})
    result = run_fetch(case, aid, ax, dry_run=True)
    assert (result["status"], result["download_control_found"], result["pressed"]) == ("dry_run", True, False)
    assert ax.presses == [] and "press" not in ax.calls and not path.exists()
    ax = StepAX({50: main_window(*standard_rows())})
    assert error_of(lambda: run_fetch(case, aid, ax, dry_run=True)) == {"error": "ui_element_not_found",
                                                                         "reason": "chat_window_not_found"}
    assert ax.presses == []


def test_cli_fetch_prints_a_code_and_next_action_and_no_text(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    case, aid, path = fetch_case(tmp_path)
    state = ["--state-dir", str(case.config.state_dir)]
    for rows, code, action in (((card(button("Open")),), "download_control_missing", "ask_user"),
                               ((download_card(), download_card()), "ui_element_ambiguous", "ask_user"),
                               ((card(button("Download"), El("AXProgressIndicator")),), "download_in_progress",
                                "retry_later")):
        ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(*rows),))
        monkeypatch.setattr(offspace, "system_layer", lambda ax=ax: ax)
        assert main(state + ["fetch", aid]) == 2
        out = capsys.readouterr().out
        assert json.loads(out)["error"] == code and json.loads(out)["next_action"] == action
        assert FILE_NAME not in out and "Synthetic" not in out and "draft" not in out
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    monkeypatch.setattr(offspace, "system_layer", lambda: ax)
    monkeypatch.setattr(ax_fetch, "DOWNLOAD_POLL_SECONDS", 0.0)
    assert main(state + ["fetch", aid]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "downloaded" and FILE_NAME not in out
    assert main(state + ["fetch", aid]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "attachment_already_local", "next_action": "fix_request"}


def test_every_fetch_code_has_its_action():
    assert {code: for_error(code) for code in (
        "attachment_already_local", "unsupported_kind", "ui_element_not_found", "ui_element_ambiguous",
        "download_control_missing", "download_timeout", "download_in_progress")} == {
        "attachment_already_local": "fix_request", "unsupported_kind": "fix_request",
        "ui_element_not_found": "ask_user", "ui_element_ambiguous": "ask_user",
        "download_control_missing": "ask_user", "download_timeout": "ask_user",
        "download_in_progress": "retry_later"}


def test_the_probe_counts_chat_rows_and_controls_without_text_or_press(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _, _ = fetch_case(tmp_path)
    window = file_window(text_row("Synthetic caption"), download_card(), card(button("Open")),
                         El("AXGroup", El("AXStaticText", value="Synthetic Bob\u2028" + FILE_NAME),
                            button("Download"), El("AXProgressIndicator")))
    ax = FakeAX({50: main_window(*standard_rows()), 60: window})
    result = probe(case.config, chat=True, ax=ax)
    assert ax.presses == [] and "press" not in ax.calls
    assert (result["windows"], result["chat_windows"]) == (2, 1)
    chat = result["chat_window_details"][0]
    assert (chat["lists"], chat["rows"], chat["pressable_rows"]) == (1, 4, 2)
    assert chat["controls"] == {"download": 2, "open": 1, "cancel": 0, "other": 0, "unlabeled": 0}
    assert (chat["rows_with_one_download_control"], chat["rows_in_progress"], chat["rows_too_large"]) == (2, 1, 0)
    assert chat["row_characters"] == {"U+0020": 4, "U+2028": 1}
    keys = {"windows", "chat_windows", "chat_window_details", "elements", "roles", "actions", "lists", "rows",
            "pressable_rows", "row_shapes", "other_row_shapes", "controls", "download", "open", "cancel", "other",
            "unlabeled", "rows_with_one_download_control", "rows_in_progress", "rows_too_large", "row_characters"}
    shape = re.compile(r"(AX[A-Za-z]{1,48}\*\d+\+)*AX[A-Za-z]{1,48}\*\d+;press\*\d+")
    for text in strings_in(result):
        assert text in keys or re.fullmatch(r"AX[A-Za-z]{1,48}|U\+[0-9A-F]{4,6}", text) or shape.fullmatch(text), text
    dumped = json.dumps(result, ensure_ascii=False)
    assert not any(private in dumped for private in PRIVATE_TEXTS + CARD_TEXTS + (NAME, FILE_NAME, "Download", "Open"))


def test_the_probe_counts_rows_too_large_without_text_or_press(tmp_path):
    from wechat_bridge.ui_automation import probe
    case, _, _ = fetch_case(tmp_path)
    window = file_window(download_card(), padded(button("Cancel")),
                         card(button("Download"), nested(El("AXProgressIndicator"), ax_fetch.ROW_DEPTH)))
    ax = FakeAX({50: main_window(*standard_rows()), 60: window})
    chat = probe(case.config, chat=True, ax=ax)["chat_window_details"][0]
    assert (chat["rows"], chat["rows_too_large"]) == (3, 2)
    assert ax.presses == [] and "press" not in ax.calls
    # The same window makes fetch refuse, as the count says.
    case, aid, path = fetch_case(tmp_path / "fetch")
    ax = StepAX({50: main_window(*standard_rows()), 60: window}, callbacks=(None,))
    assert error_of(lambda: run_fetch(case, aid, ax)) == TOO_LARGE
    assert labels(ax) == ["target"] and not path.exists()


def test_cli_probe_chat_needs_the_switch(tmp_path, capsys):
    from wechat_bridge.cli import main
    case, _ = service_case(tmp_path)
    assert main(["--state-dir", str(case.config.state_dir), "ui-automation", "probe", "--chat"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "ui_automation_disabled"


def test_missing_attachments_name_no_command(tmp_path):
    """The read-only result gives the helper state and a docs pointer, never a command that drives WeChat."""
    case, _, _ = fetch_case(tmp_path)
    from wechat_bridge.mcp.service import ToolService
    result = ToolService(case.config).missing_attachments()
    assert result["open_in_wechat"] == {"enabled": True, "mode": "offspace",
                                        "docs": "docs/mcp.md#opening-a-missing-file-in-wechat"}
    assert "wechat-bridge" not in json.dumps(result)


def test_a_file_that_the_databases_declare_missing_is_confirmed_when_wechat_records_it(tmp_path):
    from tests.support.encrypted import Engine
    case, aid, path = fetch_case(tmp_path)
    resources = case.config.account_root / "db_storage/message/message_resource.db"
    with Engine(resources) as writer:
        writer.run("UPDATE MessageResourceDetail SET status=0 WHERE resource_id=4")

    def downloaded(ax):
        # WeChat writes the file, then records it in its resource database.
        path.write_bytes(b"test")
        with Engine(resources) as writer:
            writer.run("UPDATE MessageResourceDetail SET status=1 WHERE resource_id=4")
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), downloaded))
    assert run_fetch(case, aid, ax)["status"] == "downloaded"
    assert labels(ax) == ["target", "download"]


def test_a_file_still_declared_missing_is_not_confirmed(tmp_path):
    from tests.support.encrypted import Engine
    case, aid, path = fetch_case(tmp_path)
    with Engine(case.config.account_root / "db_storage/message/message_resource.db") as writer:
        writer.run("UPDATE MessageResourceDetail SET status=0 WHERE resource_id=4")
    ax = StepAX({50: main_window(*standard_rows())}, callbacks=(opens(download_card()), writes(path)))
    assert error_of(lambda: run_fetch(case, aid, ax)) == {"error": "download_timeout"}
