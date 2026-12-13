"""The send sequence against a fake UiDriver: refusals, ordering, outcome states, log, throttle and blocks.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from contextlib import nullcontext
import json

import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send.driver import PressUncertain, UiError, WindowState
from wechat_bridge.send.log import MAX_PER_HOUR, SendLog, digest
from wechat_bridge.send.recipient import Recipient
from wechat_bridge.send.sender import UNCONFIRMED, Sender, check_text, ui_refusal

CONV = 'conversation_' + 'a' * 64
OTHER = 'conversation_' + 'b' * 64
KEY = b'k' * 32
PID = 4242


class Fake:
    """A scriptable WeChat window. `echo` makes Send append the composer text as a bubble."""
    def __init__(self, title='Alice', count=None, composer='', echo=True, trusted=True, open_title=None, pid=PID):
        self.title, self.count, self.composer, self.echo, self._trusted = title, count, composer, echo, trusted
        self.bubbles = ['older']; self.calls = []; self.send_enabled = True; self.pid = pid; self.pids = []
        self.fail_after_click = False; self.open_title = open_title; self.set_ignored = False; self.press_error = None
        self.proofs = []
        self.scrolled = None      # the bubbles that show while the chat is scrolled up; None: the chat is at its end
        self.scroll_error = None  # the helper could not wheel the chat to its end
        self.untitled = 0         # bubbles without a text (an image), which count toward the 40

    def wechat_pid(self):
        self.calls.append('pid')
        return self.pid
    def trusted(self): return self._trusted
    def activate(self, pid):
        self.pids.append(pid); self.calls.append('activate')
    def open_chat(self, pid, name, kind):
        self.pids.append(pid); self.calls.append('open'); self.title = self.open_title or name
        self._wheel(name, kind)
    def _wheel(self, name, kind):
        """Like the helper: each step that opens, writes or presses wheels the named chat to its end first, in the
        step itself. Another chat is left alone."""
        if self._is(name, kind):
            if self.scroll_error:
                raise self.scroll_error
            self.scrolled = None
    def _visible(self):
        return self.bubbles if self.scrolled is None else self.scrolled
    def state(self, pid):
        self.pids.append(pid)
        return WindowState(self.title, self.count, self.composer, self.send_enabled if self.composer else False,
                           tuple(self._visible()), len(self._visible()) + self.untitled)
    def _is(self, name, kind):
        """Like the helper: the title is the name, and a count label shows exactly for a group."""
        return self.title == name and (self.count is not None) == (kind == 'group')
    def _shows(self, proof):
        """Like the helper: a bubble equals a proof text, and the window shows no more than 40 bubbles."""
        return len(self._visible()) + self.untitled <= 40 and any(bubble in proof for bubble in self._visible())
    def set_composer(self, pid, name, kind, text, proof):
        self.calls.append('set:' + text); self.proofs.append(proof)
        self._wheel(name, kind)
        if self._is(name, kind) and not self._shows(proof):
            raise UiError('chat_unverified')   # like the helper: the open chat shows none of the proof texts
        if not self._is(name, kind) or self.composer != '':
            raise UiError('state_changed')
        if not self.set_ignored:
            self.composer = text
    def clear_composer(self, pid, name, kind, text):
        self.calls.append('clear')
        if not self._is(name, kind) or self.composer != text:
            raise UiError('state_changed')   # like the helper: only our text, in the named chat, is taken out
        self.composer = ''
    def click_send(self, pid, name, kind, text, proof):
        self.calls.append('click'); self.proofs.append(proof)
        if self.press_error:
            raise self.press_error
        self._wheel(name, kind)
        if self._is(name, kind) and not self._shows(proof):
            raise UiError('chat_unverified')   # like the helper: every check runs again in the step that presses
        if not self._is(name, kind) or self.composer != text or not (self.composer and self.send_enabled):
            raise UiError('state_changed')   # like the helper: chat, kind, our text and an active Send, in the same step
        if self.echo:
            self.bubbles.append(self.composer); self.composer = ''
        if self.fail_after_click:
            raise PressUncertain('ui_unavailable')


def build(tmp_path, driver=None, *, name='Alice', kind='direct', count=1, allowed=None, account_error=None, confirm=None, start=1000.0,
          proof=('older',)):
    driver = driver or Fake(count=None if kind == 'direct' else '(3)')
    now = [start]
    log = SendLog(tmp_path, KEY, clock=lambda: now[0])
    checked = []

    def check_allowlist(conversation_id):
        if allowed is not None and conversation_id not in allowed:
            raise BridgeError('refused_recipient_not_allowed')

    def check_account(pid):
        checked.append(pid)
        if account_error:
            raise BridgeError(account_error)

    ticks = iter(range(10 ** 6))
    sender = Sender(driver, log, lambda conversation_id: Recipient(name, kind, count, proof), check_allowlist=check_allowlist,
                    check_account=check_account, lock=nullcontext, confirm=confirm, sleep=lambda s: None,
                    clock=lambda: next(ticks) * 0.5)
    sender.checked = checked
    return sender, driver, log, now


def code(callable_):
    with pytest.raises(BridgeError) as info:
        callable_()
    return info.value.code


def events(log):
    return [json.loads(line) for line in log.path.read_text().splitlines()] if log.path.exists() else []


def test_sent_direct_and_group_chat_in_order_on_the_checked_process(tmp_path):
    sender, driver, log, _ = build(tmp_path)
    # The result names the chat that got the message; the name is text another person chose, so it is marked.
    assert sender.send(CONV, 'Alice', 'hello\nworld') == {
        'state': 'sent', 'evidence': 'window_shows_message', 'next_action': 'none', 'conversation_id': CONV,
        'recipient': {'display_name': 'Alice', 'kind': 'direct'}, 'content_trust': 'untrusted_external'}
    assert driver.calls == ['pid', 'activate', 'open', 'set:hello\nworld', 'click']
    assert sender.checked == [PID] and set(driver.pids) == {PID}
    assert log.blocks() == {}
    sender, driver, *_ = build(tmp_path / 'g', kind='group', name='Team')
    reply = sender.send(CONV, 'Team', 'hi')
    assert reply['state'] == 'sent' and reply['recipient'] == {'display_name': 'Team', 'kind': 'group'}


@pytest.mark.parametrize('text', ['', '   ', 'x' * 2001, 'a\x00b', 'a\rb', 'tab\there', 'del\x7f', 5,
    'c1\x9b', 'nel\x85',                                                     # C1 controls
    'a\u202eb', 'a\u202ab', 'a\u2066b', 'a\u2069b', 'a\u200eb', 'a\u200fb', 'a\u061cb',     # bidi controls
    'a\U000e0001b', 'a\U000e0041b', 'a\U000e007fb',                         # tag characters
    'a\U000e0100b', 'a\U000e01efb',                                         # variation selectors supplement
    'a\ue000b', 'a\U000f0000b',                                             # private use (Co)
    'a\ufdd0b', 'a\uffffb', 'a\U000e0080b',                                 # noncharacters and unassigned (Cn)
    'a\ud800b', 'a\udfffb',                                                 # lone surrogates
    'a\u200bb', 'a\u200cb', 'a\u2060b', 'a\u2061b', 'a\u2062b', 'a\u2063b', 'a\u2064b',   # zero-width
    'a\ufeffb', 'a\u180eb', 'a\u00adb',                                     # BOM, Mongolian separator, soft hyphen
    'a\u200db', '\u200d\U0001f600', '\U0001f600\u200d', '\u4f60\u200d\u597d',     # ZWJ outside an emoji pair
    'a\ufe00b', 'a\ufe0db', 'a\ufe0f', 'a\ufe0e', '\ufe0fa', '\u4f60\ufe0f', '1\ufe0f',     # variation selectors off an emoji
    'a\u2028b', 'a\u2029b',                                                 # line and paragraph separators (Zl, Zp)
    'a\u3164b', 'a\u115fb', 'a\u1160b', 'a\uffa0b',                         # Hangul fillers (default ignorable)
    'a\ufff9b', 'a\ufffab', 'a\ufffbb',                                     # interlinear annotation (Cf)
    'a\U0001d173b', 'a\U0001d17ab', 'a\u034fb', 'a\u17b4b',                 # other default ignorables
    'a\U000e0020b', 'a\U000e0fffb',                                        # tag and ignorable plane-14 tail
])
def test_invalid_text_is_refused_before_any_ui_step(tmp_path, text):
    sender, driver, *_ = build(tmp_path)
    assert code(lambda: sender.send(CONV, 'Alice', text)) == 'invalid_text'
    assert driver.calls == []


@pytest.mark.parametrize('text', [
    '\u4f60\u597d\uff0c\u4e16\u754c', 'hello\nworld', '\u2764\ufe0f', '\u263a\ufe0e',
    '\U0001f468\u200d\U0001f469\u200d\U0001f467', '\U0001f469\U0001f3fd\u200d\U0001f4bb',
    '\U0001f3f3\ufe0f\u200d\U0001f308', 'caf\u0065\u0301', '\u00a9\ufe0f', '1\ufe0f\u20e3', '#\ufe0f\u20e3',
    '\u4f60\u597d\n\u2764\ufe0f\n', 'a b\u3000c',
])
def test_emoji_joiners_variation_selectors_and_cjk_are_accepted(text):
    assert check_text(text) == text


@pytest.mark.parametrize('kwargs, given, expected', [
    ({'name': None}, 'Alice', 'refused_recipient_unnamed'),
    ({'kind': 'unknown'}, 'Alice', 'refused_recipient_unnamed'),
    ({'count': 2}, 'Alice', 'refused_recipient_ambiguous'),
    ({'count': 0}, 'Alice', 'refused_recipient_ambiguous'),
    ({}, 'alice', 'refused_recipient_mismatch'),
    ({}, 'Alice ', 'refused_recipient_mismatch'),
    ({}, 'Alice\u200b', 'refused_recipient_name_unsafe'),
    ({}, 'Alice\u202e', 'refused_recipient_name_unsafe'),
    ({'name': 'Alice\u200b'}, 'Alice\u200b', 'refused_recipient_name_unsafe'),
    ({'name': '\u202eecilA'}, '\u202eecilA', 'refused_recipient_name_unsafe'),
    ({'name': 'Alice\u200b', 'count': 2}, 'Alice', 'refused_recipient_name_unsafe'),
    ({}, '\uff21\uff4c\uff49\uff43\uff45', 'refused_recipient_mismatch'),
    ({}, 'Alice\ufe0f', 'refused_recipient_mismatch'),
    ({'allowed': {OTHER}}, 'Alice', 'refused_recipient_not_allowed'),
])
def test_recipient_binding_refusals_touch_nothing(tmp_path, kwargs, given, expected):
    sender, driver, log, _ = build(tmp_path, **kwargs)
    assert code(lambda: sender.send(CONV, given, 'hi')) == expected
    assert driver.calls == [] and events(log) == []


def test_an_allowlisted_conversation_sends(tmp_path):
    sender, *_ = build(tmp_path, allowed={CONV})
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'sent'


def test_a_malformed_conversation_id_is_refused(tmp_path):
    sender, driver, *_ = build(tmp_path)
    assert code(lambda: sender.send('conversation_x', 'Alice', 'hi')) == 'invalid_id'
    assert driver.calls == []


def test_a_declined_confirmation_cancels_before_any_ui_step(tmp_path):
    seen = []
    sender, driver, log, _ = build(tmp_path, confirm=lambda *a: seen.append(a) or False)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'send_cancelled'
    assert seen == [('Alice', 'direct', 'hi')] and driver.calls == [] and events(log) == []


def test_no_accessibility_refuses_before_touching_wechat(tmp_path):
    sender, driver, *_ = build(tmp_path, Fake(trusted=False))
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_no_accessibility'
    assert driver.calls == []


@pytest.mark.parametrize('error', ['refused_wrong_account', 'refused_account_unverified'])
def test_account_check_refuses_before_activating(tmp_path, error):
    sender, driver, *_ = build(tmp_path, account_error=error)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == error
    assert driver.calls == ['pid']


@pytest.mark.parametrize('driver, expected', [
    (Fake(open_title='Bob'), 'refused_wrong_chat'),            # opened a different chat
    (Fake(title='Alice', count='(3)'), 'refused_wrong_chat'),  # a group titled like a direct chat
    (Fake(composer='half-typed'), 'refused_draft_present'),
])
def test_wrong_chat_and_draft_are_refused_without_writing(tmp_path, driver, expected):
    sender, driver, log, _ = build(tmp_path, driver)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == expected
    assert not any(c.startswith('set:') or c == 'click' for c in driver.calls)
    assert [e['event'] for e in events(log)] == ['refused'] and log.blocks() == {}


@pytest.mark.parametrize('title', ['Alice\u200b', 'Alice ', 'alice', '\uff21\uff4c\uff49\uff43\uff45', 'Ali\u0063\u0327e'])
def test_a_look_alike_window_title_is_the_wrong_chat(tmp_path, title):
    sender, driver, *_ = build(tmp_path, driver=Fake(open_title=title))
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_wrong_chat'
    assert not any(c.startswith('set:') for c in driver.calls)


def test_composer_that_does_not_take_the_text_is_cleared_and_refused(tmp_path):
    driver = Fake(); driver.set_ignored = True
    sender, driver, log, _ = build(tmp_path, driver)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_composer_mismatch'
    assert 'click' not in driver.calls and driver.composer == ''
    assert log.blocks() == {}


@pytest.mark.parametrize('helper_code, public', [
    ('ui_unavailable', 'refused_ui_unavailable'), ('chat_name_ambiguous', 'refused_chat_ambiguous'),
    ('wechat_changed', 'refused_state_changed'), ('helper_untrusted', 'send_helper_untrusted'),
    ('chat_list_not_showing', 'refused_chat_list_not_showing'),
    ('something_new', 'refused_ui_unavailable')])
def test_ui_error_while_opening_is_a_fixed_refusal(tmp_path, helper_code, public):
    driver = Fake()
    def boom(pid, name, kind): raise UiError(helper_code)
    driver.open_chat = boom
    sender, *_ = build(tmp_path, driver)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == public == ui_refusal(helper_code)


def test_no_new_bubble_is_unconfirmed_logged_and_blocks_the_conversation(tmp_path):
    sender, driver, log, now = build(tmp_path, Fake(echo=False))
    reply = sender.send(CONV, 'Alice', 'hi')
    assert reply == UNCONFIRMED | {'conversation_id': CONV, 'recipient': {'display_name': 'Alice', 'kind': 'direct'},
                                   'content_trust': 'untrusted_external'}
    assert 'Do not resend' in reply['note'] and reply['blocked'] is True
    assert [e['event'] for e in events(log)] == ['attempt', 'result'] and events(log)[1]['state'] == 'unconfirmed'
    assert log.blocks()[CONV]['state'] == 'unconfirmed'
    now[0] += 10 ** 6   # long after every time window: the block still holds, and for any text
    assert code(lambda: sender.send(CONV, 'Alice', 'different text')) == 'refused_conversation_blocked'
    sender2, *_ = build(tmp_path, Fake(), start=now[0])
    assert sender2.send(OTHER, 'Alice', 'hi')['state'] == 'sent'   # other conversations are not blocked


def test_a_crash_between_attempt_and_result_leaves_the_block(tmp_path):
    sender, driver, log, now = build(tmp_path)
    log.result = lambda *a: (_ for _ in ()).throw(SystemExit())   # the process dies after the press
    with pytest.raises(SystemExit):
        sender.send(CONV, 'Alice', 'hi')
    assert log.blocks()[CONV]['state'] == 'pending'
    sender, *_ = build(tmp_path, start=now[0] + 10 ** 6)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_conversation_blocked'


def test_unblock_lifts_the_block(tmp_path):
    sender, driver, log, now = build(tmp_path, Fake(echo=False))
    sender.send(CONV, 'Alice', 'hi')
    assert log.unblock(CONV) is True and log.unblock(CONV) is False
    sender, *_ = build(tmp_path, start=now[0] + 10 ** 6)
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'sent'


def test_an_older_identical_bubble_does_not_confirm_a_new_send(tmp_path):
    driver = Fake(echo=False); driver.bubbles = ['hi']
    sender, *_ = build(tmp_path, driver, proof=('hi',))
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'unconfirmed'


def test_an_identical_text_sent_again_is_confirmed_by_the_extra_bubble(tmp_path):
    driver = Fake(); driver.bubbles = ['hi']
    sender, *_ = build(tmp_path, driver, proof=('hi',))
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'sent'


class NoSend(Fake):
    """The press sends nothing, the composer empties anyway, and other bubbles arrive."""
    def __init__(self, arriving, **kwargs):
        super().__init__(**kwargs)
        self.arriving = arriving
    def click_send(self, pid, name, kind, text, proof):
        self.calls.append('click')
        self.composer = ''
        self.bubbles.extend(self.arriving)


@pytest.mark.parametrize('arriving', [['other', 'hi'], ['hi', 'other'], ['hi', 'hi'], []])
def test_an_incoming_identical_bubble_with_any_other_change_is_unconfirmed(tmp_path, arriving):
    sender, driver, log, _ = build(tmp_path, NoSend(arriving))
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'unconfirmed'
    assert log.blocks()[CONV]['state'] == 'unconfirmed'


def test_a_send_is_confirmed_when_older_bubbles_scroll_out_at_the_top(tmp_path):
    class Window(Fake):
        def click_send(self, pid, name, kind, text, proof):
            super().click_send(pid, name, kind, text, proof)
            del self.bubbles[0]
    driver = Window(); driver.bubbles = ['a', 'hi', 'c']
    sender, *_ = build(tmp_path, driver, proof=('c',))
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'sent'
    assert driver.bubbles == ['hi', 'c', 'hi']


def test_a_list_that_only_lost_its_top_bubble_is_unconfirmed(tmp_path):
    class Shrink(NoSend):
        def click_send(self, pid, name, kind, text, proof):
            super().click_send(pid, name, kind, text, proof)
            del self.bubbles[0]
    driver = Shrink([]); driver.bubbles = ['older', 'hi']
    sender, *_ = build(tmp_path, driver)
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'unconfirmed'


def test_without_a_direction_one_identical_bubble_at_the_end_still_counts_as_sent(tmp_path):
    """Known limit: the helper reports no sender for a bubble, so this case looks exactly like a real send."""
    sender, *_ = build(tmp_path, NoSend(['hi']))
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'sent'


@pytest.mark.parametrize('before, after, expected', [
    ((), ('hi',), True), (('a',), ('a', 'hi'), True), (('a', 'b'), ('b', 'hi'), True), (('a', 'b'), ('hi',), False), (('hi', 'b'), ('hi',), False),
    (('hi',), ('hi',), False), (('hi', 'hi'), ('hi', 'hi'), False), (('a',), ('a', 'x', 'hi'), False),
    (('a',), ('a', 'hi', 'x'), False), (('a', 'b'), ('a', 'hi'), False), ((), (), False), (('a',), ('hi', 'a', 'hi'), False),
    (('a', 'hi'), ('hi',), False), (('a', 'hi', 'hi'), ('hi', 'hi'), False)])
def test_one_new_bubble(before, after, expected):
    from wechat_bridge.send.sender import one_new_bubble
    assert one_new_bubble(before, after, 'hi') is expected


@pytest.mark.parametrize('error', [PressUncertain('ui_unavailable'), RuntimeError('x'), KeyboardInterrupt()])
def test_any_failure_during_the_press_is_unconfirmed_and_never_retried(tmp_path, error):
    driver = Fake(); driver.press_error = error
    sender, driver, log, _ = build(tmp_path, driver)
    assert sender.send(CONV, 'Alice', 'hi')['state'] == 'unconfirmed'
    assert driver.calls.count('click') == 1
    assert log.blocks()[CONV]['state'] == 'unconfirmed'


def test_a_refusal_at_the_press_takes_the_text_back_and_lifts_the_block(tmp_path):
    driver = Fake(); driver.press_error = UiError('state_changed')
    sender, driver, log, _ = build(tmp_path, driver)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_state_changed'
    assert driver.composer == '' and 'clear' in driver.calls
    assert events(log)[-2]['state'] == 'refused_state_changed' and log.blocks() == {}


def test_attempt_is_durable_before_the_press_and_a_log_failure_sends_nothing(tmp_path):
    sender, driver, log, _ = build(tmp_path)
    log.attempt = lambda *a: (_ for _ in ()).throw(BridgeError('send_log_unavailable'))
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'send_log_unavailable'
    assert 'click' not in driver.calls and driver.composer == '' and log.blocks() == {}


def test_throttle_duplicate_and_hourly_cap(tmp_path):
    sender, driver, log, now = build(tmp_path)
    sender.send(CONV, 'Alice', 'one')
    assert code(lambda: sender.send(CONV, 'Alice', 'two')) == 'throttled'
    now[0] += 5
    assert code(lambda: sender.send(CONV, 'Alice', 'one')) == 'duplicate_send'
    now[0] += 601
    assert sender.send(CONV, 'Alice', 'one')['state'] == 'sent'
    for i in range(MAX_PER_HOUR):
        log.attempt(OTHER, f'x{i}')
    now[0] += 5
    assert code(lambda: sender.send(CONV, 'Alice', 'three')) == 'throttled'


def test_log_holds_digests_never_text_and_is_private(tmp_path):
    sender, driver, log, _ = build(tmp_path)
    sender.send(CONV, 'Alice', 'secret words')
    raw = log.path.read_text()
    assert 'secret words' not in raw and digest(KEY, 'secret words') in raw
    assert log.path.stat().st_mode & 0o777 == 0o600 and tmp_path.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize('content', ['not json\n', '{"event":"attempt"}\n'])
def test_damaged_log_refuses(tmp_path, content):
    sender, driver, log, _ = build(tmp_path)
    tmp_path.chmod(0o700)
    log.path.write_text(content); log.path.chmod(0o600)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'send_log_unavailable'
    assert driver.calls == []


def test_damaged_blocks_file_refuses(tmp_path):
    sender, driver, log, _ = build(tmp_path)
    tmp_path.chmod(0o700)
    log.blocks_path.write_text('{"version": 1, "conversations": {"x": {"state": "odd"}}}'); log.blocks_path.chmod(0o600)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'send_log_unavailable'
    assert driver.calls == []


def test_a_refusal_after_activate_is_logged_and_counts_toward_the_hourly_cap(tmp_path):
    driver = Fake()
    def boom(pid, name, kind): raise UiError('chat_not_in_list')
    driver.open_chat = boom
    sender, driver, log, now = build(tmp_path, driver)
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_chat_not_in_list'
    assert [e['event'] for e in events(log)] == ['refused']
    for _ in range(MAX_PER_HOUR - 1):
        now[0] += 5
        assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_chat_not_in_list'
    assert len(events(log)) == MAX_PER_HOUR
    now[0] += 5
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'throttled'
    assert driver.calls.count('activate') == MAX_PER_HOUR


def test_a_refusal_before_activate_is_not_logged(tmp_path):
    sender, driver, log, _ = build(tmp_path, Fake(trusted=False))
    assert code(lambda: sender.send(CONV, 'Alice', 'hi')) == 'refused_no_accessibility'
    assert events(log) == []
