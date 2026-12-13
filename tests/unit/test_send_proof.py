"""The open chat must show a text that the databases hold for the target conversation only (a proof text).

A window shows a title and no conversation ID, and WeChat shows some chats under a title that the databases do not
hold. These cases use the fake window: a chat with the right title and kind that shows other messages gets nothing.
"""
import pytest

from tests.unit.test_send import CONV, Fake, build, code, events
from tests.unit.test_send_recipient import ALICE, World
from wechat_bridge.send.driver import WindowState
from wechat_bridge.send.recipient import Recipient
from wechat_bridge.send.sender import PROOF_MAX_BUBBLES, shows_proof, ui_refusal

OPENED = ['pid', 'activate', 'open']
MINE = 'a line of this chat'


@pytest.mark.parametrize('kind, count', [('direct', None), ('group', '(3)')])
@pytest.mark.parametrize('shown', [[], ['a line of some other chat'], ['A line of this chat'], [MINE + ' '],
                                   ['a line of this chat́'], ['older', 'hello']])
def test_a_chat_with_the_right_title_and_kind_that_shows_other_messages_gets_nothing(tmp_path, kind, count, shown):
    driver = Fake(count=count); driver.bubbles = list(shown)
    sender, driver, log, _ = build(tmp_path, driver, kind=kind, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and driver.composer == '' and driver.bubbles == shown
    assert log.blocks() == {} and [e['event'] for e in events(log)] == ['refused']   # counts toward the limits


@pytest.mark.parametrize('shown', [[MINE], ['one', MINE, 'two'], [MINE, MINE]])
def test_a_chat_that_shows_a_proof_text_gets_the_message(tmp_path, shown):
    driver = Fake(); driver.bubbles = list(shown)
    sender, driver, _, _ = build(tmp_path, driver, proof=('not on the screen', MINE))
    assert sender.send(CONV, 'Alice', 'hello')['state'] == 'sent'
    assert driver.calls == OPENED + ['set:hello', 'click'] and driver.bubbles == shown + ['hello']
    assert driver.proofs == [('not on the screen', MINE)] * 2      # the write and the press both got the proof


@pytest.mark.parametrize('proof', [(), None, [MINE], MINE, (MINE, 3), ('',), (MINE, ''), (None,), {MINE}])
def test_a_conversation_without_a_usable_proof_is_refused_before_any_window_step(tmp_path, proof):
    asked = []
    driver = Fake(); driver.bubbles = [MINE]
    sender, driver, log, _ = build(tmp_path, driver, proof=proof, confirm=lambda *a: asked.append(a) or True)
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_recipient_unverifiable'
    assert driver.calls == [] and asked == [] and sender.checked == [] and log.blocks() == {}


class Late(Fake):
    """The messages of the chat show only at read number `at` of the window after the chat opens."""
    def __init__(self, at, **kwargs):
        super().__init__(**kwargs)
        self.at, self.reads, self.then_title = at, 0, None

    def open_chat(self, pid, name, kind):
        super().open_chat(pid, name, kind)
        self.reads, self.bubbles = 0, []

    def state(self, pid):
        self.reads += 1
        if self.reads == self.at:
            self.bubbles = [MINE]
            self.title = self.then_title or self.title
        return super().state(pid)


def test_a_chat_that_shows_its_messages_a_moment_after_it_opens_gets_the_message(tmp_path):
    sender, driver, _, _ = build(tmp_path, Late(3), proof=(MINE,))
    assert sender.send(CONV, 'Alice', 'hello')['state'] == 'sent'
    assert driver.calls == OPENED + ['set:hello', 'click']


def test_the_wait_for_a_proof_text_ends(tmp_path):
    sender, driver, _, _ = build(tmp_path, Late(10 ** 6), proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and 2 <= driver.reads <= 12


def test_a_window_that_changes_chat_during_the_wait_is_the_wrong_chat(tmp_path):
    driver = Late(3); driver.then_title = 'Bob'       # the proof text shows, but under another title
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_wrong_chat'
    assert driver.calls == OPENED


def test_each_step_gets_the_proof_that_the_databases_hold_at_that_moment(tmp_path):
    """The databases are read before the write and again before the press, and each step gets the proof of its own
    read, so a text that another chat has got in between is no longer a proof at the press."""
    world = World(tmp_path)
    world.driver.bubbles = ['older', 'newer']
    world.on_resolve = {3: lambda: world.chats.update({ALICE: Recipient('Alice', 'direct', 1, ('newer', 'older'))}),
                        4: lambda: world.chats.update({ALICE: Recipient('Alice', 'direct', 1, ('newer',))})}
    assert world.send()['state'] == 'sent'
    assert world.driver.proofs == [('newer', 'older'), ('newer',)]


@pytest.mark.parametrize('late, expected', [((), 'refused_recipient_unverifiable'), (('not shown',), 'refused_chat_unverified'),
                                            (None, 'refused_recipient_unverifiable')])
def test_a_proof_that_is_gone_before_the_press_presses_nothing(tmp_path, late, expected):
    """After the write, the databases hold the only proof text for a second chat as well (or hold no proof at all):
    nothing is pressed, the text is taken back out and the chat is not left blocked."""
    world = World(tmp_path)
    world.on_resolve = {4: lambda: world.chats.update({ALICE: Recipient('Alice', 'direct', 1, late)})}
    assert code(world.send) == expected
    assert world.driver.calls[:5] == OPENED + ['set:hello'] + (['click'] if late else ['clear'])
    assert 'clear' in world.driver.calls and world.driver.calls.count('click') == (1 if late else 0)
    assert world.driver.composer == '' and world.driver.bubbles == ['older'] and world.log.blocks() == {}


def test_a_window_that_shows_another_chat_at_the_write_gets_nothing(tmp_path):
    """The sender saw the proof, then the window changed to a chat with the same title before the write. The step
    that writes looks again and refuses."""
    class Swap(Fake):
        def set_composer(self, pid, name, kind, text, proof):
            self.bubbles = ['a line of some other chat']     # same title and kind, other messages
            super().set_composer(pid, name, kind, text, proof)
    sender, driver, log, _ = build(tmp_path, Swap())
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.composer == '' and 'click' not in driver.calls and log.blocks() == {}


def test_a_window_that_shows_another_chat_at_the_press_is_not_pressed(tmp_path):
    class Swap(Fake):
        def click_send(self, pid, name, kind, text, proof):
            self.bubbles = ['a line of some other chat']
            super().click_send(pid, name, kind, text, proof)
    sender, driver, log, _ = build(tmp_path, Swap())
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.bubbles == ['a line of some other chat'] and log.blocks() == {}
    assert [(e['event'], e.get('state')) for e in events(log)] == [
        ('attempt', None), ('result', 'refused_chat_unverified'), ('refused', None)]


def test_shows_proof_compares_whole_texts_code_point_by_code_point():
    def window(*bubbles):
        return WindowState('Alice', None, '', False, tuple(bubbles))
    assert shows_proof(window('x', MINE), (MINE,))
    assert not shows_proof(window(MINE), ())
    assert not shows_proof(window(), (MINE,))
    for near in (MINE.upper(), MINE + '\n', ' ' + MINE, MINE[:-1], MINE + MINE, 'café'):
        assert not shows_proof(window(near), (MINE, 'café'))
    assert shows_proof(window('café'), (MINE, 'café'))


def test_a_window_that_shows_more_bubbles_than_the_databases_compare_proves_nothing(tmp_path):
    """Another chat can hold the text under 40 newer messages. A window that shows 41 bubbles can show it."""
    def window(count):
        return WindowState('Alice', None, '', False, (MINE,) + tuple(f'line {n}' for n in range(count - 1)))
    assert shows_proof(window(PROOF_MAX_BUBBLES), (MINE,)) and not shows_proof(window(PROOF_MAX_BUBBLES + 1), (MINE,))
    driver = Fake(); driver.bubbles = list(window(PROOF_MAX_BUBBLES + 1).bubbles)
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and driver.composer == ''
    driver = Fake(); driver.bubbles = list(window(PROOF_MAX_BUBBLES).bubbles)
    sender, driver, _, _ = build(tmp_path / 'second', driver, proof=(MINE,))
    assert sender.send(CONV, 'Alice', 'hello')['state'] == 'sent'


def test_bubbles_without_a_text_count_toward_the_limit(tmp_path):
    """An image is a bubble with no text. 2 texts among 41 bubbles are still 41 bubbles."""
    assert not shows_proof(WindowState('Alice', None, '', False, (MINE, 'x'), PROOF_MAX_BUBBLES + 1), (MINE,))
    assert shows_proof(WindowState('Alice', None, '', False, (MINE, 'x'), PROOF_MAX_BUBBLES), (MINE,))
    driver = Fake(); driver.bubbles = [MINE]; driver.untitled = PROOF_MAX_BUBBLES
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and driver.composer == ''


def test_the_driver_gives_the_bubble_count_of_the_helper_and_no_bubble_without_one():
    from wechat_bridge.send.macos import MacDriver
    driver = MacDriver.__new__(MacDriver)
    reply = {}
    driver._call = lambda command, request: {'state': reply}
    reply.update(title='Alice', bubbles=[MINE, 'x'], bubble_count=5)
    assert driver.state(1).bubbles == (MINE, 'x') and driver.state(1).bubble_count == 5
    for count in (None, '5', True, 1, -1):
        reply['bubble_count'] = count
        assert driver.state(1).bubbles == () and not shows_proof(driver.state(1), (MINE,)), count


def test_a_chat_that_was_left_scrolled_up_at_an_old_text_is_wheeled_to_its_end_before_the_check(tmp_path):
    """A chat with the same title was left scrolled up, at an old message that equals the proof text. The step
    that opens a chat wheels it to its end. There it shows its own newest messages, and the check refuses."""
    driver = Fake(); driver.bubbles = ['a line of some other chat']; driver.scrolled = [MINE]
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and driver.composer == '' and driver.bubbles == ['a line of some other chat']


def test_the_named_chat_that_was_left_scrolled_up_gets_the_message(tmp_path):
    driver = Fake(); driver.bubbles = [MINE]; driver.scrolled = ['an old line of this chat']
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert sender.send(CONV, 'Alice', 'hello')['state'] == 'sent' and driver.bubbles == [MINE, 'hello']


def test_a_chat_that_cannot_be_wheeled_to_its_end_gets_nothing(tmp_path):
    from wechat_bridge.send.driver import UiError
    driver = Fake(); driver.bubbles = [MINE]; driver.scroll_error = UiError('chat_unverified')
    sender, driver, log, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls == OPENED and driver.composer == '' and log.blocks() == {}


class ShowsLate(Fake):
    """The open step ends, and then WeChat shows another chat with the same title and kind, scrolled up at an old
    line that equals the proof text. `late_title` models a title that shows only after the open step gave up its
    wait: that step then wheels nothing."""
    late_title = False
    def open_chat(self, pid, name, kind):
        self.pids.append(pid); self.calls.append('open')
        self.title = 'the chat before' if self.late_title else name
        self.pending = name
    def state(self, pid):
        if self.pending:
            self.title, self.pending = self.pending, None
            self.bubbles = ['the newest line of the other chat']; self.scrolled = [MINE]
        return super().state(pid)


@pytest.mark.parametrize('late_title', [False, True])
def test_a_chat_that_shows_after_the_open_step_is_wheeled_to_its_end_by_the_step_that_writes(tmp_path, late_title):
    driver = ShowsLate(); driver.late_title = late_title; driver.bubbles = ['a line of the chat that was open']
    sender, driver, log, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.composer == '' and 'click' not in driver.calls and log.blocks() == {}


def test_a_chat_that_is_scrolled_up_after_the_write_is_wheeled_to_its_end_by_the_step_that_presses(tmp_path):
    """Between the write and the press the window comes to show an old line that equals the proof text, over
    newest messages that do not. The step that presses wheels the chat to its end and refuses."""
    class Scrolled(Fake):
        def set_composer(self, pid, name, kind, text, proof):
            super().set_composer(pid, name, kind, text, proof)
            self.bubbles = ['the newest line of the other chat']; self.scrolled = [MINE]
    driver = Scrolled(); driver.bubbles = [MINE]
    sender, driver, log, _ = build(tmp_path, driver, proof=(MINE,))
    assert code(lambda: sender.send(CONV, 'Alice', 'hello')) == 'refused_chat_unverified'
    assert driver.calls[-2:] == ['click', 'clear'] and driver.composer == '' and log.blocks() == {}


def test_the_named_chat_that_a_person_scrolls_up_after_the_write_still_gets_the_message(tmp_path):
    class Scrolled(Fake):
        def set_composer(self, pid, name, kind, text, proof):
            super().set_composer(pid, name, kind, text, proof)
            self.scrolled = [MINE]       # the proof is still on the screen, so the checks of the bridge pass
    driver = Scrolled(); driver.bubbles = ['an older line', MINE]
    sender, driver, _, _ = build(tmp_path, driver, proof=(MINE,))
    assert sender.send(CONV, 'Alice', 'hello')['state'] == 'sent' and driver.bubbles == ['an older line', MINE, 'hello']


def test_the_helper_wheels_the_chat_to_its_end_in_each_step_that_opens_writes_or_presses():
    """The helper is Swift, which these tests do not run. They hold the lines that make each step wheel the chat to
    its end: the open step on both of its ways, and the steps that write and press right before they look for a
    proof text, in the same run."""
    from pathlib import Path
    import wechat_bridge.send.sender as sender_module
    source = (Path(sender_module.__file__).parent / 'wechat_ui.swift').read_text(encoding='utf-8')
    assert 'if chatIs(chatState(w)), matches(rows()).count <= 1 { scrollToEnd(w); out(["ok": true]) }' in source
    assert 'if chatIs(chatState(w)) { scrollToEnd(w) }\n            out(["ok": true])' in source
    wheel = ('    guard chatIs(chatState(w)) else { fail("state_changed") }\n'
             '    scrollToEnd(w)   // in this run: the proof below is read from the end of the chat that is open now\n')
    write = source[source.index('case "set_composer":'):source.index('case "click_send":')]
    press = source[source.index('case "click_send":'):source.index('case "clear_composer":')]
    assert wheel + '    let s = chatState(w)\n    if chatIs(s), !proven(s) { fail("chat_unverified") }\n' in write
    assert wheel + '    let first = chatState(w)\n    if chatIs(first), !proven(first) { fail("chat_unverified") }\n    guard verified() else { fail("state_changed") }\n' in press
    assert write.index('scrollToEnd(w)') < write.index('AXUIElementSetAttributeValue') and write.count('chatState(w)') == 2
    assert press.index('scrollToEnd(w)') < press.index('mouseClick(b') and 'return chatIs(s) && proven(s) &&' in press
    assert source.count('scrollToEnd(w)') == 4 and 'let scrollSteps = 24\n' in source
    body = source[source.index('func scrollToEnd(_ w: AXUIElement) {'):source.index('switch command {')]
    for line in ('guard var last = shown() else { fail("chat_unverified") }', 'for _ in 0..<scrollSteps {',
                 'guard let l = messageList(), let f = frameOf(l) else { fail("chat_unverified") }',
                 'moveMouse(p, within: l); usleep(40_000)', 'guardPoint(p, within: l)', 'wheel1: -30', 'usleep(250_000)',
                 'guard let now = shown() else { fail("chat_unverified") }', 'still = now == last ? still + 1 : 0', 'if still >= 3 { return }'):
        assert line in body, line
    assert body.rstrip().endswith('    fail("chat_unverified")\n}')


def test_the_bubble_limit_is_the_number_of_messages_that_the_databases_compare():
    import re
    from pathlib import Path
    import wechat_bridge.send.sender as sender_module
    from wechat_bridge.search.live import PROOF_TAIL
    source = (Path(sender_module.__file__).parent / 'wechat_ui.swift').read_text(encoding='utf-8')
    assert [int(n) for n in re.findall(r'^let proofWindow = (\d+)$', source, re.M)] == [PROOF_TAIL] == [PROOF_MAX_BUBBLES]
    assert 'guard let shown = s?["bubble_count"] as? Int, shown <= proofWindow else { return false }' in source
    assert '"bubble_count": shown' in source and 'shown = items.count' in source


def test_the_helper_code_for_an_unproven_chat_has_its_own_refusal():
    assert ui_refusal('chat_unverified') == 'refused_chat_unverified'


class Directory:
    """A live layer stand-in: one chat named Alice, and a second holder of the name when `twin` is set."""
    def __init__(self, twin):
        self.twin, self.asked = twin, []

    def directory(self):
        chats = [{'conversation_id': CONV, 'source_username': 'fictional-a', 'display_name': 'Alice', 'kind': 'direct'}]
        contacts = [{'source_username': 'fictional-b', 'display_name': 'Alice' if self.twin else 'Bob', 'remark': '',
                     'nickname': ''}]
        return chats, contacts

    def proof_texts(self, conversation_id):
        self.asked.append(conversation_id)
        return (MINE,)


def test_the_recipient_lookup_reads_the_proof_of_the_named_conversation_and_only_for_a_unique_name():
    from wechat_bridge.send.recipient import resolve_recipient
    unique, shared = Directory(twin=False), Directory(twin=True)
    found = resolve_recipient(None, CONV, repository=unique)
    assert (found.name_count, found.proof) == (1, (MINE,)) and unique.asked == [CONV]
    found = resolve_recipient(None, CONV, repository=shared)
    assert (found.name_count, found.proof) == (2, ()) and shared.asked == []
    assert MINE not in repr(resolve_recipient(None, CONV, repository=unique))


def test_a_caller_that_needs_only_the_name_count_reads_no_proof():
    from wechat_bridge.send.recipient import resolve_recipient
    unique = Directory(twin=False)
    found = resolve_recipient(None, CONV, repository=unique, proof=False)
    assert (found.name_count, found.proof) == (1, ()) and unique.asked == []


def test_a_window_that_changes_during_the_re_check_is_refused_before_the_write_step(tmp_path):
    """The window is read again after the databases are, so the sender itself sees a chat with the same title that
    took the place of the first one during that read. The step that writes is not reached."""
    world = World(tmp_path)
    world.on_resolve = {3: lambda: world.driver.bubbles.__setitem__(slice(None), ['a line of some other chat'])}
    assert code(world.send) == 'refused_chat_unverified'
    assert world.driver.calls == OPENED and world.driver.composer == ''
