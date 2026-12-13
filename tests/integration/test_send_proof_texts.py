"""proof_texts on synthetic databases, and the send tool on a fake window that shows the wrong chat.

A proof text is a recent text message that the databases hold for one conversation and for no other conversation.
The send path writes and presses only in a chat that shows one. The account is the one of
tests/integration/test_send_recipient_independent.py: "Dana Quill" and "Érin Vale" (direct, one line each) and
"Fictional group" (its only text is "Known message", under three newer messages of other types).
"""
import hashlib

import pytest

from tests.integration.test_send_recipient_independent import (
    DANA, ERIN, GROUP, LINES, Window, clicks, direct_window, error_of, run_tool, send, touched, world, write_sql)
from tests.support.errors import tool_error
from tests.support.golden import COLUMNS, FILE_TYPE, TABLE_SQL
from tests.unit.test_send import code
from wechat_bridge.search.live import (
    PROOF_MAX_CHARACTERS, PROOF_MAX_TEXTS, PROOF_MIN_CHARACTERS, PROOF_NEAR, PROOF_TAIL, LiveRepository)

IMAGE = (3, '<msg><img /></msg>')
ROWIDS = iter(range(1000, 10 ** 6))   # above every row of the base account


def add_chat(case, username, name, messages, *, known=False):
    """A direct chat with one message per item, oldest first. An item is a text or (local_type, content)."""
    rowid = next(ROWIDS)
    table = 'Msg_' + hashlib.md5(username.encode()).hexdigest()
    if not known:
        write_sql(case, 'contact/contact.db', f"INSERT INTO contact VALUES({rowid},'{username}','{name}','')")
        write_sql(case, 'session/session.db', f"INSERT INTO SessionTable VALUES('{username}',0)")
    statements = [] if known else [f"INSERT INTO Name2Id(rowid,user_name,is_session) VALUES({rowid},'{username}',1)",
                                   TABLE_SQL.format(table)]
    for item in messages:
        local_type, content = (1, item) if isinstance(item, str) else item
        statements.append(f"INSERT INTO {table}({COLUMNS}) SELECT COALESCE(MAX(local_id),0)+1,"
                          f"COALESCE(MAX(local_id),0)+{rowid}000,{local_type},{rowid},"
                          f"1700001000+COALESCE(MAX(local_id),0),'{content}',0 FROM {table}")
    if statements:
        write_sql(case, 'message/message_0.db', *statements)


def more(case, username, *messages):
    add_chat(case, username, None, messages, known=True)


@pytest.fixture
def live(world):
    repository = LiveRepository(world.config)
    yield repository
    repository.close()


def proofs(repository):
    """Display name -> proof texts of every conversation."""
    conversations, _ = repository.directory()
    return {c['display_name']: repository.proof_texts(c['conversation_id']) for c in conversations}


def test_each_chat_proves_itself_by_the_text_that_only_it_holds(world, live):
    found = proofs(live)
    assert found[DANA] == ('A line for Dana',) and found[ERIN] == ('A line for Erin',)
    assert found[GROUP] == ('Known message',)       # the text is found under newer messages of other types
    assert found['Same name'] == ()                 # a chat without a message proves nothing


def test_a_text_that_a_second_chat_holds_is_no_proof_for_either(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['A line for Dana', 'Only Frank has this'])
    found = proofs(live)
    assert found[DANA] == () and found['Frank Moss'] == ('Only Frank has this',)
    assert found[ERIN] == ('A line for Erin',)


def test_a_greeting_that_every_new_chat_holds_proves_none_of_them(world, live):
    for number in range(3):
        add_chat(world, f'fictional-new-{number}', f'New Friend {number}', ['I have accepted your request. Now we can chat.'])
    found = proofs(live)
    assert [found[f'New Friend {n}'] for n in range(3)] == [(), (), ()]
    more(world, 'fictional-new-1', 'See you at nine')
    assert proofs(live)['New Friend 1'] == ('See you at nine',) and proofs(live)['New Friend 0'] == ()


def test_the_texts_come_newest_first_and_once_each(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['first', 'second', 'second', IMAGE, 'third'])
    assert proofs(live)['Frank Moss'] == ('third', 'second', 'first')


def test_a_text_that_a_group_and_a_direct_chat_both_hold_is_no_proof_for_either(world, live):
    """The kind of a chat makes no difference: the text must be in one conversation only."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['Known message', 'Only Frank has this'])
    found = proofs(live)
    assert found['Frank Moss'] == ('Only Frank has this',) and found[GROUP] == ()


def test_a_very_short_text_is_no_proof(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['x' * PROOF_MIN_CHARACTERS, 'y' * (PROOF_MIN_CHARACTERS - 1), 'ok',
                                                      '\u597d\u7684'])
    assert proofs(live)['Frank Moss'] == ('x' * PROOF_MIN_CHARACTERS,)


def test_a_file_name_or_reply_text_in_another_chat_also_makes_a_text_no_proof(world, live):
    """Another chat could show the same words in a message of another type, so those count against a text too."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['plan.txt', 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed',
             [(FILE_TYPE, '<msg><appmsg><type>6</type><title>plan.txt</title></appmsg></msg>')])
    found = proofs(live)
    assert found['Frank Moss'] == ('kept',)
    assert found['Gail Reed'] == ()                 # a file name is never a proof text itself


def test_only_text_messages_are_proof_texts(world, live):
    add_chat(world, 'fictional-gail', 'Gail Reed',
             ['a text', (FILE_TYPE, '<msg><appmsg><type>6</type><title>notes.txt</title></appmsg></msg>'), IMAGE])
    assert proofs(live)['Gail Reed'] == ('a text',)


@pytest.mark.parametrize('newer, expected', [(PROOF_NEAR - 1, ('old text',)), (PROOF_NEAR, ())])
def test_a_text_under_too_many_newer_messages_is_no_proof(world, live, newer, expected):
    """The window shows the newest messages, so only a text among the newest PROOF_NEAR messages is asked for."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['old text'] + [IMAGE] * newer)
    assert proofs(live)['Frank Moss'] == expected


@pytest.mark.parametrize('newer, expected', [(PROOF_TAIL - 1, ()), (PROOF_TAIL, ('shared text',))])
def test_another_chat_counts_with_its_newest_messages_only(world, live, newer, expected):
    """Known limit: a text that the other chat holds deeper than its newest PROOF_TAIL messages does not count."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['shared text'] + [f'filler {n}' for n in range(newer)])
    assert proofs(live)['Frank Moss'] == expected


def test_the_number_and_the_length_of_proof_texts_are_bounded(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', [f'text {n}' for n in range(PROOF_MAX_TEXTS + 3)])
    assert proofs(live)['Frank Moss'] == tuple(f'text {n}' for n in range(PROOF_MAX_TEXTS + 2, 2, -1))
    add_chat(world, 'fictional-gail', 'Gail Reed', ['x' * PROOF_MAX_CHARACTERS, 'y' * (PROOF_MAX_CHARACTERS + 1)])
    assert proofs(live)['Gail Reed'] == ('x' * PROOF_MAX_CHARACTERS,)
    assert PROOF_MIN_CHARACTERS == 4 and PROOF_MAX_CHARACTERS == 500 and PROOF_MAX_TEXTS == 6 and PROOF_NEAR == 12 and PROOF_TAIL == 40


def test_a_new_message_in_another_chat_is_seen_at_the_next_call(world, live):
    """One live layer, two calls: the second call must not answer from what the first one read."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['hello there'])
    assert proofs(live)[DANA] == ('A line for Dana',)
    more(world, 'fictional-frank', 'A line for Dana')
    assert proofs(live)[DANA] == () and proofs(live)['Frank Moss'] == ('hello there',)


def test_an_unknown_or_malformed_conversation_id_has_no_proof(world, live):
    assert code(lambda: live.proof_texts('conversation_' + '0' * 64)) in ('conversation_not_found', 'invalid_id')
    assert code(lambda: live.proof_texts('not an id')) == 'invalid_id'
    assert code(lambda: live.proof_texts(None)) == 'invalid_id'


def test_the_recipient_lookup_carries_the_proof_and_reads_it_only_for_a_unique_name(world, live):
    from wechat_bridge.send.recipient import resolve_recipient
    ids = {c['display_name']: c['conversation_id'] for c in live.directory()[0]}
    found = resolve_recipient(world.config, ids[DANA], repository=live)
    assert (found.display_name, found.kind, found.name_count, found.proof) == (DANA, 'direct', 1, ('A line for Dana',))
    assert resolve_recipient(world.config, ids[DANA]).proof == ('A line for Dana',)      # its own live layer
    assert 'A line for Dana' not in repr(found)
    shared = resolve_recipient(world.config, ids['Same name'], repository=live)
    assert shared.name_count == 2 and shared.proof == ()


# Through the send tool ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize('name, shown', [
    (DANA, ['older']),                                    # the chat on the screen holds none of Dana's texts
    (DANA, ['older', LINES[ERIN]]),                       # it is another chat of the databases under Dana's title
    (DANA, ['older', 'A line for Dana ']),                # nearly the text
    (DANA, []),                                           # nothing shows at all
    (GROUP, ['older', 'plan.txt']),                       # a group with the same title and other messages
])
def test_a_chat_that_the_window_shows_under_the_right_title_with_other_messages_gets_nothing(world, name, shown):
    """WeChat shows some chats under a title that the databases do not hold, so a second chat can have the title
    and the kind of the target. It does not show the target's messages."""
    driver = Window(title='nobody', count='(3)' if name == GROUP else None)

    def open_chat(pid, opened, kind, opening=driver.open_chat):
        opening(pid, opened, kind)
        driver.bubbles = list(shown)
    driver.open_chat = open_chat

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[name], name))
    reply = run_tool(world, driver, body)
    assert reply.structured_content == tool_error('refused_chat_unverified', 'stop_and_report')
    assert touched(driver) == ['activate', 'open'] and driver.composer == '' and driver.bubbles == shown


def test_a_chat_without_a_text_of_its_own_is_refused_before_the_window_is_used(world):
    add_chat(world, 'fictional-frank', 'Frank Moss', [IMAGE])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['I have accepted your request. Now we can chat.'])
    add_chat(world, 'fictional-hana', 'Hana Lind', ['I have accepted your request. Now we can chat.'])
    driver = direct_window(lines={'Gail Reed': 'I have accepted your request. Now we can chat.'})

    async def body(client, chats):
        return [await client.call_tool('send_message', send(chats[name], name))
                for name in ('Frank Moss', 'Gail Reed', 'Hana Lind')]
    for reply in run_tool(world, driver, body):
        assert reply.structured_content == tool_error('refused_recipient_unverifiable', 'ask_user')
    assert driver.calls == []


def test_a_chat_that_shows_its_own_text_gets_the_message(world):
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[ERIN], ERIN))
    reply = run_tool(world, driver, body)
    assert reply.structured_content['state'] == 'sent' and clicks(driver) == ['click']
    assert driver.bubbles == ['older', LINES[ERIN], 'hello'] and driver.proofs == [(LINES[ERIN],)] * 2
