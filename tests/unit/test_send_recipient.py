"""A message goes to the conversation the call names, or to no conversation.

A fake window and no person: the sender asks nobody. Every refusal before the window steps must leave the window
untouched: no chat is opened, no text is written, nothing is pressed. All names and texts are made up.
"""
from contextlib import contextmanager

import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send.log import SendLog
from wechat_bridge.send.recipient import Recipient
from wechat_bridge.send.sender import Sender
from tests.unit.test_send import Fake, code, events

ALICE = 'conversation_' + 'a' * 64
BOB = 'conversation_' + 'b' * 64
IN_ALICE = 'message_' + 'a' * 64
IN_BOB = 'message_' + 'b' * 64
KEY = b'k' * 32


class World:
    """Two chats, one message in each, and one window. The test changes the world while a send runs."""
    def __init__(self, tmp_path):
        self.chats = {ALICE: Recipient('Alice', 'direct', 1, ('older',)), BOB: Recipient('Bob', 'direct', 1, ('older',))}
        self.messages = {IN_ALICE: ALICE, IN_BOB: BOB}
        self.allowed, self.enabled, self.gone, self.time = None, True, False, 1000.0
        self.resolved, self.held, self.on_lock, self.on_resolve = [], 0, None, {}
        self.driver = Fake()
        ticks = iter(range(10 ** 6))   # the sender's own clock moves at each look, so its waits end
        self.log = SendLog(tmp_path, KEY, clock=lambda: self.time)
        self.sender = Sender(self.driver, self.log, self.resolve, check_allowlist=self.check_allowlist,
                             check_account=lambda pid: None, lock=self.lock, check_enabled=self.check_enabled,
                             abandoned=lambda: self.gone, message_conversation=self.message_conversation,
                             sleep=lambda s: None, clock=lambda: next(ticks) * 0.5)

    def resolve(self, conversation_id):
        self.resolved.append(conversation_id)
        if len(self.resolved) in self.on_resolve:
            self.on_resolve[len(self.resolved)]()   # what happens while this read waits for the databases
        if conversation_id not in self.chats:
            raise BridgeError('conversation_not_found')
        return self.chats[conversation_id]

    def message_conversation(self, message_id):
        if message_id not in self.messages:
            raise BridgeError('message_not_found')
        return self.messages[message_id]

    @contextmanager
    def lock(self):
        if self.held:
            raise BridgeError('refused_busy')
        if self.on_lock:
            self.on_lock()   # what happens while this call waits for another send to finish
        self.held += 1
        try:
            yield
        finally:
            self.held -= 1

    def check_allowlist(self, conversation_id):
        if self.allowed is not None and conversation_id not in self.allowed:
            raise BridgeError('refused_recipient_not_allowed')

    def check_enabled(self):
        if not self.enabled:
            raise BridgeError('send_disabled')

    def send(self, conversation_id=ALICE, name='Alice', text='hello', **more):
        return self.sender.send(conversation_id, name, text, **more)


class Recording(Fake):
    """A window that keeps the name, kind and text of every step."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = []

    def open_chat(self, pid, name, kind):
        self.seen.append(('open', name, kind)); super().open_chat(pid, name, kind)

    def set_composer(self, pid, name, kind, text, proof):
        self.seen.append(('set', name, kind, text)); super().set_composer(pid, name, kind, text, proof)

    def click_send(self, pid, name, kind, text, proof):
        self.seen.append(('click', name, kind, text)); super().click_send(pid, name, kind, text, proof)


# The positive case ---------------------------------------------------------------------------------------------------


def test_the_text_goes_to_the_named_chat_exactly_once_and_the_result_names_it(tmp_path):
    world = World(tmp_path)
    world.driver = world.sender.driver = Recording()
    reply = world.send(text='line one\nline two')
    assert reply['state'] == 'sent' and reply['conversation_id'] == ALICE
    assert reply['recipient'] == {'display_name': 'Alice', 'kind': 'direct'}
    assert reply['content_trust'] == 'untrusted_external'
    assert world.driver.seen == [('open', 'Alice', 'direct'), ('set', 'Alice', 'direct', 'line one\nline two'),
                                 ('click', 'Alice', 'direct', 'line one\nline two')]
    assert world.driver.bubbles == ['older', 'line one\nline two'] and world.driver.calls.count('click') == 1


def test_no_person_is_asked_and_no_answer_is_needed(tmp_path):
    """The sender of the MCP tool has no question: a call that passes the checks sends."""
    world = World(tmp_path)
    assert world.sender.confirm is None
    assert world.send()['state'] == 'sent'


def test_the_window_gets_the_name_and_kind_read_from_the_databases_not_the_callers_words(tmp_path):
    """The caller gives a name only to prove which chat it means. The steps use what the lookup returned."""
    world = World(tmp_path)
    world.chats[ALICE] = Recipient('Team', 'group', 1, ('older',))
    world.driver = world.sender.driver = Recording(title='Team', count='(3)')
    assert world.send(name='Team')['recipient'] == {'display_name': 'Team', 'kind': 'group'}
    assert world.driver.seen[0] == ('open', 'Team', 'group')


# The conversation ID and the name must agree --------------------------------------------------------------------------


@pytest.mark.parametrize('conversation_id, name', [(ALICE, 'Bob'), (BOB, 'Alice')])
def test_the_id_of_one_chat_with_the_name_of_another_is_refused(tmp_path, conversation_id, name):
    """Regression for the wrong-recipient report: two valid chats, and the ID and the name come from different
    rows. Nothing is opened."""
    world = World(tmp_path)
    assert code(lambda: world.send(conversation_id, name)) == 'refused_recipient_mismatch'
    assert world.driver.calls == [] and events(world.log) == []


@pytest.mark.parametrize('name', ['alice', 'Alice ', ' Alice', 'Alic', 'Alice\u0301', '\uff21lice', '\u0410lice', 'Alice B'])
def test_a_name_that_is_close_but_not_equal_is_refused(tmp_path, name):
    world = World(tmp_path)
    assert code(lambda: world.send(name=name)) == 'refused_recipient_mismatch'
    assert world.driver.calls == []


@pytest.mark.parametrize('recipient, expected', [
    (Recipient('Alice', 'direct', 2, ('older',)), 'refused_recipient_ambiguous'),    # another contact or chat has the name
    (Recipient('Alice', 'direct', 0, ('older',)), 'refused_recipient_ambiguous'),
    (Recipient('Alice', 'group', 3, ('older',)), 'refused_recipient_ambiguous'),
    (Recipient(None, 'direct', 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('', 'direct', 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('Alice', None, 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('Alice', 'channel', 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('Alice\u200b', 'direct', 1, ('older',)), 'refused_recipient_name_unsafe')])
def test_a_chat_whose_name_does_not_mean_one_chat_is_refused(tmp_path, recipient, expected):
    world = World(tmp_path)
    world.chats[ALICE] = recipient
    assert code(world.send) == expected
    assert world.driver.calls == []


def test_an_id_that_names_no_conversation_is_refused(tmp_path):
    world = World(tmp_path)
    assert code(lambda: world.send('conversation_' + 'c' * 64, 'Alice')) == 'conversation_not_found'
    for malformed in ('conversation_' + 'a' * 8, 'c_1', 'Alice', IN_ALICE, None, 7):
        assert code(lambda: world.send(malformed, 'Alice')) == 'invalid_id'
    assert world.driver.calls == []


# The message that the send answers ------------------------------------------------------------------------------------


def test_a_context_message_of_the_same_chat_passes(tmp_path):
    world = World(tmp_path)
    assert world.send(context_message_id=IN_ALICE)['state'] == 'sent'


def test_a_context_message_of_another_chat_is_refused(tmp_path):
    """The caller read a message in Bob's chat and answers it, but took Alice's row: the ID and the name of Alice
    agree with each other, and only the message says which chat was read. Nothing is opened."""
    world = World(tmp_path)
    assert code(lambda: world.send(ALICE, 'Alice', context_message_id=IN_BOB)) == 'refused_context_mismatch'
    assert code(lambda: world.send(BOB, 'Bob', context_message_id=IN_ALICE)) == 'refused_context_mismatch'
    assert world.driver.calls == [] and events(world.log) == []
    world.time += 5
    assert world.send(BOB, 'Bob', context_message_id=IN_BOB)['conversation_id'] == BOB


def test_a_context_message_that_is_not_found_is_refused(tmp_path):
    world = World(tmp_path)
    assert code(lambda: world.send(context_message_id='message_' + 'c' * 64)) == 'message_not_found'
    assert world.driver.calls == []


def test_a_context_message_cannot_pass_when_the_sender_has_no_lookup(tmp_path):
    world = World(tmp_path)
    world.sender.message_conversation = None
    assert code(lambda: world.send(context_message_id=IN_ALICE)) == 'refused_context_mismatch'
    assert world.driver.calls == []


def test_a_context_message_does_not_replace_any_other_check(tmp_path):
    world = World(tmp_path)
    assert code(lambda: world.send(ALICE, 'Bob', context_message_id=IN_ALICE)) == 'refused_recipient_mismatch'
    world.allowed = {BOB}
    assert code(lambda: world.send(context_message_id=IN_ALICE)) == 'refused_recipient_not_allowed'
    world.allowed, world.enabled = None, False
    assert code(lambda: world.send(context_message_id=IN_ALICE)) == 'send_disabled'
    assert world.driver.calls == []


# The limit, stated as a test ------------------------------------------------------------------------------------------


def test_another_real_chat_given_with_its_own_id_and_name_gets_the_message(tmp_path):
    """The known limit. The user meant Alice; the caller gives Bob's valid ID with Bob's own name and no context
    message. Every fact the sender can check agrees, so the message goes to Bob. The sender never sees the user's
    words. What it does: the result names Bob, so the caller can tell the user, and an allowlist without Bob stops it."""
    world = World(tmp_path)
    world.driver = world.sender.driver = Fake(title='Bob')
    reply = world.send(BOB, 'Bob', 'hello')
    assert reply['state'] == 'sent' and reply['conversation_id'] == BOB
    assert reply['recipient'] == {'display_name': 'Bob', 'kind': 'direct'}
    allowed = World(tmp_path / 'allowlist')
    allowed.allowed = {ALICE}
    assert code(lambda: allowed.send(BOB, 'Bob', 'hello')) == 'refused_recipient_not_allowed'
    assert allowed.driver.calls == []


# A recipient that changes while the send runs --------------------------------------------------------------------------


def cancel(world):
    world.gone = True


def turn_off(world):
    world.enabled = False


def empty_allowlist(world):
    world.allowed = set()


def become_group(world):
    world.chats[ALICE] = Recipient('Alice', 'group', 1, ('older',))


def rename(world):
    world.chats[ALICE] = Recipient('Alice B', 'direct', 1, ('older',))


def swap_with_bob(world):
    world.chats[ALICE] = Recipient('Bob', 'direct', 1, ('older',))   # the same ID now means another chat


def share_the_name(world):
    world.chats[ALICE] = Recipient('Alice', 'direct', 2, ('older',))


def lose_the_name(world):
    world.chats[ALICE] = Recipient(None, 'direct', 1, ('older',))


def vanish(world):
    del world.chats[ALICE]


LATE_CHANGES = [(cancel, 'send_cancelled'), (turn_off, 'send_disabled'),
                (empty_allowlist, 'refused_recipient_not_allowed'), (become_group, 'refused_state_changed'),
                (rename, 'refused_state_changed'), (swap_with_bob, 'refused_state_changed'),
                (share_the_name, 'refused_recipient_ambiguous'), (lose_the_name, 'refused_recipient_unnamed'),
                (vanish, 'conversation_not_found')]


@pytest.mark.parametrize('change, expected', LATE_CHANGES)
def test_a_change_during_the_wait_for_the_lock_touches_nothing(tmp_path, change, expected):
    """Another send can hold the lock for a long time. What changed in that time is seen before the first step."""
    world = World(tmp_path)
    world.on_lock = lambda: change(world)
    assert code(world.send) == expected
    assert world.driver.calls == [] and world.log.blocks() == {} and events(world.log) == []


@pytest.mark.parametrize('after, expected', [
    (Recipient('Alice', 'group', 1, ('older',)), 'refused_state_changed'),          # same name, now a group
    (Recipient('Alice ', 'direct', 1, ('older',)), 'refused_state_changed'),         # renamed by one space
    (Recipient('Alice\u0301', 'direct', 1, ('older',)), 'refused_state_changed'),    # renamed by a combining mark
    (Recipient('\uff21lice', 'direct', 1, ('older',)), 'refused_state_changed'),     # a look-alike first letter
    (Recipient('Bob', 'direct', 1, ('older',)), 'refused_state_changed'),            # the ID now means another chat
    (Recipient('Alice', 'direct', 2, ('older',)), 'refused_recipient_ambiguous'),    # a second chat took the same name
    (Recipient('Alice', 'direct', 0, ('older',)), 'refused_recipient_ambiguous'),
    (Recipient(None, 'direct', 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('Alice', None, 1, ('older',)), 'refused_recipient_unnamed'),
    (Recipient('Alice\u200b', 'direct', 1, ('older',)), 'refused_recipient_name_unsafe')])
def test_a_recipient_that_is_different_at_the_second_read_is_refused(tmp_path, after, expected):
    world = World(tmp_path)
    world.on_lock = lambda: world.chats.__setitem__(ALICE, after)
    assert code(world.send) == expected
    assert world.driver.calls == [] and events(world.log) == []


@pytest.mark.parametrize('change, expected', LATE_CHANGES)
def test_a_change_while_the_chat_opens_writes_nothing(tmp_path, change, expected):
    """Finding the chat can take long. What changed in that time is seen before any text is written."""
    world = World(tmp_path)
    open_chat = world.driver.open_chat

    def slow_open(pid, name, kind):
        open_chat(pid, name, kind)
        change(world)
    world.driver.open_chat = slow_open
    assert code(world.send) == expected
    assert world.driver.calls == ['pid', 'activate', 'open'] and world.driver.composer == ''
    assert world.log.blocks() == {}
    assert [e['event'] for e in events(world.log)] == ['refused']     # the chat was opened: every refusal counts


@pytest.mark.parametrize('change, expected', LATE_CHANGES)
def test_a_change_after_the_text_is_written_presses_nothing(tmp_path, change, expected):
    """The last look is right before the press: the text is taken back out, the chat is not left blocked, and the
    same message can be sent later."""
    world = World(tmp_path)
    set_composer = world.driver.set_composer

    def then_change(pid, name, kind, text, proof):
        set_composer(pid, name, kind, text, proof)
        change(world)
    world.driver.set_composer = then_change
    assert code(world.send) == expected
    assert world.driver.calls == ['pid', 'activate', 'open', 'set:hello', 'clear']
    assert world.driver.composer == '' and world.driver.bubbles == ['older']
    assert world.log.blocks() == {}
    records = events(world.log)
    assert [e['event'] for e in records][:2] == ['attempt', 'result'] and records[1]['state'] == 'refused_before_press'
    # Nothing was pressed, so the same text is not a duplicate once the change is undone.
    world.driver.set_composer = set_composer
    world.gone, world.enabled, world.allowed = False, True, None
    world.chats[ALICE] = Recipient('Alice', 'direct', 1, ('older',))
    world.time += 5
    assert world.send()['state'] == 'sent'


@pytest.mark.parametrize('change, expected', [(cancel, 'send_cancelled'), (turn_off, 'send_disabled'),
                                              (empty_allowlist, 'refused_recipient_not_allowed')])
@pytest.mark.parametrize('read, calls', [(2, []), (3, ['pid', 'activate', 'open']),
                                         (4, ['pid', 'activate', 'open', 'set:hello', 'clear'])])
def test_a_change_during_the_database_read_of_a_check_is_seen_by_that_check(tmp_path, change, expected, read, calls):
    """The read of the recipient can wait behind another reader. The switch, the allowlist and the caller are
    looked at after it, so a change in that time stops the send at this check and not at the next one."""
    world = World(tmp_path)
    world.on_resolve[read] = lambda: change(world)
    assert code(world.send) == expected
    assert world.driver.calls == calls and world.driver.bubbles == ['older'] and world.log.blocks() == {}


def test_the_recipient_is_read_again_before_each_window_step(tmp_path):
    """One read for the request and one before each of: the first step, the write, the press."""
    world = World(tmp_path)
    assert world.send()['state'] == 'sent'
    assert world.resolved == [ALICE] * 4


@pytest.mark.parametrize('helper_code, expected', [('helper_unavailable', 'send_helper_unavailable'),
                                                   ('helper_untrusted', 'send_helper_untrusted')])
def test_a_helper_that_cannot_be_built_at_the_first_send_touches_nothing(tmp_path, helper_code, expected):
    """The helper is built at the first send. A build that fails shows at the first question to the window."""
    from wechat_bridge.send.driver import UiError
    world = World(tmp_path)

    def no_helper():
        raise UiError(helper_code)
    world.driver.trusted = no_helper
    assert code(world.send) == expected
    assert world.driver.calls == [] and world.log.blocks() == {} and events(world.log) == []


def test_another_account_in_the_window_is_refused_before_wechat_comes_forward(tmp_path):
    world = World(tmp_path)

    def other_account(pid):
        raise BridgeError('refused_wrong_account')
    world.sender.check_account = other_account
    assert code(world.send) == 'refused_wrong_account'
    assert world.driver.calls == ['pid']


def test_a_call_the_client_gave_up_on_before_the_first_step_touches_nothing(tmp_path):
    world = World(tmp_path)
    world.gone = True
    assert code(world.send) == 'send_cancelled'
    assert world.driver.calls == [] and events(world.log) == []


@pytest.mark.parametrize('error', [RuntimeError('window gone'), KeyboardInterrupt()])
def test_an_unexpected_error_after_the_text_is_written_takes_the_text_back_out(tmp_path, error):
    """Between the write and the press only known refusals are expected. Any other error still leaves no text of
    ours in the chat, presses nothing and leaves no block."""
    world = World(tmp_path)
    state, looks = world.driver.state, []

    def fail_after_the_write(pid):
        looks.append(world.driver.composer)
        if world.driver.composer == 'hello':
            raise error
        return state(pid)
    world.driver.state = fail_after_the_write
    with pytest.raises(type(error)):
        world.send()
    assert world.driver.calls == ['pid', 'activate', 'open', 'set:hello', 'clear']
    assert world.driver.composer == '' and world.driver.bubbles == ['older'] and world.log.blocks() == {}
    assert [e['event'] for e in events(world.log)] == ['refused']     # the chat was opened: it counts toward the limits
    world.time += 1
    assert code(lambda: world.send(text='next')) == 'throttled' and world.driver.calls.count('open') == 1


# Unintended and repeated sends -----------------------------------------------------------------------------------------


def test_a_repeated_call_does_not_send_twice(tmp_path):
    world = World(tmp_path)
    assert world.send()['state'] == 'sent'
    assert code(world.send) == 'throttled'                      # at once: the interval between sends
    world.time += 5
    assert code(world.send) == 'duplicate_send'                 # the same text to the same chat inside ten minutes
    assert world.driver.calls.count('click') == 1 and world.driver.bubbles == ['older', 'hello']


def test_a_second_call_while_a_send_runs_is_refused(tmp_path):
    world = World(tmp_path)
    inner = []
    open_chat = world.driver.open_chat

    def reenter(pid, name, kind):
        open_chat(pid, name, kind)
        inner.append(code(lambda: world.send(BOB, 'Bob', 'second')))
    world.driver.open_chat = reenter
    assert world.send()['state'] == 'sent'
    assert inner == ['refused_busy'] and world.driver.calls.count('click') == 1


def test_a_send_that_could_not_be_confirmed_blocks_the_chat_and_names_it(tmp_path):
    world = World(tmp_path)
    world.driver.echo = False
    reply = world.send()
    assert reply['state'] == 'unconfirmed' and reply['conversation_id'] == ALICE
    assert reply['recipient'] == {'display_name': 'Alice', 'kind': 'direct'}
    world.time += 10 ** 6
    assert code(lambda: world.send(text='other words')) == 'refused_conversation_blocked'
    assert world.driver.calls.count('click') == 1
