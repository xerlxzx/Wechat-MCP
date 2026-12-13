"""Each guard of the send sequence refuses by itself.

One test changes one fact and leaves every other check satisfied, so a guard that is gone shows as a failure here.
A fake window; all names and texts are made up.
"""
import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send.driver import UiError, WindowState
from wechat_bridge.send.recipient import Recipient, message_conversation, resolve_recipient
from wechat_bridge.send.sender import Sender
from tests.unit.test_send import code, events
from tests.unit.test_send_recipient import ALICE, BOB, IN_ALICE, World

WRITTEN = ['pid', 'activate', 'open', 'set:hello']


def after(world, step, change):
    """Let the window answer through `change` once `step` is in its calls."""
    state = world.driver.state

    def scripted(pid):
        now = state(pid)
        return change(now) if step in world.driver.calls else now
    world.driver.state = scripted


def shows(**fields):
    return lambda now: WindowState(**({'title': now.title, 'count_label': now.count_label,
                                       'composer_text': now.composer_text, 'send_enabled': now.send_enabled,
                                       'bubbles': now.bubbles} | fields))


# The request --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('conversation_id', [ALICE + 'f', ALICE + '\n', ALICE + ' ', 'x' + ALICE, ALICE[:-1], ALICE.upper(),
                                             ALICE.encode(), None, 7])
def test_an_id_that_is_not_exactly_one_conversation_id_is_refused_before_any_lookup(tmp_path, conversation_id):
    world = World(tmp_path)
    assert code(lambda: world.send(conversation_id)) == 'invalid_id'
    assert world.resolved == [] and world.driver.calls == []


@pytest.mark.parametrize('name', ['', None, 7, b'Alice', ['Alice'], ('Alice',), True])
def test_a_name_that_is_empty_or_not_text_is_refused_before_any_lookup(tmp_path, name):
    world = World(tmp_path)
    assert code(lambda: world.send(name=name)) == 'refused_recipient_mismatch'
    assert world.resolved == [] and world.driver.calls == []


# The switch and the allowlist come before the recipient --------------------------------------------------------------


@pytest.mark.parametrize('chat', [Recipient('Alice', 'direct', 1, ('older',)), Recipient('Alice', 'direct', 2, ('older',)),
                                  Recipient(None, 'direct', 1, ('older',)), Recipient('Alice\u200b', 'direct', 1, ('older',)), None])
def test_with_sending_off_the_answer_is_send_disabled_and_no_chat_is_read(tmp_path, chat):
    """The first answer does not depend on the chat: a caller cannot learn about a chat while sending is off."""
    world, asked = World(tmp_path), []
    world.sender.confirm = lambda *shown: asked.append(shown) or True
    world.enabled = False
    world.chats = {ALICE: chat} if chat else {}
    assert code(lambda: world.send()) == 'send_disabled'
    assert code(lambda: world.send(name='Bob', context_message_id=IN_ALICE)) == 'send_disabled'
    assert world.resolved == [] and asked == [] and world.driver.calls == []


@pytest.mark.parametrize('chat', [Recipient('Alice', 'direct', 1, ('older',)), Recipient('Alice', 'direct', 2, ('older',)),
                                  Recipient(None, 'direct', 1, ('older',)), Recipient('Alice\u200b', 'direct', 1, ('older',)), None])
def test_a_chat_off_the_allowlist_is_refused_as_not_allowed_and_is_not_read(tmp_path, chat):
    world, asked = World(tmp_path), []
    world.sender.confirm = lambda *shown: asked.append(shown) or True
    world.allowed = {BOB}
    world.chats = {ALICE: chat} if chat else {}
    assert code(lambda: world.send()) == 'refused_recipient_not_allowed'
    assert code(lambda: world.send(name='Bob', context_message_id=IN_ALICE)) == 'refused_recipient_not_allowed'
    assert world.resolved == [] and asked == [] and world.driver.calls == []


# The terminal question of the command line -----------------------------------------------------------------------------


@pytest.mark.parametrize('answer', [None, False, 0, 1, 'yes', 'y', [True], object()])
def test_only_the_answer_true_lets_a_send_with_a_question_go_on(tmp_path, answer):
    world, asked = World(tmp_path), []
    world.sender.confirm = lambda *shown: asked.append(shown) or answer
    assert code(lambda: world.send()) == 'send_cancelled'
    assert asked == [('Alice', 'direct', 'hello')] and world.driver.calls == [] and events(world.log) == []


def test_the_answer_true_sends(tmp_path):
    world = World(tmp_path)
    world.sender.confirm = lambda *shown: True
    assert world.send()['state'] == 'sent'


# The window before the text is written ---------------------------------------------------------------------------------


@pytest.mark.parametrize('fields', [{'composer_text': None}, {'send_enabled': None},
                                    {'composer_text': None, 'send_enabled': None}])
def test_a_window_whose_input_box_or_send_control_cannot_be_read_gets_no_text(tmp_path, fields):
    world = World(tmp_path)
    after(world, 'open', shows(**fields))
    assert code(lambda: world.send()) == 'refused_ui_unavailable'
    assert world.driver.calls == ['pid', 'activate', 'open'] and world.driver.composer == ''


# The window after the text is written: every part of the look is needed --------------------------------------------------


@pytest.mark.parametrize('fields', [
    {'composer_text': 'hello!'},            # the box holds other text
    {'composer_text': 'hell'},
    {'composer_text': 'hello\n'},
    {'composer_text': None},
    {'send_enabled': False},                # the control is off
    {'send_enabled': None},
    {'title': 'Bob'},                       # another chat is in front
    {'title': 'Alice '},
    {'title': None},
    {'count_label': '(3)'},                 # a group with the same title
])
def test_a_window_that_differs_in_one_point_after_the_write_is_not_pressed(tmp_path, fields):
    world = World(tmp_path)
    after(world, 'set:hello', shows(**fields))
    assert code(lambda: world.send()) == 'refused_composer_mismatch'
    assert world.driver.calls == WRITTEN + ['clear'] and world.driver.bubbles == ['older']
    assert world.log.blocks() == {} and 'attempt' not in [event.get('event') for event in events(world.log)]


@pytest.mark.parametrize('failing', ['set_composer', 'state'])
def test_a_window_error_at_the_write_takes_the_text_back_out(tmp_path, failing):
    world = World(tmp_path)
    if failing == 'set_composer':
        write = world.driver.set_composer

        def set_composer(pid, name, kind, text, proof):
            write(pid, name, kind, text, proof)      # the text is in the box, then the helper reports an error
            raise UiError('ui_unavailable')
        world.driver.set_composer = set_composer
    else:
        state = world.driver.state

        def failing_state(pid):
            if 'set:hello' in world.driver.calls:
                raise UiError('ui_unavailable')
            return state(pid)
        world.driver.state = failing_state
    assert code(lambda: world.send()) == 'refused_ui_unavailable'
    assert world.driver.calls == WRITTEN + ['clear'] and world.driver.composer == ''
    assert world.driver.bubbles == ['older'] and world.log.blocks() == {}


# After the press: `sent` needs the same chat, an empty box and the one new message ---------------------------------------


@pytest.mark.parametrize('fields', [{'title': 'Bob'}, {'title': None}, {'count_label': '(3)'},
                                    {'composer_text': 'hello'}, {'composer_text': 'x'}, {'composer_text': None}])
def test_a_window_that_differs_in_one_point_after_the_press_is_not_reported_as_sent(tmp_path, fields):
    world = World(tmp_path)
    after(world, 'click', shows(**fields))
    reply = world.send()
    assert reply['state'] == 'unconfirmed' and reply['conversation_id'] == ALICE
    assert world.driver.calls.count('click') == 1 and [block['state'] for block in world.log.blocks().values()] == ['unconfirmed']
    assert code(lambda: world.send(text='again')) == 'refused_conversation_blocked'


@pytest.mark.parametrize('error', [UiError('ui_unavailable'), RuntimeError('window gone'), KeyboardInterrupt()])
def test_an_error_while_the_window_is_read_after_the_press_is_unconfirmed_never_sent(tmp_path, error):
    world = World(tmp_path)
    state = world.driver.state

    def failing_state(pid):
        if 'click' in world.driver.calls:
            raise error
        return state(pid)
    world.driver.state = failing_state
    reply = world.send()
    assert reply['state'] == 'unconfirmed'
    assert world.driver.calls.count('click') == 1 and [block['state'] for block in world.log.blocks().values()] == ['unconfirmed']


# The lookups -------------------------------------------------------------------------------------------------------


class Chats:
    """A live layer stand-in with conversations only."""
    def __init__(self, *conversations):
        self.conversations = [{'conversation_id': cid, 'source_username': user, 'display_name': name, 'kind': 'direct'}
                              for cid, user, name in conversations]

    def directory(self):
        return self.conversations, []

    def proof_texts(self, conversation_id):
        return ('a line of this chat',)


def test_a_second_conversation_with_the_name_counts_without_any_contact_row(tmp_path):
    assert resolve_recipient(None, ALICE, repository=Chats((ALICE, 'fictional-a', 'Alice'))).name_count == 1
    for other in ('Alice', 'ALICE', 'A lice', '\u0410lice'):
        both = Chats((ALICE, 'fictional-a', 'Alice'), (BOB, 'fictional-b', other))
        assert resolve_recipient(None, ALICE, repository=both).name_count == 2, ascii(other)
    apart = Chats((ALICE, 'fictional-a', 'Alice'), (BOB, 'fictional-b', 'Bob'))
    assert resolve_recipient(None, ALICE, repository=apart).name_count == 1


def test_an_id_that_two_records_share_names_no_conversation(tmp_path):
    twice = Chats((ALICE, 'fictional-a', 'Alice'), (ALICE, 'fictional-b', 'Bob'))
    assert code(lambda: resolve_recipient(None, ALICE, repository=twice)) == 'conversation_not_found'
    assert code(lambda: resolve_recipient(None, ALICE, repository=Chats())) == 'conversation_not_found'


@pytest.mark.parametrize('failure', [None, 'message_not_found'])
def test_the_message_lookup_without_a_live_layer_opens_one_reads_the_row_and_closes_it(monkeypatch, failure):
    from wechat_bridge.search import live
    opened = []

    class Layer:
        def __init__(self, config, adapter_factory=None):
            self.asked, self.closed = [], False
            opened.append((self, config, adapter_factory))

        def message_conversation(self, message_id):
            self.asked.append(message_id)
            if failure:
                raise BridgeError(failure)
            return BOB

        def close(self):
            self.closed = True
    monkeypatch.setattr(live, 'LiveRepository', Layer)
    config, factory = object(), object()
    if failure:
        assert code(lambda: message_conversation(config, IN_ALICE, adapter_factory=factory)) == failure
    else:
        assert message_conversation(config, IN_ALICE, adapter_factory=factory) == BOB
    (layer, seen_config, seen_factory), = opened
    assert seen_config is config and seen_factory is factory and layer.asked == [IN_ALICE] and layer.closed


def test_the_message_lookup_reads_through_the_live_layer_it_is_given():
    class Layer:
        def message_conversation(self, message_id):
            return {IN_ALICE: ALICE}[message_id]
    assert message_conversation(None, IN_ALICE, repository=Layer()) == ALICE


# The help text ------------------------------------------------------------------------------------------------------


def test_each_send_refusal_that_asks_for_a_new_request_has_its_own_help_text():
    from wechat_bridge.core.error_help import error_help
    from wechat_bridge.core.next_action import for_error
    general = error_help('no_such_code', 'fix_request')['message']
    texts = {}
    for refusal in ('refused_recipient_mismatch', 'refused_context_mismatch'):
        assert for_error(refusal) == 'fix_request'
        texts[refusal] = error_help(refusal, 'fix_request')['message']
        assert texts[refusal] != general and texts[refusal].startswith('Nothing was sent')
    assert len(set(texts.values())) == 2
    assert 'context' in texts['refused_context_mismatch'] and 'Do not drop context_message_id' in texts['refused_context_mismatch']
    assert 'ask the user' in texts['refused_recipient_mismatch'] and 'ask the user' in texts['refused_context_mismatch']
