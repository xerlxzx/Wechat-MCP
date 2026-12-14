"""proof_texts on synthetic databases, and the send tool on a fake window that shows the wrong chat.

A proof text is a recent text message that the databases hold for one conversation and for no other conversation.
The send path writes and presses only in a chat that shows one. The account is the one of
tests/integration/test_send_recipient_independent.py: "Dana Quill" and "Érin Vale" (direct, one line each) and
"Fictional group" (its only text is "Known message", under three newer messages of other types).
"""
import hashlib
import html
import time

import pytest

from tests.integration.test_send_recipient_independent import (
    DANA, ERIN, GROUP, LINES, Window, clicks, direct_window, error_of, run_tool, send, touched, world, write_sql)
from tests.support.errors import tool_error
from tests.support.golden import COLUMNS, FILE_TYPE, TABLE_SQL
from tests.unit.test_send import code
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.live import (
    PROOF_MAX_CHARACTERS, PROOF_MAX_TEXTS, PROOF_MIN_CHARACTERS, PROOF_NEAR, PROOF_OTHERS, PROOF_TAIL, LiveRepository,
    stored_texts)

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


# Only messages that show as a bubble count ------------------------------------------------------------------------

NOTICE = (10000, 'A member changed the group name')
PAT = ((62 << 32) | 49, '<msg><appmsg><title>A pat</title><type>62</type></appmsg></msg>')
UNKNOWN = (99, 'a type that this version does not know')


CALL = (50, '<voipmsg type="VoIPBubbleMsg"><VoIPBubbleMsg><msg>A call</msg></VoIPBubbleMsg></voipmsg>')


@pytest.mark.parametrize('filler', [NOTICE, PAT, UNKNOWN, IMAGE, CALL, (FILE_TYPE, '<msg><appmsg><type>6</type><title>a.txt</title></appmsg></msg>')])
def test_notices_in_another_chat_do_not_push_a_text_out_of_the_comparison(world, live, filler):
    """A notice shows as a line between the bubbles, so a text under many notices can still be the newest bubble
    on the screen of the other chat. The bridge does not rely on how WeChat shows a message of any other type
    either: only text messages count toward the 40."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['shared text'] + [filler] * (PROOF_TAIL + 25))
    found = proofs(live)
    assert found['Frank Moss'] == () and found['Gail Reed'] == ()


@pytest.mark.parametrize('filler', [NOTICE, PAT, UNKNOWN])
def test_notices_above_a_text_do_not_make_it_too_old_to_prove_its_chat(world, live, filler):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['still the newest bubble'] + [filler] * (PROOF_NEAR + 30))
    assert proofs(live)['Frank Moss'] == ('still the newest bubble',)


def test_the_text_that_a_reply_in_another_chat_quotes_is_no_proof(world, live):
    """The group holds a reply with the text "A reply" that quotes "Quoted text"."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['Quoted text', 'A reply', 'kept one'])
    assert proofs(live)['Frank Moss'] == ('kept one',)


def test_after_a_new_message_only_the_chat_that_got_it_is_read_again(world, live, monkeypatch):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['hello there'])
    read = []
    real = LiveRepository._text_tail
    monkeypatch.setattr(LiveRepository, '_text_tail', staticmethod(lambda adapter, username, tables: read.append(username) or real(adapter, username, tables)))
    first = proofs(live)
    assert len(read) == len(first) and len(set(read)) == len(read)       # every conversation once
    del read[:]
    assert proofs(live) == first and read == []                          # nothing changed: nothing is read
    more(world, 'fictional-frank', 'A line for Dana', 'and one more')
    erin = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == ERIN)
    assert live.proof_texts(erin) == first[ERIN]
    assert len(read) == 2 and read.count('fictional-frank') == 1         # the chat with the new message, and the asked chat
    del read[:]
    second = proofs(live)
    # An answer that was kept by its checksum is read again when its own chat is asked for: each of them once.
    assert len(read) == len(first) - 2 and len(set(read)) == len(read) and 'fictional-frank' not in read
    assert second[DANA] == () and second['Frank Moss'] == ('and one more', 'hello there') and second[ERIN] == first[ERIN]
    del read[:]
    assert proofs(live) == second and read == []                         # and then nothing is read again


def test_the_text_of_a_notice_in_another_chat_is_no_proof(world, live):
    """A notice is no bubble, so it does not count toward the 40. Its text still counts against a proof."""
    add_chat(world, 'fictional-frank', 'Frank Moss', [NOTICE[1], 'kept one'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['Only Gail has this', NOTICE])
    found = proofs(live)
    assert found['Frank Moss'] == ('kept one',) and found['Gail Reed'] == ('Only Gail has this',)


def test_a_notice_older_than_the_compared_bubbles_does_not_count(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', [NOTICE[1]])
    add_chat(world, 'fictional-gail', 'Gail Reed', [NOTICE] + [f'gail line {n}' for n in range(PROOF_TAIL)])
    assert proofs(live)['Frank Moss'] == (NOTICE[1],)
    add_chat(world, 'fictional-hugo', 'Hugo Lane', [f'hugo line {n}' for n in range(PROOF_TAIL - 1)] + [NOTICE, 'last'])
    assert proofs(live)['Frank Moss'] == ()


def test_a_notice_in_its_own_chat_is_no_proof(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', [(10000, 'Only this notice holds this text')])
    assert proofs(live)['Frank Moss'] == ()


def test_a_message_removed_from_the_asked_chat_is_seen_at_once(world, live):
    """The asked conversation is read again after any change, also when its newest row is the same."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['first line', 'second line'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['Only Gail has this'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('second line', 'first line')
    table = 'Msg_' + hashlib.md5(b'fictional-frank').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET local_type=10000 WHERE local_id=1")
    assert live.proof_texts(frank) == ('second line',)


def test_bubbles_of_another_chat_that_become_notices_bring_an_old_text_back_into_the_comparison(world, live):
    """Another chat holds the text under 40 newer bubbles, so the text proves the first chat. Then 39 of the 40 become
    notices in place, and the newest row stays as it was: the other chat now shows the text as its second bubble."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['shared text'] + [f'gail line {n}' for n in range(PROOF_TAIL)])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET local_type=10000 WHERE local_id BETWEEN 2 AND {PROOF_TAIL}")
    assert live.proof_texts(frank) == ()


def test_bubbles_of_another_chat_that_are_removed_bring_an_old_text_back_into_the_comparison(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['shared text'] + [f'gail line {n}' for n in range(PROOF_TAIL)])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"DELETE FROM {table} WHERE local_id BETWEEN 2 AND {PROOF_TAIL}")
    assert live.proof_texts(frank) == ()


def test_an_old_message_of_another_chat_that_gets_the_text_in_place_is_seen(world, live):
    """The checksum of the compared rows holds the length of each content."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['aaaa', 'bbbb'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='shared text' WHERE local_id=1")
    assert live.proof_texts(frank) == ()


def test_a_content_of_the_same_length_written_in_place_in_another_chat_is_seen_late(world, live, monkeypatch):
    """A stated limit: with the same length and nothing else changed, the kept answer of the other chat stays until
    it is PROOF_KEEP_SECONDS old or that chat gets a new message."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['same length', 'bbbb'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='shared text' WHERE local_id=1")
    assert live.proof_texts(frank) == ('shared text',)
    more(world, 'fictional-gail', 'a new line')
    assert live.proof_texts(frank) == ()


def test_a_kept_answer_is_read_again_when_it_is_old(world, live, monkeypatch):
    import time
    import wechat_bridge.search.live as live_module
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['same length', 'bbbb'])
    add_chat(world, 'fictional-hugo', 'Hugo Lane', ['Only Hugo has this'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    start = time.monotonic()
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='shared text' WHERE local_id=1")
    monkeypatch.setattr(live_module.time, 'monotonic', lambda: start + live_module.PROOF_KEEP_SECONDS - 1)
    assert live.proof_texts(frank) == ('shared text',)
    more(world, 'fictional-hugo', 'one more line')              # any write, so the files change again
    monkeypatch.setattr(live_module.time, 'monotonic', lambda: start + live_module.PROOF_KEEP_SECONDS + 1)
    assert live.proof_texts(frank) == ()


def test_a_write_between_the_read_of_a_chat_and_the_read_of_its_checksum_is_seen_at_the_next_call(world, live, monkeypatch):
    """The other chat gets the text after its messages were read and before its checksum is read. That answer is
    not kept, so the next call reads the chat again."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['Only Gail has this'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    real, wrote = LiveRepository._window_sums, []

    def late(adapter, wanted):
        if wanted and not wrote:       # the first call with rows to check comes after the chats were read
            wrote.append(True)
            more(world, 'fictional-gail', 'shared text')
        return real(adapter, wanted)
    monkeypatch.setattr(LiveRepository, '_window_sums', staticmethod(late))
    assert live.proof_texts(frank) == ('shared text',) and wrote     # read before the write landed
    assert live.proof_texts(frank) == ()


def test_the_checksum_of_the_compared_rows(world):
    """window_sums changes with each column that the kept answer depends on, and only with rows inside the range.
    window_starts gives the first row of the range for a time."""
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    add_chat(world, 'fictional-frank', 'Frank Moss', ['first line', 'second line', 'third line'])
    table = 'Msg_' + hashlib.md5(b'fictional-frank').hexdigest()

    def read(method, value):
        with open_adapter(world.config) as adapter:
            schema = next(s for s, t in adapter.message_tables('fictional-frank'))
            return getattr(adapter, method)(schema, {table: value})[table]

    def sums(lower):
        return read('window_sums', lower)
    assert [read('window_starts', time) for time in (1, 1700001000, 1700001001, 1700001002, 1700009999)] == [1, 1, 2, 3, 4]
    whole, newer = sums(None), sums(2)
    assert whole != newer and sums(4) == 0 and sums(1) == whole
    for change in ("local_type=3", "create_time=1700001001", "message_content='first lin'", "message_content=CAST('first line' AS BLOB)",
                   "WCDB_CT_message_content=4"):
        write_sql(world, 'message/message_0.db', f"UPDATE {table} SET {change} WHERE local_id=1")
        assert sums(None) != whole and sums(2) == newer, change       # row 1 is below the range that starts at row 2
        write_sql(world, 'message/message_0.db', f"DELETE FROM {table} WHERE local_id=1",
                  f"INSERT INTO {table}({COLUMNS}) VALUES (1,1,1,1,1700001000,'first line',0)")
        assert sums(None) == whole
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET create_time=1700005000 WHERE local_id=1")
    assert read('window_starts', 1700001001) == 1                     # a row with a low ID and a late time starts the range
    write_sql(world, 'message/message_0.db', f"DELETE FROM {table} WHERE local_id=2")
    assert sums(None) != whole and sums(2) != newer
    write_sql(world, 'message/message_0.db', f"DELETE FROM {table}")
    assert read('window_starts', 5) == 0 and sums(None) == 0


def test_a_group_text_with_a_sender_prefix_that_the_decoder_kept_counts_without_the_prefix(world, live):
    """A group text is stored as "sender:" and a line break before the words, and the chat shows the words alone.
    The decoder keeps a prefix that names no known sender, so the words count on their own too."""
    from tests.support.schemas import TABLE as group_table
    with_prefix = "'fictional-zed:' || char(10) || 'A line for Dana'"
    write_sql(world, 'message/message_0.db',
              f"INSERT INTO {group_table}({COLUMNS}) SELECT MAX(local_id)+1,MAX(local_id)+990001,1,987654,MAX(create_time)+1,{with_prefix},0 FROM {group_table}")
    assert proofs(live)[DANA] == ()


def test_a_range_that_starts_at_row_zero_is_a_range():
    """An empty table gives the start 0. That is a start like any other, so the conversation keeps its answer; only
    a table whose start could not be read leaves the conversation out."""
    from types import SimpleNamespace
    from wechat_bridge.search.live import LiveRepository
    schema = SimpleNamespace(relative_path='message/message_0.db')
    adapter = SimpleNamespace(window_starts=lambda schema, times: {'empty': 0, 'full': 7})
    wanted = {'two-tables': (((schema, 'empty'), (schema, 'full')), 1700000000), 'short': (((schema, 'full'),), None),
              'unread-table': (((schema, 'full'), (schema, 'missing')), 1700000000)}
    assert LiveRepository._window_starts(adapter, wanted) == {'two-tables': (0, 7), 'short': (None,)}


P = 'a line that two chats could show'
OTHER_FORMS = {
    'link title': ((5 << 32) | 49, f'<msg><appmsg><type>5</type><title>{P}</title><url>https://example.invalid/</url></appmsg></msg>'),
    'mini program title': ((33 << 32) | 49, f'<msg><appmsg><type>33</type><title><![CDATA[{P}]]></title></appmsg></msg>'),
    'chat record description': ((19 << 32) | 49, f'<msg><appmsg><type>19</type><title>Chat history</title><des>{P}</des></appmsg></msg>'),
    'card name': (42, f'<msg username="fictional-card" nickname="{P}" />'),
    'location label': (48, f'<msg><location x="1" y="2" label="{P}" /></msg>'),
    'text node with white space': ((5 << 32) | 49, f'<msg><appmsg><title>\n   {P}\n  </title></appmsg></msg>'),
    'whole content of an unknown type': (99, P),
    'text message with a subtype': ((1 << 32) | 1, P),
    'group form of an unknown type': (99, f'fictional-sender:\n{P}'),
    'title in escaped markup': ((19 << 32) | 49, f'<msg><appmsg><recorditem>&lt;info&gt;&lt;title&gt;{P}&lt;/title&gt;&lt;/info&gt;</recorditem></appmsg></msg>'),
    'title in markup that is escaped twice': ((19 << 32) | 49, f'<msg><a>&amp;lt;title&amp;gt;{P}&amp;lt;/title&amp;gt;</a></msg>'),
    'title in the markup of a CDATA section': ((19 << 32) | 49, f'<msg><appmsg><recorditem><![CDATA[<info><title>{P}</title></info>]]></recorditem></appmsg></msg>'),
    'escaped CDATA in escaped markup': ((19 << 32) | 49, f'<msg><a>&lt;b&gt;&lt;![CDATA[&lt;c n=&quot;{P}&quot;/&gt;]]&gt;&lt;/b&gt;</a></msg>'),
    'entity in a title': ((5 << 32) | 49, '<msg><appmsg><title>' + P.replace('two', '&#116;wo') + '</title></appmsg></msg>'),
}
GREATER = 'a line where 5 > 3 holds'


@pytest.mark.parametrize('form', sorted(OTHER_FORMS))
def test_a_text_that_another_chat_stores_in_a_message_of_another_type_is_no_proof(world, live, form):
    """The other chat could show the words as the label of a link, a card or a location, and a member of that chat
    chooses such a label. Every text that the row stores counts against a proof."""
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', [OTHER_FORMS[form]])
    assert proofs(live)['Frank Moss'] == ('kept',)


@pytest.mark.parametrize('content', [f"'{P}'||char(0)", "X'" + (P.encode() + b'\xff').hex() + "'", "X'" + (b'\xff' + P.encode()).hex() + "'",
                                     "'&lt;" + P + "'"])
def test_a_text_message_that_the_decoder_refuses_still_counts_against_a_proof(world, live, content):
    """A text row with a NUL or with bytes that are not UTF-8 gives the decoder no text. The chat still shows it."""
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content={content} WHERE local_id=1")
    expected = ('kept',) if 'lt;' not in content else ('kept', P)        # "<" and the words are another text
    assert proofs(live)['Frank Moss'] == expected


LINK, PLACE = (5 << 32) | 49, 48
HALVES = ('a line that ', 'two chats could show')
PARSER_FORMS = {
    'white space around the equals sign': (PLACE, f'<msg><location x="1" label = "{P}" /></msg>'),
    'line break before the value': (PLACE, f'<msg><location x="1" label=\n\'{P}\' /></msg>'),
    'two CDATA sections in one title': (LINK, f'<msg><appmsg><title><![CDATA[{HALVES[0]}]]><![CDATA[{HALVES[1]}]]></title></appmsg></msg>'),
    'text and a CDATA section in one title': (LINK, f'<msg><appmsg><title>{HALVES[0]}<![CDATA[{HALVES[1]}]]></title></appmsg></msg>'),
    'comment inside a title': (LINK, f'<msg><appmsg><title>{HALVES[0]}<!-- note -->{HALVES[1]}</title></appmsg></msg>'),
    'processing instruction inside a title': (LINK, f'<msg><appmsg><title>{HALVES[0]}<?x y?>{HALVES[1]}</title></appmsg></msg>'),
    'element inside a title': (LINK, f'<msg><appmsg><title>{HALVES[0]}<b>{HALVES[1]}</b></title></appmsg></msg>'),
    'entity and CDATA in one title': (LINK, '<msg><appmsg><title>a line &#116;hat <![CDATA[two chats could show]]></title></appmsg></msg>'),
    'line break in an attribute': (PLACE, f'<msg><location label="{P.replace(" two", chr(10) + "two")}" /></msg>'),
    'tab in an attribute': (PLACE, f'<msg><location label="{P.replace(" two", chr(9) + "two")}" /></msg>'),
    'quote in a text before the attribute': (PLACE, f'<msg><d>x="</d><location label="{P}" /></msg>'),
    'greater-than sign in an attribute before the title': (LINK, f'<msg><appmsg a="1 > 0"><title>{P}</title></appmsg></msg>'),
}
WRAPPERS = {
    'as it is': lambda xml: xml,
    'after 5,000 elements': lambda xml: xml.replace('<msg>', '<msg>' + '<n/>' * 5000, 1),
    'under 40 levels': lambda xml: '<w>' * 40 + xml + '</w>' * 40,
    'after a document type': lambda xml: '<!DOCTYPE msg [<!ELEMENT msg ANY>]>' + xml,
    'before text that is no markup': lambda xml: xml + ' and < then more " text',
    'after a sender line': lambda xml: 'fictional-sender:\n' + xml,
    'as escaped markup in a record': lambda xml: '<msg><appmsg><recorditem>' + html.escape(xml) + '</recorditem></appmsg></msg>',
    'in a CDATA section of a record': lambda xml: '<msg><appmsg><recorditem><![CDATA[' + xml.replace(']]>', ']]]]><![CDATA[>') + ']]></recorditem></appmsg></msg>',
    'in a root that never closes': lambda xml: '<open><more>' + xml,
}


PARSER_REFUSES = {'after 5,000 elements', 'under 40 levels', 'after a document type', 'in a root that never closes'}


def put(world, username, local_type, payload: bytes, flag=0, local_id=1):
    table = 'Msg_' + hashlib.md5(username.encode()).hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET local_type={local_type}, message_content=X'{payload.hex()}', "
                                             f"WCDB_CT_message_content={flag} WHERE local_id={local_id}")


# A CDATA section cannot hold a CDATA section; the escaped wrapper covers those forms.
PARSER_CASES = [(form, wrapper) for form in sorted(PARSER_FORMS) for wrapper in sorted(WRAPPERS)
                if not (wrapper == 'in a CDATA section of a record' and 'CDATA' in form)]


@pytest.mark.parametrize('form, wrapper', PARSER_CASES)
def test_a_text_that_an_xml_parser_reads_from_a_row_of_another_chat_is_no_proof(world, live, form, wrapper):
    """A member of the other chat chooses the markup. Whatever a parser would read from it as one text counts, also
    when the markup around it is more than the parser of the bridge accepts."""
    local_type, xml = PARSER_FORMS[form]
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', local_type, WRAPPERS[wrapper](xml).encode())
    if wrapper in PARSER_REFUSES:
        # The project's XML parser refuses the row, so the bridge cannot know what the chat shows for it: it gives
        # no proof text to any chat while the row is compared, and no send goes out.
        with pytest.raises(BridgeError) as raised:
            proofs(live)
        assert raised.value.code in ('xml_structure_limit', 'xml_declaration_denied', 'malformed_xml')
    else:
        assert proofs(live)['Frank Moss'] == ('kept',)


@pytest.mark.parametrize('ending', ['\r\n', '\r'])
def test_a_line_end_that_a_parser_reads_as_a_line_feed_counts_against_a_proof(world, live, ending):
    words = 'first line\nsecond line'
    add_chat(world, 'fictional-frank', 'Frank Moss', [words, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, f'<msg><appmsg><title>first line{ending}second line</title></appmsg></msg>'.encode())
    assert proofs(live)['Frank Moss'] == ('kept',)


def _two_frames(xml):
    from compression import zstd
    half = len(xml) // 2
    return zstd.compress(xml[:half]) + zstd.compress(xml[half:])


def _large_window(xml):
    from compression import zstd
    return zstd.compress(xml, options={zstd.CompressionParameter.window_log: 25})


ROW_P = f'<msg><appmsg><title>{P}</title></appmsg></msg>'.encode()
UNREADABLE = {
    'over 1 MiB, not compressed': (lambda: (ROW_P[:-6] + b'<des>' + b'x' * (1 << 20) + b'</des></msg>', 0), 'payload_too_large'),
    'over 1 MiB once unpacked': (lambda: (__import__('compression.zstd').zstd.compress(ROW_P[:-6] + b'<des>' + b'x' * (1 << 20) + b'</des></msg>'), 4), 'payload_too_large'),
    'an unknown compression flag': (lambda: (ROW_P, 9), 'unsupported_compression'),
    'two compressed frames': (lambda: (_two_frames(ROW_P), 4), 'malformed_compression'),
    'a frame and a plain tail': (lambda: (__import__('compression.zstd').zstd.compress(ROW_P) + b'tail', 4), 'malformed_compression'),
    'a frame with a large window': (lambda: (_large_window(ROW_P + b' ' * (1 << 24)), 4), 'payload_too_large'),
}


@pytest.mark.parametrize('form', sorted(UNREADABLE))
def test_a_row_that_cannot_be_read_in_full_stops_the_proof_texts(world, live, form):
    """A row of another chat that the bridge cannot read in full could hold the words. So no proof text is given
    while it is in the compared range, and no send goes out."""
    make, expected = UNREADABLE[form]
    payload, flag = make()
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, payload, flag)
    with pytest.raises(BridgeError) as raised:
        proofs(live)
    assert raised.value.code in (expected, 'malformed_compression', 'payload_too_large')


def test_a_row_that_declares_an_entity_stops_the_proof_texts(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, b'<!DOCTYPE msg [<!ENTITY e "a line that">]><msg><appmsg><title>&e; two chats could show</title></appmsg></msg>')
    with pytest.raises(BridgeError) as raised:
        proofs(live)
    assert raised.value.code == 'xml_declaration_denied'


REFERENCE_FORMS = {
    'zero-padded reference and a comment': '<msg><appmsg><title>&#x' + '0' * 5000 + '61; line that <!-- -->two chats could show</title></appmsg></msg>',
    'two zero-padded decimal references': '<msg><appmsg><title>&#' + '0' * 2600 + '97; line that <!---->two chats could sh&#' + '0' * 2600 + '111;w</title></appmsg></msg>',
    'white space before a split text': '<msg><appmsg><title>' + ' ' * 5000 + 'a line that <!-- -->two chats could show' + '\n' * 3000 + '</title></appmsg></msg>',
    'escaped comment before it': '<msg><a>&lt;!--</a><appmsg><title>&#x' + '0' * 5000 + '61; line that <!-- -->two chats could show</title></appmsg></msg>',
}


@pytest.mark.parametrize('form', sorted(REFERENCE_FORMS))
def test_padding_does_not_move_a_text_past_the_join_limit(world, live, form):
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, REFERENCE_FORMS[form].encode())
    assert proofs(live)['Frank Moss'] == ('kept',)


@pytest.mark.parametrize('reference', ['&#' + '0' * 4400 + '65;', '&#1' + '2' * 4400 + ';', '&#x1' + 'f' * 4400 + ';'])
def test_a_very_long_character_reference_does_not_stop_the_proof_texts(world, live, reference):
    add_chat(world, 'fictional-frank', 'Frank Moss', ['Only Frank has this', 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, f'<msg><appmsg><title>{reference} a title</title></appmsg></msg>'.encode())
    assert proofs(live)['Frank Moss'] == ('kept', 'Only Frank has this')


@pytest.mark.parametrize('title', ['caf&eacute; au lait in the morning', 'caf&eacute; au <!-- -->lait in the morning',
                                   '<b>caf&eacute;</b> au lait in the morning'])
def test_a_named_reference_that_a_browser_knows_counts_against_a_proof(world, live, title):
    """A chat that shows the label with a web view would show "é" for "&eacute;", which an XML parser refuses."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['café au lait in the morning', 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, f'<msg><appmsg><title>{title}</title></appmsg></msg>'.encode())
    assert proofs(live)['Frank Moss'] == ('kept',)


def test_a_split_text_with_a_reference_that_html_maps_to_another_character(world, live):
    words = 'a line\x85with a next-line mark'
    add_chat(world, 'fictional-frank', 'Frank Moss', [words, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, b'<msg><a>&lt;!--</a><appmsg><title>a line&#x85;with a <!-- -->next-line mark</title></appmsg></msg>')
    assert proofs(live)['Frank Moss'] == ('kept',)


def test_a_reference_that_html_maps_to_another_character_counts_as_an_xml_parser_reads_it(world, live):
    words = 'a line\x85with a next-line mark'
    add_chat(world, 'fictional-frank', 'Frank Moss', [words, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', LINK, b'<msg><appmsg><title>a line&#x85;with a next-line mark</title></appmsg></msg>')
    assert proofs(live)['Frank Moss'] == ('kept',)


@pytest.mark.parametrize('around', ['{}\n', '  {}', '\t{} \n'])
def test_a_text_message_of_another_chat_with_white_space_around_it_counts_against_a_proof(world, live, around):
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['placeholder'])
    put(world, 'fictional-gail', 1, around.format(P).encode())
    assert proofs(live)['Frank Moss'] == ('kept',)


def test_text_rows_with_a_subtype_do_not_count_toward_the_compared_messages(world, live):
    """Only a plain text message counts toward the 40. A row of type 1 with a subtype is a row of another type, so
    40 of them do not move an older link out of the comparison."""
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', [OTHER_FORMS['link title']] + [((7 << 32) | 1, f'line {i}') for i in range(PROOF_TAIL)])
    assert proofs(live)['Frank Moss'] == ('kept',)


def test_the_reader_of_stored_texts_gives_what_an_xml_parser_gives():
    """Random documents: every text, tail, joined text and attribute value that the standard parser reads, of a
    length that could be a proof text, is among the stored texts."""
    import random
    import xml.etree.ElementTree as ET
    chance = random.Random(20261213)
    words = ['alpha', 'beta & gamma', 'one < two', 'three > two', 'say "hi"', "it's", 'tab\there', 'line\nbreak', ' edge ', ']] not the end', 'x=y']
    def text():
        return ' '.join(chance.choice(words) for _ in range(chance.randint(1, 3)))
    def written(value):
        cut = chance.randint(0, len(value))
        if chance.random() < 0.3 and ']]>' not in value[cut:]:
            return html.escape(value[:cut], quote=False) + '<![CDATA[' + value[cut:] + ']]>'
        value = html.escape(value, quote=False)
        return value.replace('h', '&#104;', 1) if chance.random() < 0.3 else value
    def element(depth):
        attributes = ''.join(f' a{n}{chance.choice(["=", " = ", "\n="])}"{html.escape(text())}"' for n in range(chance.randint(0, 2)))
        body = written(text()) if chance.random() < 0.8 else ''
        for _ in range(chance.randint(0, 3) if depth < 4 else 0):
            body += chance.choice(['', '<!-- c -->', '<?p i?>']) + element(depth + 1) + (written(text()) if chance.random() < 0.5 else '')
        return f'<e{depth}{attributes}>{body}</e{depth}>' if body or chance.random() < 0.5 else f'<e{depth}{attributes}/>'
    checked = 0
    for _ in range(300):
        document = element(0)
        root = ET.fromstring(document)
        found = set(stored_texts(document.encode()))
        for node in root.iter():
            pieces = [piece for piece in node.itertext()]
            wanted = [node.text, node.tail, *node.attrib.values()] + ([''.join(pieces)] if len(pieces) <= 64 else [])
            for value in wanted:
                if value is not None and 4 <= len(value) <= 500:
                    assert value in found, (document, value)
                    checked += 1
    assert checked > 3000


def test_a_label_with_a_greater_than_sign_counts_against_a_proof(world, live):
    add_chat(world, 'fictional-frank', 'Frank Moss', [GREATER, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', [((5 << 32) | 49, f'<msg><appmsg><title>{GREATER}</title></appmsg></msg>')])
    assert proofs(live)['Frank Moss'] == ('kept',)


def test_a_text_message_that_the_decoder_refuses_is_no_proof_itself(world, live):
    """The proof text is what the chat shows for a text message. For a row that the decoder refuses, the bridge does
    not know the exact text on the screen, so the row gives no proof text."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['kept', 'placeholder'])
    table = 'Msg_' + hashlib.md5(b'fictional-frank').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='Only Frank has this'||char(0) WHERE local_id=2")
    assert proofs(live)['Frank Moss'] == ('kept',)


@pytest.mark.parametrize('payload', [b'<![CDATA[' * 110_000, b'>' * 1_000_000, b'="' * 500_000 + b'x', b"='" * 500_000, b'<a>' * 330_000,
                                     b'&lt;' * 250_000, b'&amp;' * 200_000, b'<a b="' + b'&lt;c d=&quot;' * 70_000, b'x:\n' * 330_000,
                                     b'<a>x' * 250_000, (b'<a>x' * 64 + b'</a>' * 64) * 1900, b'<a b=\'' * 160_000, b'<!--' * 250_000,
                                     b'<?' * 500_000, b'<a k="<![CDATA[' * 60_000 + b'x' + b']]>">' * 60_000,
                                     b''.join(b'<a b="&lt;c d=&quot;%d&quot;&gt;<![CDATA[<e f=\'%d\'>]]>">' % (i, i) for i in range(16_000)),
                                     b'<a>' + b'&amp;lt;b&amp;gt;' * 60_000 + b'</a>', b''.join(b'<%d>%d>' % (i, i) for i in range(60_000))])
def test_a_large_payload_is_read_in_a_bounded_time(payload):
    """A member of a chat chooses the payload. About 1 MB of it must not hold the read for long."""
    started = time.monotonic()
    try:
        stored_texts(payload)
    except BridgeError as error:       # a refusal is also an answer: no proof text while the row is compared
        assert error.code in ('xml_structure_limit', 'xml_declaration_denied', 'malformed_xml', 'payload_too_large')
    assert time.monotonic() - started < 30


def test_what_a_payload_gives_as_texts():
    assert stored_texts(None) == () and stored_texts(b'') == () and stored_texts(b'abc') == ()
    found = stored_texts(b'<msg a="first value" b=\'second value\'><t> padded text </t><c><![CDATA[inside <b> cdata]]></c>'
                         b'<e>fish &amp; chips</e></msg>')
    for text in ('first value', 'second value', ' padded text ', 'padded text', 'inside <b> cdata', 'fish & chips'):
        assert text in found, text
    assert 'sender-name:\nthe words' in stored_texts(b'sender-name:\nthe words') and 'the words' in stored_texts(b'sender-name:\nthe words')
    assert 'word\ufffd one' in stored_texts(b'word\xff one') and 'word one' in stored_texts(b'word\xff one')
    assert stored_texts(b'x' * (PROOF_MAX_CHARACTERS + 1)) == () and len(stored_texts(b'x' * PROOF_MAX_CHARACTERS)) == 1
    assert 'one > two' in stored_texts(b'<t>one > two</t>') and 'one > two' in stored_texts(b'<t a="one > two"/>')
    deep = b'<a>&lt;b&gt;&amp;lt;c&amp;gt;&amp;amp;lt;d&amp;amp;gt;third level&amp;amp;lt;/d&amp;amp;gt;&amp;lt;/c&amp;gt;&lt;/b&gt;</a>'
    assert 'third level' in stored_texts(deep)
    assert PROOF_OTHERS == 1000      # the number that the documents give
    assert 'text after it' in stored_texts(b'<a b="x > y">text after it</a>')


@pytest.mark.parametrize('payload', [b'<!-- <![CDATA[the inner words]]>', b'<!-- a="the inner words"', b'<!-- <a b="x > y">the inner words</a>',
                                     b'<t>all <b>of</b> it', b'<msg><title>the inner words</msg>', b'<a>&nbsp</a><b>&#0;</b>'])
def test_markup_that_the_parser_refuses_stops_the_proof_texts(payload):
    """The bridge cannot know what a chat shows for markup that the project's XML parser refuses. So it gives no
    proof text while such a row is compared, and no send goes out."""
    with pytest.raises(BridgeError) as raised:
        stored_texts(payload)
    assert raised.value.code == 'malformed_xml'


def test_a_stored_document_inside_a_text_that_the_parser_refuses_stops_the_proof_texts():
    with pytest.raises(BridgeError) as raised:
        stored_texts(b'<msg><recorditem>&lt;msg&gt;&lt;title&gt;a line that two chats could show&lt;/msg&gt;</recorditem></msg>')
    assert raised.value.code == 'malformed_xml'


def test_a_plain_row_is_read_with_its_line_ends_and_references_as_a_parser_reads_them():
    assert 'first line\nsecond line' in stored_texts(b'first line\r\nsecond line')
    assert 'a line\x85with a next-line mark' in stored_texts(b'a line&#x85;with a next-line mark')


def test_what_the_parser_reads_from_markup():
    assert 'two parts' in stored_texts(b'<t>two <!-- c -->parts</t>') and 'two parts' in stored_texts(b'<t>two <![CDATA[parts]]></t>')
    assert 'two parts' in stored_texts(b'<t>two <?pi x?>parts</t>')
    assert 'all of it' in stored_texts(b'<t>all <b>of</b> it</t>')
    assert 'a < b & c' in stored_texts(b'<t>a &lt; <![CDATA[b & c]]></t>')
    assert 'a < b &amp; c' in stored_texts(b'<t>a &lt; <![CDATA[b &amp; c]]></t>')       # CDATA keeps its "&amp;" as it is
    assert 'one two' in stored_texts(b'<t a="one\ntwo"/>') and 'one two' in stored_texts(b'<t a="one\r\ntwo"/>')
    assert 'one\ntwo' in stored_texts(b'<t>one\r\ntwo</t>') and 'one\ntwo' in stored_texts(b'<t>one\rtwo</t>')
    assert 'the value' in stored_texts(b'<t a = "the value"/>') and 'the value' in stored_texts(b"<t a\n=\n'the value'/>")
    pieces = b''.join(b'<b>%d</b>' % n for n in range(10, 10 + 100))
    assert ''.join(str(n) for n in range(10, 110)) in stored_texts(b'<t>' + pieces + b'</t>')        # no limit on the pieces
    # Notices that WeChat itself stores: several elements, a bare "&", a lone "<", an XML declaration after a line.
    assert 'a & b < c' in stored_texts(b'<a>x</a> a & b < c <b>y</b>')
    assert 'the title' in stored_texts(b'fictional-sender:\n<?xml version="1.0"?>\n<msg><title>the title</title></msg>')
    assert 'caf\u00e9 au lait' in stored_texts(b'<t>caf&eacute; au lait</t>')                    # an HTML name is text
    assert 'a <b> c d' in stored_texts(b'<t><![CDATA[a <b> c d]]></t>')                         # a lone tag in a text
    assert 'a < b & c' in stored_texts(b'<t><![CDATA[a < b & c]]></t>')                      # valid markup is read as it is
    assert 'a < b & c' in stored_texts(b'<t><![CDATA[a < b & c]]></t> & more')                # also when a repair is needed


def test_known_limit_how_deep_markup_inside_a_text_is_read():
    """Known limit: a text inside markup that is escaped more than 4 times over is not read."""
    def nested(times):
        inner = '<t>the inner words</t>'
        for _ in range(times):
            inner = '<w>' + html.escape(inner) + '</w>'
        return inner.encode()
    assert ['the inner words' in stored_texts(nested(times)) for times in range(7)] == [True] * 5 + [False] * 2


@pytest.mark.parametrize('newer, expected', [(PROOF_OTHERS - 1, ('kept',)), (PROOF_OTHERS, ('kept', P))])
def test_known_limit_the_number_of_rows_of_another_type_that_one_chat_gives(world, live, newer, expected):
    """Known limit: of the rows that are no text message, only the newest PROOF_OTHERS of one chat are compared."""
    add_chat(world, 'fictional-frank', 'Frank Moss', [P, 'kept'])
    add_chat(world, 'fictional-gail', 'Gail Reed', [OTHER_FORMS['link title']] + [NOTICE] * newer)
    assert proofs(live)['Frank Moss'] == expected


def test_the_asked_chat_is_read_again_when_its_answer_was_a_kept_one(world, live):
    """Gail's text changes in place to a text of the same length. A call for Frank keeps Gail's old answer, as the
    stated limit says. A call for Gail herself must not: her proof is what her chat shows now."""
    add_chat(world, 'fictional-frank', 'Frank Moss', ['Only Frank has this'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['aaaa own text'])
    ids = {c['display_name']: c['conversation_id'] for c in live.directory()[0]}
    assert live.proof_texts(ids['Gail Reed']) == ('aaaa own text',)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='bbbb own text' WHERE local_id=1")
    assert live.proof_texts(ids['Frank Moss']) == ('Only Frank has this',)
    assert live.proof_texts(ids['Gail Reed']) == ('bbbb own text',)


def test_an_old_answer_is_read_again_without_any_later_write(world, live, monkeypatch):
    """The 10 minutes also end an answer that no later write would end."""
    import time
    import wechat_bridge.search.live as live_module
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['same length', 'bbbb'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    start = time.monotonic()
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    write_sql(world, 'message/message_0.db', f"UPDATE {table} SET message_content='shared text' WHERE local_id=1")
    assert live.proof_texts(frank) == ('shared text',)          # the stated limit: kept by its checksum
    monkeypatch.setattr(live_module.time, 'monotonic', lambda: start + live_module.PROOF_KEEP_SECONDS - 2)
    assert live.proof_texts(frank) == ('shared text',)
    monkeypatch.setattr(live_module.time, 'monotonic', lambda: start + live_module.PROOF_KEEP_SECONDS + 2)
    assert live.proof_texts(frank) == ()


def test_a_message_file_that_is_replaced_is_read_again(world, live):
    """The file of the message tables is replaced by a copy in which a compared text has another content of the
    same length. The rows give the same checksum, but they are the rows of another file."""
    import os
    import shutil
    from tests.integration.test_send_recipient_independent import storage
    from tests.support.encrypted import Engine
    add_chat(world, 'fictional-frank', 'Frank Moss', ['shared text'])
    add_chat(world, 'fictional-gail', 'Gail Reed', ['same length', 'bbbb'])
    frank = next(c['conversation_id'] for c in live.directory()[0] if c['display_name'] == 'Frank Moss')
    assert live.proof_texts(frank) == ('shared text',)
    database = storage(world) / 'message/message_0.db'
    copy = database.with_name('copy.db')
    for suffix in ('', '-wal', '-shm'):
        if os.path.exists(str(database) + suffix):
            shutil.copy2(str(database) + suffix, str(copy) + suffix)
    table = 'Msg_' + hashlib.md5(b'fictional-gail').hexdigest()
    with Engine(copy) as writer:
        writer.run(f"UPDATE {table} SET message_content='shared text' WHERE local_id=1")
    for suffix in ('', '-wal', '-shm'):
        if os.path.exists(str(copy) + suffix):
            os.replace(str(copy) + suffix, str(database) + suffix)
    assert live.proof_texts(frank) == ()
