"""send_message checked against cases written apart from the main send tests.

Each case runs through the MCP tool on a fake WeChat window, with the real recipient lookup on synthetic databases
and the real account check on a stubbed open-file list. Three synthetic chats with a message each: a group
("Fictional group"), "Dana Quill" (a nickname) and "\u00c9rin Vale" (a remark over the nickname "erin-nick"). The base
account also has a direct chat whose name another contact shares ("Same name").
"""
import asyncio
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import anyio
import pytest

from mcp import Client

from tests.integration.test_mcp_service import service_case
from tests.unit.test_send import Fake
from wechat_bridge.core.config import write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send.account import open_paths as REAL_OPEN_PATHS

DANA, ERIN, GROUP, SHARED = 'Dana Quill', '\u00c9rin Vale', 'Fictional group', 'Same name'
WRITES = ('set:', 'click')
AMBIGUOUS = 'refused_recipient_ambiguous'
TOUCHES = ('activate', 'open', 'set:', 'click', 'clear')


# The synthetic account ---------------------------------------------------------------------------------------------


def storage(case):
    return case.config.account_root / 'db_storage'


def write_sql(case, relative, *statements):
    from tests.support.encrypted import Engine
    with Engine(storage(case) / relative) as writer:
        for statement in statements:
            writer.run(statement)


def build_world(path):
    """The synthetic account plus two direct chats with a message each; sending is left at its default."""
    from tests.support.golden import TABLE_SQL
    case, _ = service_case(path)
    write_sql(case, 'contact/contact.db', "INSERT INTO contact VALUES(60,'fictional-dana','Dana Quill','')",
              "INSERT INTO contact VALUES(61,'fictional-erin','erin-nick','\u00c9rin Vale')")
    write_sql(case, 'session/session.db', "INSERT INTO SessionTable VALUES('fictional-dana',0)",
              "INSERT INTO SessionTable VALUES('fictional-erin',0)")
    statements = []
    for rowid, username, line in ((4, 'fictional-dana', 'A line for Dana'), (5, 'fictional-erin', 'A line for Erin')):
        table = 'Msg_' + hashlib.md5(username.encode()).hexdigest()
        statements += [f"INSERT INTO Name2Id(rowid,user_name,is_session) VALUES({rowid},'{username}',1)",
                       TABLE_SQL.format(table),
                       f"INSERT INTO {table}(local_id,server_id,local_type,real_sender_id,create_time,message_content,"
                       f"WCDB_CT_message_content) VALUES(1,{700 + rowid},1,{rowid},1700000600,'{line}',0)"]
    write_sql(case, 'message/message_0.db', *statements)
    return case


def own_account(config):
    """What lsof lists for a WeChat process that holds the configured account open."""
    return lambda pid, runner=None: [str(config.account_root / 'db_storage/session/session.db')]


@pytest.fixture
def world(tmp_path, monkeypatch):
    from wechat_bridge.send import account
    case = build_world(tmp_path)
    monkeypatch.setattr(account, 'open_paths', own_account(case.config))
    return case


@dataclass(frozen=True)
class Chat:
    conversation_id: str
    kind: str
    message_id: str | None


async def directory(client):
    """Display name -> Chat, from list_conversations and one get_messages call per chat."""
    found = {}
    page = await client.call_tool('list_conversations', {'limit': 200})
    for item in page.structured_content['items']:
        messages = await client.call_tool('get_messages', {'conversation_id': item['conversation_id'], 'limit': 1})
        items = messages.structured_content.get('items') or []
        found[item['display_name']] = Chat(item['conversation_id'], item['kind'], items[0]['message_id'] if items else None)
    return found


# The text message that each synthetic chat holds. A real window shows the messages of the chat that is open, so the
# fake window shows this line after it opens the chat with that name.
LINES = {DANA: 'A line for Dana', ERIN: 'A line for Erin', GROUP: 'Known message'}


class Window(Fake):
    """The fake window, keeping the name, kind and text each step was given, with optional hooks after a step. It
    shows an older bubble and the line of the chat that is open."""
    def __init__(self, *args, after_open=None, after_write=None, open_delay=0.0, record=None, lines=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.after_open, self.after_write, self.open_delay, self.record = after_open, after_write, open_delay, record
        self.seen, self.lines = [], LINES | (lines or {})

    def _note(self):
        if self.record is not None:
            self.record.write_text(json.dumps({'calls': self.calls, 'composer': self.composer}))

    def open_chat(self, pid, name, kind):
        self.seen.append(('open', name, kind))
        super().open_chat(pid, name, kind)
        self.bubbles = ['older'] + ([self.lines[self.title]] if self.title in self.lines else [])
        if self.open_delay:
            time.sleep(self.open_delay)
        self._note()
        if self.after_open:
            self.after_open()

    def set_composer(self, pid, name, kind, text, proof):
        self.seen.append(('set', name, kind, text))
        super().set_composer(pid, name, kind, text, proof)
        self._note()
        if self.after_write and self.composer == text:
            self.after_write()

    def clear_composer(self, pid, name, kind, text):
        self.seen.append(('clear', name, kind, text))
        super().clear_composer(pid, name, kind, text)
        self._note()

    def click_send(self, pid, name, kind, text, proof):
        self.seen.append(('click', name, kind, text))
        try:
            super().click_send(pid, name, kind, text, proof)
        finally:
            self._note()


def direct_window(**kwargs):
    return Window(title='nobody', **kwargs)


def group_window(**kwargs):
    return Window(title='nobody', count='(3)', **kwargs)


def touched(driver):
    return [call for call in driver.calls if call.startswith(TOUCHES)]


def clicks(driver):
    return [call for call in driver.calls if call == 'click']


def run_tool(case, driver, body, **server):
    """Run body(client, chats) against one server with the fake window."""
    from wechat_bridge.mcp.server import create_server

    async def scenario():
        async with Client(create_server(case.config, send_driver=driver, **server)) as client:
            return await body(client, await directory(client))
    return asyncio.run(scenario())


def send(chat, name, text='hello', **extra):
    return {'conversation_id': chat.conversation_id, 'recipient_name': name, 'text': text} | extra


def error_of(reply):
    assert reply.is_error, reply.structured_content
    return reply.structured_content['error']


def reply_text(reply):
    return json.dumps(reply.structured_content, ensure_ascii=False) + ''.join(
        getattr(part, 'text', '') for part in reply.content)


def assert_nothing_private(reply, *private):
    text = reply_text(reply)
    for value in private:
        assert value not in text


def blocks(case):
    from wechat_bridge.send.log import SendLog, send_directory
    return SendLog(send_directory(case.config), b'').blocks()


def send_rows(case):
    from wechat_bridge.send.log import LOG_NAME, send_directory
    path = send_directory(case.config) / LOG_NAME
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# C1: on by default, no person needed; read-only modes --------------------------------------------------------------


def test_with_no_switch_file_the_tool_is_listed_and_a_checked_call_sends(world):
    from wechat_bridge.core.switches import SEND_STATE_FILE
    assert not (world.config.state_dir / SEND_STATE_FILE).exists()
    driver = direct_window()

    async def body(client, chats):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        status = (await client.call_tool('status', {})).structured_content
        reply = await client.call_tool('send_message', send(chats[DANA], DANA))
        return tools, status, reply
    tools, status, reply = run_tool(world, driver, body)
    assert 'send_message' in tools
    assert set(tools['send_message'].input_schema['properties']) == {'conversation_id', 'recipient_name', 'text',
                                                                     'context_message_id'}
    assert status['send']['enabled'] is True and status['send']['reason'] == 'default'
    assert 'confirmation' not in status['send']
    assert reply.structured_content['state'] == 'sent'
    assert touched(driver) == ['activate', 'open', 'set:hello', 'click']


def write_switch(state_dir, content, mode=0o600):
    from wechat_bridge.core.switches import SEND_STATE_FILE
    path = state_dir / SEND_STATE_FILE
    if path.exists() or path.is_symlink():
        path.unlink()
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(mode)
    return path


SWITCHES = [
    # The two files that 0.3.x wrote keep their meaning.
    ({'version': 1, 'enabled': True, 'enabled_at': '2026-01-01T00:00:00+00:00'}, 0o600, True, 'turned_on'),
    ({'version': 1, 'enabled': False}, 0o600, False, 'turned_off'),
    # Anything that is not a readable valid switch is off.
    ('{', 0o600, False, 'switch_unreadable'),
    ('', 0o600, False, 'switch_unreadable'),
    ({'version': 1, 'enabled': 1}, 0o600, False, 'switch_unreadable'),
    ({'version': 1, 'enabled': True}, 0o644, False, 'switch_unreadable'),
    ({'version': 1, 'enabled': True}, 0o000, False, 'switch_unreadable'),
]


@pytest.mark.parametrize('content, mode, listed, reason', SWITCHES)
def test_the_switch_file_decides_whether_the_tool_exists(world, content, mode, listed, reason):
    path = write_switch(world.config.state_dir, content, mode)
    driver = direct_window()

    async def body(client, chats):
        names = {t.name for t in (await client.list_tools()).tools}
        status = (await client.call_tool('status', {})).structured_content
        reply = await client.call_tool('send_message', send(chats[DANA], DANA))
        return names, status, reply
    try:
        names, status, reply = run_tool(world, driver, body)
    finally:
        path.chmod(0o600)
    assert ('send_message' in names) is listed
    assert status['send']['enabled'] is listed and status['send']['reason'] == reason
    assert reply.is_error is not listed
    if not listed:
        assert driver.calls == []


def test_a_symlinked_switch_and_a_folder_in_its_place_are_off(world, tmp_path):
    from wechat_bridge.core.switches import SEND_STATE_FILE
    target = write_switch(tmp_path, {'version': 1, 'enabled': True})
    link = world.config.state_dir / SEND_STATE_FILE
    link.symlink_to(target)
    driver = direct_window()

    async def body(client, chats):
        return {t.name for t in (await client.list_tools()).tools}
    assert 'send_message' not in run_tool(world, driver, body)
    link.unlink()
    link.mkdir()
    assert 'send_message' not in run_tool(world, driver, body)
    assert driver.calls == []


def test_a_state_folder_that_cannot_be_searched_registers_no_send_tool(world):
    from wechat_bridge.core.switches import send_allowed, send_state
    from wechat_bridge.mcp.server import create_server
    state = world.config.state_dir
    state.chmod(0o600)
    try:
        assert send_state(state) == 'unreadable' and send_allowed(state) is False
        server = create_server(world.config, send_driver=direct_window())
    finally:
        state.chmod(0o700)

    async def names():
        async with Client(server) as client:
            return {t.name for t in (await client.list_tools()).tools}
    assert 'send_message' not in asyncio.run(names())


def test_read_only_flag_wins_over_a_switch_that_is_on(world):
    write_switch(world.config.state_dir, {'version': 1, 'enabled': True})
    driver = direct_window()

    async def body(client, chats):
        names = {t.name for t in (await client.list_tools()).tools}
        return names, await client.call_tool('send_message', send(chats[DANA], DANA))
    names, reply = run_tool(world, driver, body, read_only=True)
    assert 'send_message' not in names and reply.is_error and driver.calls == []


def test_disable_send_on_a_running_server_refuses_every_later_call(world):
    from wechat_bridge.core.switches import disable_send
    driver = direct_window()

    async def body(client, chats):
        first = await client.call_tool('send_message', send(chats[DANA], DANA))
        disable_send(world.config.state_dir)
        later = [await client.call_tool('send_message', send(chat, name, 'other'))
                 for chat, name in ((chats[DANA], DANA), (chats[ERIN], ERIN))]
        status = (await client.call_tool('status', {})).structured_content
        return first, later, status
    first, later, status = run_tool(world, driver, body)
    assert first.structured_content['state'] == 'sent'
    assert [error_of(r) for r in later] == ['send_disabled', 'send_disabled']
    assert clicks(driver) == ['click'] and touched(driver) == ['activate', 'open', 'set:hello', 'click']
    assert status['send']['enabled'] is False and status['send']['reason'] == 'turned_off'


# C2: only the conversation that the call names -----------------------------------------------------------------------


def test_swapped_ids_and_names_of_two_real_chats_are_refused_with_no_window_step(world):
    driver = direct_window()

    async def body(client, chats):
        pairs = [(chats[DANA], ERIN), (chats[ERIN], DANA), (chats[GROUP], DANA), (chats[DANA], GROUP),
                 (chats[DANA], 'erin-nick')]   # another chat's nickname names that chat, not this one
        return [await client.call_tool('send_message', send(chat, name)) for chat, name in pairs], chats
    replies, chats = run_tool(world, driver, body)
    assert [error_of(r) for r in replies] == ['refused_recipient_mismatch'] * 5
    assert driver.calls == []
    for reply in replies:
        assert_nothing_private(reply, DANA, ERIN, GROUP, 'erin-nick', *(c.conversation_id for c in chats.values()))


def test_a_nickname_that_only_one_chat_holds_names_that_chat(world):
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[ERIN], 'erin-nick')), chats
    reply, _ = run_tool(world, driver, body)
    assert not reply.is_error, reply.structured_content
    assert reply.structured_content['state'] == 'sent'


@pytest.mark.parametrize('given, expected', [
    ('dana quill', 'refused_recipient_mismatch'),
    ('DANA QUILL', 'refused_recipient_mismatch'),
    ('Dana  Quill', 'refused_recipient_mismatch'),
    (' Dana Quill', 'refused_recipient_mismatch'),
    ('Dana Quill ', 'refused_recipient_mismatch'),
    ('Dana\u00a0Quill', 'refused_recipient_mismatch'),
    ('\uff24\uff41\uff4e\uff41 \uff31\uff55\uff49\uff4c\uff4c', 'refused_recipient_mismatch'),   # fullwidth
    ('D\u0430na Quill', 'refused_recipient_mismatch'),                                          # Cyrillic a
    ('Dana Qu\u0456ll', 'refused_recipient_mismatch'),                                          # Cyrillic i
    ('Dana Quil\u0301l', 'refused_recipient_mismatch'),                                         # combining mark
    ('Dana Quill\u034f', 'refused_recipient_mismatch'),                                         # grapheme joiner
    ('Dana Quill\ufe0f', 'refused_recipient_mismatch'),                                         # variation selector
    ('Dana Quill\u200b', 'refused_recipient_name_unsafe'),                                      # zero-width space
    ('Dana\u200dQuill', 'refused_recipient_name_unsafe'),                                       # zero-width joiner
    ('\u202eDana Quill', 'refused_recipient_name_unsafe'),                                      # bidi override
    ('Dana Quill\n', 'refused_recipient_name_unsafe'),
    ('Dana\x07Quill', 'refused_recipient_name_unsafe'),
    ('Dana', 'refused_recipient_mismatch'),
    ('E\u0301rin Vale', None),                                                                  # NFD of the remark
])
def test_a_name_that_only_looks_like_the_display_name_is_refused(world, given, expected):
    driver = direct_window()
    target = ERIN if given.startswith('E') else DANA

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[target], given))
    reply = run_tool(world, driver, body)
    assert error_of(reply) == (expected or 'refused_recipient_mismatch')
    assert driver.calls == []
    assert_nothing_private(reply, DANA, ERIN, given)


def test_a_direct_chat_whose_name_another_contact_shares_is_refused(world):
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[SHARED], SHARED))
    assert error_of(run_tool(world, driver, body)) == 'refused_recipient_ambiguous'
    assert driver.calls == []


# A second holder of the target's name or of a look-alike of it: a contact (with or without a chat) or a group.
LOOK_ALIKES = {
    'equal': 'Dana Quill',
    'case': 'dANA qUILL',
    'lower case': 'dana quill',
    'upper case': 'DANA QUILL',
    'fullwidth': '\uff24\uff41\uff4e\uff41 \uff31\uff55\uff49\uff4c\uff4c',
    'cyrillic': 'D\u0430n\u0430 Qu\u0456ll',
    'greek': 'D\u03b1na Qu\u03b9ll',
    'spaces': 'Dana   Quill',
    'no space': 'DanaQuill',
    'trailing space': 'Dana Quill ',
    'nbsp': 'Dana\u00a0Quill',
    'ideographic space': 'Dana\u3000Quill',
    'zero width': 'Da\u200bna Quill',
    'word joiner': 'Dana\u2060 Quill',
    'grapheme joiner': 'Dana Quil\u034fl',
    'variation selector': 'Dana Quill\ufe0f',
    'soft hyphen': 'Da\u00adna Quill',
    'math bold': '\U0001d403\U0001d41a\U0001d427\U0001d41a \U0001d410\U0001d42e\U0001d422\U0001d425\U0001d425',
    'digit one for l': 'Dana Qui11',
    'capital I for l': 'Dana QuiII',
}


@pytest.mark.parametrize('variant', sorted(LOOK_ALIKES))
@pytest.mark.parametrize('holder', ['nickname, no chat', 'remark, no chat', 'nickname with a chat',
                                    'remark under another nickname', 'group'])
def test_a_second_holder_of_the_name_or_a_look_alike_makes_it_ambiguous(world, variant, holder):
    value = LOOK_ALIKES[variant]
    quoted = value.replace("'", "''")
    if holder == 'nickname, no chat':
        write_sql(world, 'contact/contact.db', f"INSERT INTO contact VALUES(80,'fictional-twin','{quoted}','')")
    elif holder == 'remark, no chat':
        write_sql(world, 'contact/contact.db', f"INSERT INTO contact VALUES(80,'fictional-twin','Other','{quoted}')")
    elif holder == 'nickname with a chat':
        write_sql(world, 'contact/contact.db', f"INSERT INTO contact VALUES(80,'fictional-twin','{quoted}',NULL)")
        write_sql(world, 'session/session.db', "INSERT INTO SessionTable VALUES('fictional-twin',0)")
    elif holder == 'remark under another nickname':
        write_sql(world, 'contact/contact.db', f"INSERT INTO contact VALUES(80,'fictional-twin','Plain','{quoted}')")
        write_sql(world, 'session/session.db', "INSERT INTO SessionTable VALUES('fictional-twin',0)")
    else:
        write_sql(world, 'contact/contact.db', f"INSERT INTO contact VALUES(80,'fictional-twin@chatroom','{quoted}','')",
                  "INSERT INTO chat_room VALUES(81,'fictional-twin@chatroom','fictional-dana',x'')")
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    reply = run_tool(world, driver, body)
    assert error_of(reply) == 'refused_recipient_ambiguous'
    assert driver.calls == []


@pytest.mark.parametrize('name, other', [('Quill', 'QUILL'), ('Mia', 'MIA'), ('Iris', 'iris'), ('Lili', 'LILI')])
def test_names_that_differ_only_in_case_share_one_skeleton(name, other):
    """Case folding is part of the look-alike skeleton, so a letter i must meet its capital as every other letter
    does ("Mom" and "MOM" already meet)."""
    from wechat_bridge.send.names import name_key
    assert name_key('Mom') == name_key('MOM')
    assert name_key(name) == name_key(other)


def test_a_second_holder_with_the_other_normal_form_of_an_accented_name_makes_it_ambiguous(world):
    write_sql(world, 'contact/contact.db', "INSERT INTO contact VALUES(80,'fictional-twin','E\u0301rin Vale','')")
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[ERIN], ERIN))
    assert error_of(run_tool(world, driver, body)) == 'refused_recipient_ambiguous'
    assert driver.calls == []


# Pairs that the Unicode confusables data lists, and one mark that stays a difference.
NEW_PAIRS = [
    ('Dona Quill', 'D\u0585na Quill', 'refused_recipient_ambiguous'),     # Armenian oh
    ('Dana Quill', '\ua4d3ana Quill', 'refused_recipient_ambiguous'),     # Lisu letter da
    ('Dana Quill', 'Dana Qui\u01c0\u01c0', 'refused_recipient_ambiguous'),  # Latin letter dental click
    ('Emma Quill', 'Ernma Quill', 'refused_recipient_ambiguous'),         # rn for m
    ('Tom Quill', 'Torn Quill', 'refused_recipient_ambiguous'),
    ('ANNA Quill', '\u13aaNNA Quill', 'refused_recipient_ambiguous'),     # Cherokee letter go
    ('Dana Quill', 'Dana Qu\u0130ll', 'refused_recipient_ambiguous'),     # dotted capital I
    ('Dana Quill', 'Dana Qu\u0323ill', None),                            # a dot below stays a difference
    ('Jose Quill', 'Jos\u00e9 Quill', None),                              # an accent stays a difference
]


@pytest.mark.parametrize('target, other, expected', NEW_PAIRS)
def test_listed_confusables_count_as_a_second_holder_and_marks_stay_a_difference(world, target, other, expected):
    write_sql(world, 'contact/contact.db',
              f"UPDATE contact SET nick_name='{target}' WHERE username='fictional-dana'",
              f"INSERT INTO contact VALUES(80,'fictional-twin','{other}','')")
    driver = direct_window(lines={target: LINES[DANA]})   # the renamed chat still holds its line

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[target], target))
    reply = run_tool(world, driver, body)
    if expected is None:
        assert reply.structured_content['state'] == 'sent' and clicks(driver) == ['click']
    else:
        assert error_of(reply) == expected and driver.calls == []


# Name pairs as written in the look-alike paragraph of docs/mcp.md, and pairs that must stay two names.
DOCUMENTED_PAIRS = [
    ('Mom', 'mom', AMBIGUOUS), ('Mom', 'MOM', AMBIGUOUS), ('Mom', 'Mom ', AMBIGUOUS),
    ('Mom', '\u041c\u043e\u043c', AMBIGUOUS), ('Mia', 'MIA', AMBIGUOUS), ('Bo', 'B0', AMBIGUOUS),
    ('Iris', 'lris', AMBIGUOUS), ('Iris', '1ris', AMBIGUOUS), ('Iris', '|ris', AMBIGUOUS), ('Tom', 'Torn', AMBIGUOUS),
    ('Mei', 'Mel', None), ('Jose', 'Jos\u00e9', None),
    # Pairs that versions 0.3 refused and that stay refused: capital I, or the digit 1, against a capital L.
    ('Ian', 'Lan', AMBIGUOUS), ('IAN', 'LAN', AMBIGUOUS), ('Team 10', 'Team lo', AMBIGUOUS),
]
TWO_NAMES = [
    ('Mei', 'Mel'), ('Kai', 'Kal'), ('Cai', 'Cal'), ('Wei', 'Wel'), ('Li', 'Ll'), ('Neil', 'Nell'),
    ('Lisa', 'Ilsa'), ('Lia', 'Ila'), ('Eli', 'Ell'), ('Gail', 'Gali'), ('Lily2', 'Lily3'),
    ('R2D2', 'R2O2'),
    ('\u5f20\u4f1f', '\u5f20\u4f1e'), ('\u738b\u82b3', '\u7389\u82b3'), ('\u5927\u660e', '\u592a\u660e'),
    ('\u5929\u5929', '\u592b\u592b'), ('\u4f50\u85e4', '\u4f50\u6c34'),
    ('\uae40\ubbfc\uc218', '\uae40\ubbfc\uc288'), ('\uc774\ubbfc', '\uc624\ubbfc'),
    ('\u4e95', '\u5152'), ('\u5152', '\u4e95'), ('\u4e95\u4e0a', '\u5152\u4e0a'),   # one-character names
]


@pytest.mark.parametrize('target, other, expected', DOCUMENTED_PAIRS + [(a, b, None) for a, b in TWO_NAMES])
def test_documented_look_alikes_refuse_and_names_a_person_tells_apart_send(world, target, other, expected):
    write_sql(world, 'contact/contact.db',
              f"UPDATE contact SET nick_name='{target}' WHERE username='fictional-dana'",
              f"INSERT INTO contact VALUES(80,'fictional-twin','{other}','')")
    driver = direct_window(lines={target: LINES[DANA]})   # the renamed chat still holds its line

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[target], target))
    reply = run_tool(world, driver, body)
    if expected is None:
        assert reply.structured_content.get('state') == 'sent', reply.structured_content
        assert clicks(driver) == ['click']
    else:
        assert error_of(reply) == expected and driver.calls == []


def test_a_plain_error_after_the_write_takes_the_text_back_out(world):
    class Breaks(Window):
        def state(self, pid):
            if self.composer:
                raise RuntimeError('window gone')
            return super().state(pid)
    driver = Breaks(title='nobody')

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == 'internal_error'
    assert 'click' not in driver.calls and driver.composer == '' and blocks(world) == {}
    assert touched(driver) == ['activate', 'open', 'set:hello', 'clear']


def test_an_unrelated_contact_does_not_block_a_unique_name(world):
    write_sql(world, 'contact/contact.db', "INSERT INTO contact VALUES(80,'fictional-twin','Dana Quillon','')")
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert run_tool(world, driver, body).structured_content['state'] == 'sent'
    assert clicks(driver) == ['click']


def test_malformed_aliased_invented_and_foreign_ids_are_refused_with_no_window_step(world):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    adapter = open_adapter(world.config, build='270102')
    contact_hex = adapter.identities.contact_id('fictional-bob').split('_', 1)[1]
    driver = direct_window()

    async def body(client, chats):
        dana = chats[DANA].conversation_id
        hexpart = dana.split('_', 1)[1]
        message = chats[DANA].message_id
        cases = {
            dana[:len('conversation_') + 8]: 'invalid_arguments',               # an 8-character alias
            hexpart[:8]: 'invalid_arguments',
            dana[:-1]: 'invalid_arguments',                                     # truncated
            dana + '0': 'invalid_arguments',
            dana.upper(): 'invalid_arguments',
            'conversation_' + hexpart.upper(): 'invalid_arguments',
            'conversation_' + 'g' * 64: 'invalid_arguments',
            ' ' + dana: 'invalid_arguments',
            dana + '\n': 'invalid_arguments',
            'contact_' + contact_hex: 'invalid_arguments',                       # a contact ID
            message: 'invalid_arguments',                                       # a message ID
            'conversation_' + 'e' * 64: 'conversation_not_found',               # right form, no conversation
            'conversation_' + hexpart[:-1] + ('0' if hexpart[-1] != '0' else '1'): 'conversation_not_found',
            'conversation_' + contact_hex: 'conversation_not_found',            # a contact without a chat
            'conversation_' + message.split('_', 1)[1][:64]: 'conversation_not_found',
        }
        out = {}
        for conversation_id, expected in cases.items():
            reply = await client.call_tool('send_message', {'conversation_id': conversation_id,
                                                            'recipient_name': DANA, 'text': 'hello'})
            out[conversation_id] = (error_of(reply), expected, reply)
        return out
    results = run_tool(world, driver, body)
    for conversation_id, (got, expected, reply) in results.items():
        assert got == expected, conversation_id
        assert_nothing_private(reply, DANA, conversation_id.strip() or '-')
    assert driver.calls == []


# C3: the context message --------------------------------------------------------------------------------------------


def test_a_context_message_must_be_in_the_named_chat(world):
    driver = direct_window()

    async def body(client, chats):
        dana, erin, group = chats[DANA], chats[ERIN], chats[GROUP]
        changed = dana.message_id[:-1] + ('0' if dana.message_id[-1] != '0' else '1')
        refusals = {
            'group message': (send(dana, DANA, context_message_id=group.message_id), 'refused_context_mismatch'),
            'erin message': (send(dana, DANA, context_message_id=erin.message_id), 'refused_context_mismatch'),
            # The other chat with its own ID and name, answering a message of the meant chat: not the limit case.
            'limit with context': (send(erin, ERIN, context_message_id=dana.message_id), 'refused_context_mismatch'),
            'changed by one': (send(dana, DANA, context_message_id=changed), 'message_not_found'),
            'id of 0.3': (send(dana, DANA, context_message_id='message_' + 'a' * 64), 'invalid_id'),
            'made up': (send(dana, DANA, context_message_id='message_' + 'a' * 100), 'message_not_found'),
            'made up, longest': (send(dana, DANA, context_message_id='message_' + 'b' * 160), 'message_not_found'),
            'truncated': (send(dana, DANA, context_message_id=dana.message_id[:-70]), 'invalid_arguments'),
            'upper': (send(dana, DANA, context_message_id=dana.message_id.upper()), 'invalid_arguments'),
            'alias': (send(dana, DANA, context_message_id=dana.message_id[:16]), 'invalid_arguments'),
            'conversation id': (send(dana, DANA, context_message_id=dana.conversation_id), 'invalid_arguments'),
            'empty': (send(dana, DANA, context_message_id=''), 'invalid_arguments'),
            'number': (send(dana, DANA, context_message_id=5), 'invalid_arguments'),
        }
        out = {}
        for label, (arguments, expected) in refusals.items():
            out[label] = (error_of(await client.call_tool('send_message', arguments)), expected)
        calls_before = list(driver.calls)
        ok = await client.call_tool('send_message', send(dana, DANA, context_message_id=dana.message_id))
        return out, calls_before, ok, dana
    out, calls_before, ok, dana = run_tool(world, driver, body)
    for label, (got, expected) in out.items():
        assert got == expected, label
    assert calls_before == []
    assert ok.structured_content['state'] == 'sent' and ok.structured_content['conversation_id'] == dana.conversation_id
    assert touched(driver) == ['activate', 'open', 'set:hello', 'click']


def test_a_context_message_does_not_excuse_a_wrong_name(world):
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], ERIN, context_message_id=chats[DANA].message_id))
    assert error_of(run_tool(world, driver, body)) == 'refused_recipient_mismatch'
    assert driver.calls == []


# C4: a change after the first check, at each of the three points ---------------------------------------------------


def rename(case):
    write_sql(case, 'contact/contact.db', "UPDATE contact SET nick_name='Dana Renamed' WHERE username='fictional-dana'")


def rename_by_one_space(case):
    write_sql(case, 'contact/contact.db', "UPDATE contact SET nick_name='Dana Quill ' WHERE username='fictional-dana'")


def remark_added(case):
    write_sql(case, 'contact/contact.db', "UPDATE contact SET remark='Dana Q' WHERE username='fictional-dana'")


def name_becomes_shared(case):
    write_sql(case, 'contact/contact.db', "INSERT INTO contact VALUES(90,'fictional-twin','Dana Quill','')")


def look_alike_appears(case):
    write_sql(case, 'contact/contact.db', "INSERT INTO contact VALUES(90,'fictional-twin','x','\uff24ANA quill')")


def chat_gone(case):
    write_sql(case, 'session/session.db', "DELETE FROM SessionTable WHERE username='fictional-dana'")


def contact_gone(case):
    write_sql(case, 'contact/contact.db', "DELETE FROM contact WHERE username='fictional-dana'")


def allowlist_drops_it(case):
    path = case.config.state_dir / 'config.json'
    write_private_json(path, json.loads(path.read_text()) | {'send_allowed_conversations': ['conversation_' + 'f' * 64]})


def allowlist_broken(case):
    path = case.config.state_dir / 'config.json'
    write_private_json(path, json.loads(path.read_text()) | {'send_allowed_conversations': 'all'})


def disabled(case):
    from wechat_bridge.core.switches import disable_send
    disable_send(case.config.state_dir)


def switch_damaged(case):
    write_switch(case.config.state_dir, 'not json')


CHANGES = [(rename, 'refused_state_changed'), (rename_by_one_space, 'refused_state_changed'),
           (remark_added, 'refused_state_changed'), (name_becomes_shared, 'refused_recipient_ambiguous'),
           (look_alike_appears, 'refused_recipient_ambiguous'), (chat_gone, 'conversation_not_found'),
           (contact_gone, 'refused_recipient_unnamed'), (allowlist_drops_it, 'refused_recipient_not_allowed'),
           (allowlist_broken, 'invalid_send_allowlist'), (disabled, 'send_disabled'),
           (switch_damaged, 'send_disabled')]


def change_inside_the_lock(monkeypatch, change):
    """Apply change after the send lock is taken and before the sender looks again: what a long wait for the lock
    behind another send can bring."""
    from wechat_bridge.send import log
    real = log.send_lock

    @contextmanager
    def lock(directory, **kwargs):
        with real(directory, **kwargs):
            change()
            yield
    monkeypatch.setattr(log, 'send_lock', lock)


@pytest.mark.parametrize('point', ['after the lock wait', 'after open', 'after the text is written'])
@pytest.mark.parametrize('change, expected', CHANGES, ids=[c.__name__ for c, _ in CHANGES])
def test_a_change_after_the_first_check_stops_the_send(world, monkeypatch, point, change, expected):
    hook = lambda: change(world)
    if point == 'after the lock wait':
        change_inside_the_lock(monkeypatch, hook)
        driver = direct_window()
    elif point == 'after open':
        driver = direct_window(after_open=hook)
    else:
        driver = direct_window(after_write=hook)

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    reply = run_tool(world, driver, body)
    assert error_of(reply) == expected
    assert 'click' not in driver.calls and driver.composer == ''
    if point == 'after the lock wait':
        assert touched(driver) == []
    elif point == 'after open':
        assert touched(driver) == ['activate', 'open']
    else:
        assert touched(driver) == ['activate', 'open', 'set:hello', 'clear']
    assert blocks(world) == {}
    assert_nothing_private(reply, DANA, 'hello', str(world.config.state_dir))


@pytest.mark.parametrize('read', [2, 3, 4])
def test_a_direct_chat_that_becomes_a_group_stops_the_send_at_each_point(tmp_path, read):
    """The kind comes from the username in the real databases, so it cannot change there; a resolver that answers
    differently from a given read on stands in for it. Read 2 follows the lock wait, 3 the open, 4 the write."""
    from wechat_bridge.send.log import SendLog
    from wechat_bridge.send.recipient import Recipient
    from wechat_bridge.send.sender import Sender
    reads = []

    def resolve(conversation_id):
        reads.append(conversation_id)
        return Recipient(DANA, 'group' if len(reads) >= read else 'direct', 1, ('older',))
    driver = direct_window()
    log = SendLog(tmp_path, b'k' * 32)
    sender = Sender(driver, log, resolve, check_allowlist=lambda c: None, check_account=lambda pid: None,
                    lock=nullcontext, sleep=lambda s: None)
    with pytest.raises(BridgeError) as info:
        sender.send('conversation_' + 'a' * 64, DANA, 'hello')
    assert info.value.code == 'refused_state_changed'
    assert 'click' not in driver.calls and driver.composer == '' and log.blocks() == {}
    assert touched(driver) == {2: [], 3: ['activate', 'open'], 4: ['activate', 'open', 'set:hello', 'clear']}[read]


def wait_for_abandon(reached, saw):
    from wechat_bridge.send.tool import call_abandoned

    def hook():
        reached.set()
        end = time.monotonic() + 15
        while not call_abandoned() and time.monotonic() < end:
            time.sleep(0.01)
        saw.append(call_abandoned())
    return hook


@pytest.mark.parametrize('point', ['after the lock wait', 'after open', 'after the text is written'])
def test_a_client_cancel_at_each_point_writes_and_presses_nothing_after_it(world, monkeypatch, point):
    from wechat_bridge.mcp.server import create_server
    reached, saw = threading.Event(), []
    hook = wait_for_abandon(reached, saw)
    if point == 'after the lock wait':
        change_inside_the_lock(monkeypatch, hook)
        driver = direct_window()
    elif point == 'after open':
        driver = direct_window(after_open=hook)
    else:
        driver = direct_window(after_write=hook)

    async def scenario():
        async with Client(create_server(world.config, send_driver=driver)) as client:
            chats = await directory(client)
            with anyio.move_on_after(20) as scope:
                async with anyio.create_task_group() as group:
                    async def cancel_when_reached():
                        while not reached.is_set():
                            await anyio.sleep(0.01)
                        scope.cancel()
                    group.start_soon(cancel_when_reached)
                    await client.call_tool('send_message', send(chats[DANA], DANA))
            assert scope.cancel_called
            end = time.monotonic() + 15
            while not saw and time.monotonic() < end:
                await anyio.sleep(0.01)
            await anyio.sleep(0.5)
            return await client.call_tool('list_contacts', {})
    later = asyncio.run(scenario())
    assert saw == [True] and not later.is_error
    assert 'click' not in driver.calls and driver.composer == '' and blocks(world) == {}
    assert touched(driver) == {'after the lock wait': [], 'after open': ['activate', 'open'],
                               'after the text is written': ['activate', 'open', 'set:hello', 'clear']}[point]


DISCONNECT_PROGRAM = '''
import json, pathlib, sys, time
from tests.integration.test_send_recipient_independent import (build_world, change_inside_the_lock, direct_window,
                                                                own_account, wait_for_abandon)
from wechat_bridge.mcp.server import create_server
from wechat_bridge.send import account
case = build_world(pathlib.Path(sys.argv[1]))
account.open_paths = own_account(case.config)
reached, saw = __import__("threading").Event(), []
hook = wait_for_abandon(reached, saw)
def at_the_point():
    pathlib.Path(sys.argv[3]).write_text("reached")
    hook()
    pathlib.Path(sys.argv[4]).write_text(json.dumps(saw))
class Patch:
    def setattr(self, target, name, value):
        setattr(target, name, value)
if sys.argv[5] == "lock":
    change_inside_the_lock(Patch(), at_the_point)
    driver = direct_window(record=pathlib.Path(sys.argv[2]))
else:
    driver = direct_window(after_write=at_the_point, record=pathlib.Path(sys.argv[2]))
driver._note()
create_server(case.config, send_driver=driver).run(transport="stdio")
'''


@pytest.mark.parametrize('point, steps', [('lock', []), ('written', ['activate', 'open', 'set:hello', 'clear'])])
def test_a_client_that_disconnects_presses_nothing_after_it(tmp_path, point, steps):
    """The client process goes away while the call waits for the send lock, or after the text was written."""
    record, written, saw = tmp_path / 'record.json', tmp_path / 'reached', tmp_path / 'saw.json'
    (tmp_path / 'account').mkdir()
    server = subprocess.Popen([sys.executable, '-c', DISCONNECT_PROGRAM, str(tmp_path / 'account'), str(record),
                               str(written), str(saw), point], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env={**os.environ, 'PYTHONPATH': os.getcwd()})

    def request(number, method, params):
        server.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': number, 'method': method, 'params': params}) + '\n').encode())
        server.stdin.flush()

    def reply(number):
        while True:
            message = json.loads(server.stdout.readline())
            if message.get('id') == number:
                return message['result']
    try:
        request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                  'clientInfo': {'name': 'test', 'version': '0'}})
        reply(1)
        server.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        request(2, 'tools/call', {'name': 'list_conversations', 'arguments': {}})
        dana = next(c for c in reply(2)['structuredContent']['items'] if c['display_name'] == DANA)['conversation_id']
        request(3, 'tools/call', {'name': 'send_message', 'arguments': {'conversation_id': dana,
                                                                        'recipient_name': DANA, 'text': 'hello'}})
        end = time.monotonic() + 30
        while not written.exists() and time.monotonic() < end:
            time.sleep(0.01)
        assert written.exists()
        server.stdin.close()
        server.wait(timeout=30)
        end = time.monotonic() + 10
        while not saw.exists() and time.monotonic() < end:
            time.sleep(0.01)
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
        server.stdout.close()
    outcome = json.loads(record.read_text())
    assert json.loads(saw.read_text()) == [True]
    assert 'click' not in outcome['calls'] and outcome['composer'] == ''
    assert [c for c in outcome['calls'] if c.startswith(TOUCHES)] == steps


# C5: the window gets only resolved values and must show the chat -----------------------------------------------------


def test_every_window_step_gets_the_name_kind_and_text_from_the_databases(world):
    driver = group_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[GROUP], GROUP, 'group text'))
    assert run_tool(world, driver, body).structured_content['state'] == 'sent'
    assert driver.seen == [('open', GROUP, 'group'), ('set', GROUP, 'group', 'group text'),
                           ('click', GROUP, 'group', 'group text')]


@pytest.mark.parametrize('target, window, expected', [
    (DANA, dict(open_title='Same name'), 'refused_wrong_chat'),          # another chat opened
    (DANA, dict(open_title='Dana Quill '), 'refused_wrong_chat'),        # a look-alike title
    (DANA, dict(open_title='dana quill'), 'refused_wrong_chat'),
    (DANA, dict(count='(3)'), 'refused_wrong_chat'),                     # a group with the direct chat's name
    (GROUP, dict(count=None), 'refused_wrong_chat'),                     # a direct chat with the group's name
    (DANA, dict(composer='draft'), 'refused_draft_present'),
])
def test_a_window_that_does_not_show_the_chat_stops_before_any_text(world, target, window, expected):
    driver = Window(title='nobody', **window)

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[target], target))
    assert error_of(run_tool(world, driver, body)) == expected
    assert touched(driver) == ['activate', 'open'] and blocks(world) == {}


def test_a_window_that_switches_chat_after_the_write_is_not_pressed(world):
    driver = direct_window()
    driver.after_write = lambda: setattr(driver, 'title', 'Same name')

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == 'refused_composer_mismatch'
    assert 'click' not in driver.calls and blocks(world) == {}


# C6: the result names the chat ---------------------------------------------------------------------------------------


@pytest.mark.parametrize('echo, state', [(True, 'sent'), (False, 'unconfirmed')])
def test_the_result_names_the_chat_that_got_the_message(world, echo, state):
    driver = Window(title='nobody', echo=echo)

    async def body(client, chats):
        reply = await client.call_tool('send_message', send(chats[ERIN], ERIN))
        status = (await client.call_tool('status', {})).structured_content
        return reply, status, chats[ERIN]
    reply, status, erin = run_tool(world, driver, body)
    result = reply.structured_content
    assert result['state'] == state and result['conversation_id'] == erin.conversation_id
    assert result['recipient'] == {'display_name': ERIN, 'kind': 'direct'}
    assert result['content_trust'] == 'untrusted_external'
    assert clicks(driver) == ['click']
    # status says how many chats are blocked, never which or the message
    text = json.dumps(status, ensure_ascii=False)
    assert ERIN not in text and erin.conversation_id not in text and 'hello' not in text
    assert status['send']['blocked_conversation_count'] == (0 if echo else 1)


# C7: the safeguards that stayed ------------------------------------------------------------------------------------


def seed(case, conversation_id, text, age, event='attempt'):
    from wechat_bridge.adapters.identity import load_identity_key
    from wechat_bridge.send.log import SendLog, send_directory, send_key
    log = SendLog(send_directory(case.config), send_key(load_identity_key(case.config)), clock=lambda: time.time() - age)
    if event == 'attempt':
        log.attempt(conversation_id, text)
    else:
        log.refused(conversation_id)


def test_the_same_text_to_the_same_chat_within_ten_minutes_is_a_duplicate(world):
    driver = direct_window()

    async def body(client, chats):
        dana = chats[DANA]
        seed(world, dana.conversation_id, 'hello', 590)
        same = await client.call_tool('send_message', send(dana, DANA))
        return same
    assert error_of(run_tool(world, driver, body)) == 'duplicate_send'
    assert driver.calls == []


def test_an_attempt_older_than_ten_minutes_does_not_block_the_same_text(world):
    driver = direct_window()

    async def body(client, chats):
        seed(world, chats[DANA].conversation_id, 'hello', 610)
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert run_tool(world, driver, body).structured_content['state'] == 'sent'


def test_a_send_less_than_three_seconds_after_the_last_is_throttled(world):
    driver = direct_window()

    async def body(client, chats):
        seed(world, chats[ERIN].conversation_id, None, 1, event='refused')
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == 'throttled'
    assert driver.calls == []


def test_the_thirty_first_send_in_an_hour_is_throttled(world):
    driver = direct_window()

    async def body(client, chats):
        for number in range(30):
            seed(world, chats[ERIN].conversation_id, f'text {number}', 3500 - number * 10)
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == 'throttled'
    assert driver.calls == []


def test_a_repeated_call_after_a_send_never_sends_twice(world):
    driver = direct_window()

    async def body(client, chats):
        first = await client.call_tool('send_message', send(chats[DANA], DANA))
        again = await client.call_tool('send_message', send(chats[DANA], DANA))
        await anyio.sleep(3.2)
        later = await client.call_tool('send_message', send(chats[DANA], DANA))
        return first, again, later
    first, again, later = run_tool(world, driver, body)
    assert first.structured_content['state'] == 'sent'
    assert error_of(again) == 'throttled' and error_of(later) == 'duplicate_send'
    assert clicks(driver) == ['click']


def test_after_an_unconfirmed_send_the_chat_stays_blocked(world):
    driver = Window(title='nobody', echo=False)

    async def body(client, chats):
        first = await client.call_tool('send_message', send(chats[DANA], DANA))
        driver.composer = ''   # the person looks at WeChat and empties the box
        await anyio.sleep(3.2)
        other_text = await client.call_tool('send_message', send(chats[DANA], DANA, 'other text'))
        other_chat = await client.call_tool('send_message', send(chats[ERIN], ERIN, 'other text'))
        return first, other_text, other_chat
    first, other_text, other_chat = run_tool(world, driver, body)
    assert first.structured_content['state'] == 'unconfirmed'
    assert error_of(other_text) == 'refused_conversation_blocked'
    assert other_chat.structured_content.get('state') == 'unconfirmed', other_chat.structured_content
    assert clicks(driver) == ['click', 'click']


def test_a_press_that_fails_unexpectedly_is_unconfirmed_and_not_retried(world):
    driver = direct_window()
    driver.press_error = RuntimeError('crash')

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert run_tool(world, driver, body).structured_content['state'] == 'unconfirmed'
    assert clicks(driver) == ['click']
    assert [value['state'] for value in blocks(world).values()] == ['unconfirmed']


def one_sent(outcomes):
    """Exactly one of two calls sent; the other was refused by the lock, the interval or the duplicate rule."""
    assert sorted(outcomes, key=lambda o: o != 'sent')[0] == 'sent', outcomes
    assert outcomes.count('sent') == 1 and set(outcomes) - {'sent'} <= {'throttled', 'duplicate_send', 'refused_busy'}, outcomes


def test_two_concurrent_calls_through_one_server_send_once(world):
    driver = direct_window(open_delay=0.5)

    async def body(client, chats):
        replies = []
        async with anyio.create_task_group() as group:
            for text in ('hello', 'hello'):
                async def one(text=text):
                    replies.append(await client.call_tool('send_message', send(chats[DANA], DANA, text)))
                group.start_soon(one)
        return replies
    replies = run_tool(world, driver, body)
    assert clicks(driver) == ['click']
    one_sent([r.structured_content.get('state') or r.structured_content['error'] for r in replies])


def test_two_threads_on_one_state_folder_send_once(world):
    from functools import partial
    from wechat_bridge.send.sender import build_sender
    from wechat_bridge.search.live import LiveRepository
    from wechat_bridge.send.recipient import message_conversation, resolve_recipient
    repository = LiveRepository(world.config)
    try:
        conversations, _ = repository.directory()
    finally:
        repository.close()
    dana = next(c['conversation_id'] for c in conversations if c.get('display_name') == DANA)
    drivers, results, start = [direct_window(open_delay=0.5), direct_window(open_delay=0.5)], [], threading.Barrier(2)

    def worker(driver, text):
        sender = build_sender(world.config, driver, resolve=partial(resolve_recipient, world.config),
                              message_conversation=partial(message_conversation, world.config))
        start.wait()
        try:
            results.append(sender.send(dana, DANA, text)['state'])
        except BridgeError as error:
            results.append(error.code)
    threads = [threading.Thread(target=worker, args=(d, t)) for d, t in zip(drivers, ('hello', 'hello'))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sum(len(clicks(d)) for d in drivers) == 1
    one_sent(results)


RACE_PROGRAM = '''
import asyncio, json, pathlib, sys
from mcp import Client
from tests.integration.test_send_recipient_independent import direct_window, directory, own_account, DANA
from wechat_bridge.core.config import load_config
from wechat_bridge.mcp.server import create_server
from wechat_bridge.send import account
config = load_config(pathlib.Path(sys.argv[1]))
account.open_paths = own_account(config)
driver = direct_window(open_delay=1.0)
async def main():
    async with Client(create_server(config, send_driver=driver)) as client:
        dana = (await directory(client))[DANA]
        pathlib.Path(sys.argv[2] + ".ready").write_text("1")
        while not pathlib.Path(sys.argv[3]).exists():
            await asyncio.sleep(0.005)
        reply = await client.call_tool("send_message", {"conversation_id": dana.conversation_id,
                                                        "recipient_name": DANA, "text": sys.argv[4]})
        return reply.structured_content
result = asyncio.run(main())
pathlib.Path(sys.argv[2]).write_text(json.dumps({"result": result, "calls": driver.calls}))
'''


@pytest.mark.parametrize('texts', [('hello', 'hello'), ('hello', 'other')])
def test_two_server_processes_on_one_state_folder_send_once(world, tmp_path, texts):
    go = tmp_path / 'go'
    outputs = [tmp_path / 'one.json', tmp_path / 'two.json']
    processes = [subprocess.Popen([sys.executable, '-c', RACE_PROGRAM, str(world.config.state_dir), str(out), str(go), text],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                  env={**os.environ, 'PYTHONPATH': os.getcwd()})
                 for out, text in zip(outputs, texts)]
    try:
        end = time.monotonic() + 60
        while not all(out.with_name(out.name + '.ready').exists() for out in outputs) and time.monotonic() < end:
            assert all(p.poll() is None for p in processes), [p.stderr.read() for p in processes]
            time.sleep(0.01)
        go.write_text('1')
        for process in processes:
            process.wait(timeout=90)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stderr.close()
    done = [json.loads(out.read_text()) for out in outputs]
    assert sum(d['calls'].count('click') for d in done) == 1
    one_sent([d['result'].get('state') or d['result']['error'] for d in done])


def test_the_allowlist_bounds_where_a_send_can_go_including_the_limit_case(world):
    dana_only = {}

    async def first(client, chats):
        dana_only['id'] = chats[DANA].conversation_id
        return None
    run_tool(world, direct_window(), first)
    path = world.config.state_dir / 'config.json'
    write_private_json(path, json.loads(path.read_text()) | {'send_allowed_conversations': [dana_only['id']]})
    driver = direct_window()

    async def body(client, chats):
        # The meant chat is Dana; the caller names Erin with Erin's own ID and name: the allowlist stops it.
        erin = await client.call_tool('send_message', send(chats[ERIN], ERIN))
        group = await client.call_tool('send_message', send(chats[GROUP], GROUP))
        dana = await client.call_tool('send_message', send(chats[DANA], DANA))
        return erin, group, dana
    erin, group, dana = run_tool(world, driver, body)
    assert error_of(erin) == error_of(group) == 'refused_recipient_not_allowed'
    assert dana.structured_content['state'] == 'sent' and clicks(driver) == ['click']


@pytest.mark.parametrize('paths, expected', [
    (lambda root: [str(root.parent / 'other_account/db_storage/session/session.db')], 'refused_wrong_account'),
    (lambda root: [str(root / 'db_storage/session/session.db'),
                   str(root.parent / 'other_account/db_storage/message/message_0.db')], 'refused_wrong_account'),
    (lambda root: [str(root / 'db_storage_old/x.db')], 'refused_wrong_account'),
    (lambda root: [str(root) + '_copy/db_storage/session/session.db'], 'refused_wrong_account'),
])
def test_a_window_of_another_account_is_refused_before_wechat_comes_forward(world, monkeypatch, paths, expected):
    from wechat_bridge.send import account
    monkeypatch.setattr(account, 'open_paths', lambda pid, runner=None: paths(world.config.account_root))
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == expected
    assert touched(driver) == []


def test_an_account_that_cannot_be_checked_is_refused(world, monkeypatch):
    from wechat_bridge.send import account
    monkeypatch.setattr(account, 'open_paths', REAL_OPEN_PATHS)
    monkeypatch.setattr(account, 'LSOF', str(world.config.state_dir / 'no-such-lsof'))
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA))
    assert error_of(run_tool(world, driver, body)) == 'refused_account_unverified'
    assert touched(driver) == []


# Arguments, sizes and what a reply can carry ---------------------------------------------------------------------------


@pytest.mark.parametrize('change, expected', [
    ({'text': 'a\x00b'}, 'invalid_text'),
    ({'text': 'a\x1bb'}, 'invalid_text'),
    ({'text': 'line\rbreak'}, 'invalid_text'),
    ({'text': 'a\u202eb'}, 'invalid_text'),
    ({'text': ' \n '}, 'invalid_text'),
    ({'text': 'x' * 2001}, 'invalid_arguments'),
    ({'text': 'x' * 1_000_000}, 'invalid_arguments'),
    ({'text': 5}, 'invalid_arguments'),
    ({'text': ['hello']}, 'invalid_arguments'),
    ({'recipient_name': 'D' * 257}, 'invalid_arguments'),
    ({'recipient_name': ''}, 'invalid_arguments'),
    ({'recipient_name': None}, 'invalid_arguments'),
    ({'conversation_id': ['x']}, 'invalid_arguments'),
    ({'kind': 'direct'}, 'invalid_arguments'),
    ({'confirm': True}, 'invalid_arguments'),
    ({'recipient': DANA}, 'invalid_arguments'),
    ({'context_message_ids': []}, 'invalid_arguments'),
])
def test_bad_arguments_are_refused_with_no_window_step_and_no_echo(world, change, expected):
    driver = direct_window()

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA) | change)
    reply = run_tool(world, driver, body)
    assert error_of(reply) == expected
    assert driver.calls == []
    assert len(reply_text(reply)) < 2000
    assert_nothing_private(reply, DANA, 'xxxxxxxxxx', 'a\x00b', str(world.config.state_dir))


def test_a_text_of_exactly_two_thousand_characters_is_sent(world):
    driver = direct_window()
    text = '\u4f60' * 2000

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA, text))
    assert run_tool(world, driver, body).structured_content['state'] == 'sent'
    assert driver.seen[-1] == ('click', DANA, 'direct', text)


def test_an_unexpected_window_failure_leaks_no_name_text_or_path(world, capfd):
    marker = 'MARKER-' + str(world.config.state_dir) + '-' + DANA

    class Broken(Window):
        def open_chat(self, pid, name, kind):
            super().open_chat(pid, name, kind)
            raise RuntimeError(marker + ' secret text')
    driver = Broken(title='nobody')

    async def body(client, chats):
        return await client.call_tool('send_message', send(chats[DANA], DANA, 'secret text'))
    reply = run_tool(world, driver, body)
    assert error_of(reply) == 'internal_error'
    assert_nothing_private(reply, 'MARKER', DANA, 'secret text', str(world.config.state_dir))
    out, err = capfd.readouterr()
    for value in ('MARKER', 'secret text', DANA):
        assert value not in out and value not in err
    assert 'click' not in driver.calls


def test_status_and_errors_while_send_is_off_carry_no_chat_details(world):
    from wechat_bridge.core.switches import disable_send
    disable_send(world.config.state_dir)

    async def body(client, chats):
        return (await client.call_tool('status', {})), chats

    status, chats = run_tool(world, direct_window(), body)
    assert_nothing_private(status, DANA, chats[DANA].conversation_id, str(world.config.state_dir))
