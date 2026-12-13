"""Send checks: the user-edited allowlist, the live recipient lookup and the account check."""
import json
import os
from types import SimpleNamespace
import subprocess

import pytest

from wechat_bridge.core.config import write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send import account, allowlist
from wechat_bridge.send.recipient import resolve_recipient

CONV = 'conversation_' + 'a' * 64
OTHER = 'conversation_' + 'b' * 64


def code(callable_):
    with pytest.raises(BridgeError) as info:
        callable_()
    return info.value.code


def state(tmp_path, **extra):
    directory = tmp_path / 'state'
    write_private_json(directory / 'config.json', {'version': 1, 'account_root': '/x', 'sqlcipher_library': '/y'} | extra)
    return SimpleNamespace(state_dir=directory, account_root=tmp_path / 'xwechat_files' / 'acct-a')


# Allowlist ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('extra', [{}, {'send_allowed_conversations': []}])
def test_no_list_or_an_empty_list_allows_every_conversation(tmp_path, extra):
    config = state(tmp_path, **extra)
    allowlist.check_allowed(config, CONV)
    assert allowlist.allowlist_status(config) == {'allowlist': 'none', 'allowed_conversation_count': None}


def test_a_set_list_refuses_other_conversations(tmp_path):
    config = state(tmp_path, send_allowed_conversations=[CONV])
    allowlist.check_allowed(config, CONV)
    assert code(lambda: allowlist.check_allowed(config, OTHER)) == 'refused_recipient_not_allowed'
    assert allowlist.allowlist_status(config) == {'allowlist': 'set', 'allowed_conversation_count': 1}


@pytest.mark.parametrize('value', [None, True, 0, '', 'conversation_' + 'a' * 64, [CONV, 5], [CONV, None], [''],
                                   ['contact_' + 'a' * 64], {'a': 1}, [CONV.upper()], [CONV + ' '], [[CONV]],
                                   [CONV] * 1001])
def test_a_malformed_list_refuses_every_send(tmp_path, value):
    config = state(tmp_path, send_allowed_conversations=value)
    assert code(lambda: allowlist.check_allowed(config, CONV)) == 'invalid_send_allowlist'
    assert allowlist.allowlist_status(config)['allowlist'] == 'invalid'
    # Fail closed: no conversation passes, not even one that appears in the malformed value.
    assert code(lambda: allowlist.check_allowed(config, OTHER)) == 'invalid_send_allowlist'


def test_a_malformed_list_leaves_load_config_working(tmp_path, source_root):
    from wechat_bridge.core.config import create_config, load_config
    config = create_config(tmp_path / 'state', source_root, repo_root=tmp_path / 'repo')
    path = config.state_dir / 'config.json'
    data = json.loads(path.read_text()) | {'send_allowed_conversations': 'nonsense'}
    write_private_json(path, data)
    assert load_config(config.state_dir).account_root == config.account_root


def test_create_config_never_rewrites_an_existing_config_with_a_list(tmp_path, source_root):
    from wechat_bridge.core.config import create_config
    config = create_config(tmp_path / 'state', source_root, repo_root=tmp_path / 'repo')
    path = config.state_dir / 'config.json'
    write_private_json(path, json.loads(path.read_text()) | {'send_allowed_conversations': [CONV]})
    before = path.read_bytes()
    create_config(tmp_path / 'state', source_root, repo_root=tmp_path / 'repo')
    create_config(tmp_path / 'state', repo_root=tmp_path / 'repo')
    assert path.read_bytes() == before


def test_discover_never_rewrites_an_existing_config_with_a_list(tmp_path, source_root, capsys):
    from wechat_bridge.cli import main
    from wechat_bridge.core.config import create_config
    config = create_config(tmp_path / 'state', source_root, repo_root=tmp_path / 'repo')
    path = config.state_dir / 'config.json'
    write_private_json(path, json.loads(path.read_text()) | {'send_allowed_conversations': [CONV]})
    before = path.read_bytes()
    assert main(['--state-dir', str(config.state_dir), 'discover']) == 0
    capsys.readouterr()
    assert path.read_bytes() == before
    allowlist.check_allowed(config, CONV)
    assert code(lambda: allowlist.check_allowed(config, OTHER)) == 'refused_recipient_not_allowed'


def test_no_code_path_writes_the_allowlist():
    """Only send/allowlist.py names the key, and it never writes; no CLI command or tool touches it."""
    import ast
    from pathlib import Path
    import wechat_bridge
    package = Path(wechat_bridge.__file__).parent
    naming = sorted(p.relative_to(package).as_posix() for p in package.rglob('*.py')
                    if allowlist.KEY in p.read_text(encoding='utf-8'))
    assert naming == ['send/allowlist.py']
    tree = ast.parse((package / 'send/allowlist.py').read_text(encoding='utf-8'))
    called = {getattr(n.func, 'id', None) or getattr(n.func, 'attr', None) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not called & {'write_private_json', 'write', 'write_text', 'write_bytes', 'open', 'replace', 'dump'}


def test_cli_and_tools_have_no_allowlist_argument():
    from wechat_bridge.cli import build_parser
    parser = build_parser()
    commands = parser._subparsers._group_actions[0].choices
    options = {o for p in commands.values() for a in p._actions for o in a.option_strings}
    assert not {o for o in options if 'allow' in o}


# Recipient lookup --------------------------------------------------------------------------------------------------

def test_live_lookup_counts_entities_and_reads_the_databases_each_call(tmp_path):
    from tests.support.schemas import account_case, CHAT
    from tests.support.encrypted import Engine
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    conversations = {c.source_username: c for c in open_adapter(cfg).conversations()}
    group = resolve_recipient(cfg, conversations[CHAT].conversation_id)
    assert (group.display_name, group.kind, group.name_count) == ('Fictional group', 'group', 1)
    alice = resolve_recipient(cfg, conversations['fictional-alice'].conversation_id)
    # A second contact with the same name and no conversation still counts.
    assert (alice.display_name, alice.kind, alice.name_count) == ('Same name', 'direct', 2)
    with Engine(cfg.account_root / 'db_storage/contact/contact.db') as w:
        w.run("INSERT INTO contact VALUES(4,'fictional-carol','Fictional group','')")
    assert resolve_recipient(cfg, conversations[CHAT].conversation_id).name_count == 2
    assert code(lambda: resolve_recipient(cfg, OTHER)) == 'conversation_not_found'


@pytest.mark.parametrize('row', [
    "(4,'fictional-carol','Fictional group','Carol')",   # nickname equals, remark differs: not in any chat list
    "(4,'fictional-carol','Carol','Fictional group')",   # remark equals
])
def test_lookup_counts_off_screen_contacts_by_nickname_and_remark(tmp_path, row):
    from tests.support.schemas import account_case, CHAT
    from tests.support.encrypted import Engine
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    group = next(c for c in open_adapter(cfg).conversations() if c.source_username == CHAT)
    with Engine(cfg.account_root / 'db_storage/contact/contact.db') as w:
        w.run('INSERT INTO contact VALUES' + row)
    assert resolve_recipient(cfg, group.conversation_id).name_count == 2


def test_an_off_screen_duplicate_refuses_before_any_ui_step(tmp_path):
    from contextlib import nullcontext
    from tests.support.schemas import account_case, CHAT
    from tests.support.encrypted import Engine
    from tests.unit.test_send import Fake
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.send.log import SendLog
    from wechat_bridge.send.sender import Sender
    cfg = account_case(tmp_path)
    group = next(c for c in open_adapter(cfg).conversations() if c.source_username == CHAT)
    with Engine(cfg.account_root / 'db_storage/contact/contact.db') as w:
        w.run("INSERT INTO contact VALUES(4,'fictional-carol','Fictional group','Carol')")
    driver = Fake(title='Fictional group', count='(3)')
    sender = Sender(driver, SendLog(tmp_path / 'send', b'k' * 32), lambda cid: resolve_recipient(cfg, cid),
                    check_allowlist=lambda cid: None, check_account=lambda pid: None, lock=nullcontext)
    assert code(lambda: sender.send(group.conversation_id, 'Fictional group', 'hi')) == 'refused_recipient_ambiguous'
    assert driver.calls == []


def test_lookup_closes_the_adapter_on_failure(tmp_path):
    from tests.support.schemas import account_case
    cfg = account_case(tmp_path)
    closed = []

    class Adapter:
        config, inventory = cfg, SimpleNamespace(databases=())
        def conversations(self): raise BridgeError('source_busy')
        def contacts(self): return iter(())
        def session_activity(self): return (), {}, ()
        def _rooms(self): return None
        def close(self): closed.append(True)
    assert code(lambda: resolve_recipient(cfg, CONV, adapter_factory=lambda c: Adapter())) == 'source_busy'
    assert closed == [True]


# Account check -----------------------------------------------------------------------------------------------------

def lsof(stdout: bytes, returncode=0, calls=None):
    def run(args, **kwargs):
        if calls is not None:
            calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, returncode, stdout, b'')
    return run


def test_account_check_passes_when_the_process_holds_the_configured_databases(tmp_path):
    config = state(tmp_path)
    ours = os.fsencode(config.account_root / 'db_storage/message/message_0.db')
    calls = []
    account.check_account(config, 77, runner=lsof(b'p77\nfcwd\nn/\nf12\nn' + ours + b'\n', calls=calls))
    args, kwargs = calls[0]
    assert args[0] == '/usr/sbin/lsof' and args[args.index('-p') + 1] == '77'
    assert str(config.account_root) not in ' '.join(args)   # only the pid goes on argv
    assert kwargs['env']['PATH'].startswith('/usr/bin')


@pytest.mark.parametrize('names', [
    [b'/usr/lib/libz.dylib'],                                           # no database of any account
    [b'{other}/db_storage/message/message_0.db'],                       # another account only
    [b'{ours}/db_storage/x.db', b'{other}/db_storage/message/message_0.db'],   # both: refuse
    [b'{ours}-suffix/db_storage/x.db'],                                 # a lookalike folder name
])
def test_account_check_refuses_the_wrong_account(tmp_path, names):
    config = state(tmp_path)
    ours = os.fsencode(config.account_root); other = os.fsencode(config.account_root.parent / 'acct-b')
    lines = b''.join(b'n' + n.replace(b'{ours}', ours).replace(b'{other}', other) + b'\n' for n in names)
    assert code(lambda: account.check_account(config, 77, runner=lsof(b'p77\n' + lines))) == 'refused_wrong_account'


@pytest.mark.parametrize('runner', [lsof(b'', 1), lsof(b'p77\n'), lsof(None)])
def test_account_check_fails_closed_on_an_unclear_answer(tmp_path, runner):
    assert code(lambda: account.check_account(state(tmp_path), 77, runner=runner)) == 'refused_account_unverified'


@pytest.mark.parametrize('pid', [0, -1, None, True, '77'])
def test_account_check_needs_a_real_pid(tmp_path, pid):
    assert code(lambda: account.check_account(state(tmp_path), pid, runner=lsof(b'n/x\n'))) == 'refused_account_unverified'


def test_account_check_timeout_is_unverified(tmp_path):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 10)
    assert code(lambda: account.check_account(state(tmp_path), 77, runner=run)) == 'refused_account_unverified'


# Look-alike names (synthetic) ---------------------------------------------------------------------------------------

class Directory:
    """A live layer stand-in: the target chat plus one contact whose name is a look-alike."""
    def __init__(self, target, other, column='display_name'):
        self.conversations = [{'conversation_id': CONV, 'source_username': 'fictional-a', 'display_name': target,
                               'kind': 'direct'}]
        self.contacts = [{'source_username': 'fictional-b', 'display_name': 'Unrelated', 'remark': '', 'nickname': '',
                          column: other}]
    def directory(self):
        return self.conversations, self.contacts
    def proof_texts(self, conversation_id):
        return ('a line of this chat',)


@pytest.mark.parametrize('target, other', [
    ('Mom', 'Mom\u200b'),                  # zero-width space
    ('Mom', 'Mom '),                       # trailing space
    ('Mom', 'mom'),                        # case
    ('Mom', 'M\u00a0om'),                  # no-break space inside
    ('Café', 'Cafe\u0301'),           # NFC and NFD
    ('Alice', 'Ａｌｉｃｅ'),   # full-width
    ('Mom', 'Mom\u202e'),                  # bidi override
    ('Mom', 'Mom\ufe0f'),                  # variation selector
])
@pytest.mark.parametrize('column', ['display_name', 'remark', 'nickname'])
def test_look_alike_names_count_as_separate_holders(target, other, column):
    recipient = resolve_recipient(None, CONV, repository=Directory(target, other, column))
    assert recipient.display_name == target and recipient.name_count == 2


def test_a_distinct_name_still_counts_once_and_an_invisible_name_counts_zero():
    assert resolve_recipient(None, CONV, repository=Directory('Mom', 'Dad')).name_count == 1
    assert resolve_recipient(None, CONV, repository=Directory('Mom', None)).name_count == 1
    assert resolve_recipient(None, CONV, repository=Directory('\u3164', 'Dad')).name_count == 0


@pytest.mark.parametrize('name', [None, '', 7])
def test_a_conversation_without_a_name_counts_zero(name):
    recipient = resolve_recipient(None, CONV, repository=Directory(name, 'Dad'))
    assert recipient.display_name is None and recipient.name_count == 0


@pytest.mark.parametrize('empty', [0, 1, 2])
def test_one_empty_key_of_the_three_counts_zero(monkeypatch, empty):
    """An empty key would equal the empty key of every invisible name, so a name with any empty key is refused."""
    from wechat_bridge.send import recipient
    real = recipient.name_keys
    monkeypatch.setattr(recipient, 'name_keys', lambda value: tuple('' if at == empty else key
                                                                   for at, key in enumerate(real(value))))
    assert resolve_recipient(None, CONV, repository=Directory('Mom', 'Dad')).name_count == 0


def test_name_key_and_unsafe_name():
    from wechat_bridge.send.names import name_key, unsafe_name
    assert {name_key(n) for n in ('Mom', 'mom', 'Mom ', 'M om', 'Mom\u200b', 'Ｍｏｍ')} == {'mom'}
    assert name_key('妈妈') == '妈妈'
    for safe in ('Alice', '妈妈', 'Team \U0001f600', '\U0001f468\u200d\U0001f469\u200d\U0001f467',
                 '\U0001f3f3\ufe0f\u200d\U0001f308', '\U0001f469\U0001f3fd\u200d\U0001f4bb', '❤\ufe0f',
                 'Cafe\u0301', '辻\U000e0100'):
        assert not unsafe_name(safe), ascii(safe)
    for unsafe in ('Mom\u200b', 'Mom\u202e', '\u2066Mom\u2069', 'Mom\u200e', 'Mom\u061c', 'A\u200dB', '\u200d\U0001f600',
                   'Mom\x1b', 'Mom\u2028', '\u3164', 'Mom\U000e0041', 'Mom\ufeff', 'Mom\u00ad', 'Mom\ud800'):
        assert unsafe_name(unsafe), ascii(unsafe)


def test_blank_private_use_and_unassigned_names_are_unsafe():
    from wechat_bridge.send.names import unsafe_name
    for c in ('\u2800', '\u3164', '\u115f', '\u1160', '\uffa0', '\ue000', '\U000f0000', '\u0378', '\U000e0080'):
        assert unsafe_name('Mom' + c) and unsafe_name(c + 'Mom'), ascii(c)


def test_look_alike_names_share_a_skeleton_and_cjk_names_stay_apart():
    from wechat_bridge.send.names import look_alike, name_key
    latin = name_key('Mom')
    for lookalike in ('\u041c\u043e\u043c', '\u039c\u03bfm', 'M\u043em', 'M0m', 'mOm', 'M\u2800om', 'Mom\ue000'):
        assert name_key(lookalike) == latin, ascii(lookalike)
    assert look_alike('Iris', 'lris') and look_alike('Iris', '1ris') and look_alike('lris', '1ris')
    assert name_key('Alice') != name_key('Alicia') and not look_alike('Alice', 'Alicia')
    assert name_key('\u674e\u660e') == '\u674e\u660e'
    assert name_key('\u674e\u660e') != name_key('\u674e\u7ea2') and name_key('\u7ea2') != name_key('\u7ec5')
    assert name_key('\u30de\u30de') == '\u30de\u30de' and name_key('\u30de\u30de') != name_key('\u30d1\u30d1')
    assert name_key('\uc5c4\ub9c8') == '\uc5c4\ub9c8'


CASE_NAMES = ('Mia', 'Quill', 'Dana Quill', 'Iris Lin', 'william', 'ILLINOIS', 'Zo\u00eb', '\u0130stanbul',
              '\u0391\u03bb\u03af\u03ba\u03b7', '\u0410\u043b\u0438\u0441\u0430', '\u0531\u056c\u056b\u057d', 'Stra\u00dfe')


@pytest.mark.parametrize('name', CASE_NAMES)
def test_names_that_differ_only_in_case_are_look_alikes(name):
    from wechat_bridge.send.names import look_alike, name_key
    forms = {name, name.upper(), name.lower(), name.swapcase(), name.title(), name.casefold()}
    assert len({name_key(form) for form in forms}) == 1
    assert all(look_alike(one, other) for one in forms for other in forms)


@pytest.mark.parametrize('name, other', [
    ('\u0130ris', 'iris'), ('\u0130stanbul', 'istanbul'), ('\u0130stanbul', 'Istanbul'),   # dotted capital I
    ('alice example', '\u13aalice Example'), ('BOB', 'b\u0585b'), ('scope', '\u0405\u0421\u041e\u0420\u0415'),  # a look-alike in the other case
])
def test_case_and_look_alike_letters_combine(name, other):
    """A name in one case against a look-alike in the other case: only the case-blind key can find it, and it
    must fold the case again after the map, because a prototype can be a capital."""
    from wechat_bridge.send.names import cased_key, look_alike, name_key
    assert cased_key(name) != cased_key(other) and name_key(name) == name_key(other) and look_alike(name, other)
    assert resolve_recipient(None, CONV, repository=Directory(name, other)).name_count == 2


def test_each_key_treats_compatibility_forms_as_one_and_is_in_composed_form():
    """Over every character: a compatibility form (full width, ligature, superscript) has the key of its NFKC
    form, a composed letter has the key of its parts, and the key itself is NFKC text, so two results that
    differ only in how a mark is stored compare equal."""
    import sys
    import unicodedata
    from wechat_bridge.send.names import cased_key, name_key
    for point in range(sys.maxunicode + 1):
        c = chr(point)
        if unicodedata.category(c) in ('Cs', 'Cn', 'Co'):
            continue
        for key in (name_key, cased_key):
            mine = key('x' + c)
            assert mine == key('x' + unicodedata.normalize('NFKC', c)), hex(point)
            assert mine == key('x' + unicodedata.normalize('NFD', c)) == key('x' + unicodedata.normalize('NFC', c)), hex(point)
            assert mine == unicodedata.normalize('NFKC', mine), hex(point)


def test_a_look_alike_of_an_ascii_letter_has_that_letters_case_blind_key():
    """Each pair of the data whose prototype is one ASCII letter, whatever the case of the prototype."""
    import unicodedata
    from wechat_bridge.send import names
    checked = 0
    for point, prototype in names._standard_confusables().items():
        source = chr(point)
        if (len(prototype) == 1 and prototype.isascii() and prototype.isalpha() and prototype not in 'Il'
                and unicodedata.category(source) != 'Cn' and unicodedata.normalize('NFKC', source) == source
                and source not in names._CONFUSABLES and source.casefold() == source):
            assert names.name_key('x' + source) == 'x' + prototype.lower(), hex(point)
            checked += 1
    assert checked > 300


def test_the_case_blind_key_is_the_same_for_each_case_form_of_every_character():
    """The case defect of the letter i came from a map that ran before case folding. No character may bring it back."""
    import sys
    import unicodedata
    from wechat_bridge.send.names import name_key
    for point in range(sys.maxunicode + 1):
        c = chr(point)
        if unicodedata.category(c) in ('Cs', 'Cn', 'Co'):
            continue
        for other in (c.casefold(), c.lower(), c.upper()):
            assert other == c or name_key('x' + c) == name_key('x' + other), hex(point)


LOOK_ALIKE_PAIRS = [
    ('Alice Example', '\u13aalice Example'),    # Cherokee letter go for A
    ('Bob', 'B\u0585b'),                         # Armenian oh for o
    ('Alice', '\ua4eelice'),                     # Lisu letter a for A
    ('Bill', 'Bi\u01c0l'),                       # dental click for l
    ('Ivan', 'I\u03bdan'),                       # Greek nu for v
    ('Scope', '\u0405\u0441\u043e\u0440\u0435'),     # Cyrillic letters only
    ('Hello', '\U0001d407\U0001d41e\U0001d425\U0001d425\U0001d428'),   # mathematical bold
    ('Mia', 'M\u0406A'),                         # Cyrillic capital I, and case
    ('Iris', 'lris'), ('Iris', '1ris'), ('Iris', '|ris'), ('Ian', 'lan'), ('AI', 'Al'), ('BILL', 'B1LL'),
    ('mom', 'rnom'), ('Pam', 'Parn'), ('Tom', 'Torn'), ('Otto', '0tt0'), ('OTTO', '0TT0'),
    # Pairs that only the key of versions 0.3 joins: capital I, the digit 1 and the bar against a capital L, and
    # names where one letter differs in case and another in shape.
    ('IAN', 'LAN'), ('Ian', 'Lan'), ('1ily', 'Lily'), ('AI', 'al'), ('Ia', 'lA'), ('Team 10', 'Team lo'),
    ('\u017f\u03a5', 'sY'), ('\u03bdick', 'nick'), ('\u03c5an', 'yan'),
]
# Pairs that a person can tell apart. The first row is pinyin and short names that differ in small i and small l.
DISTINCT_PAIRS = [
    ('Mei', 'Mel'), ('Kai', 'Kal'), ('Cai', 'Cal'), ('Hai', 'Hal'), ('Sai', 'Sal'), ('Wei', 'Wel'), ('Qi', 'Ql'),
    ('Neil', 'Nell'), ('Lisa', 'Ilsa'), ('Li', 'Ll'), ('Lin', 'Lln'), ('Tim', 'Tlm'), ('iris', 'lris'),
    ('Alice', 'Alicia'), ('Jose', 'Jos\u00e9'), ('Ana', 'Anna'), ('Mom', 'Mum'), ('Tim', 'Tom'), ('Ivan', 'Inan'),
    ('Eva', 'Ena'), ('Yun', 'Yyn'), ('ARNE', 'AME'), ('Mom', 'rnom'), ('Wang', 'Wong'), ('Bob 1', 'Bob 2'),
    ('\u674e\u660e', '\u674e\u7ea2'), ('\u5c0f\u660e', '\u5c0f\u7ea2'), ('\u5f20\u4f1f', '\u5f20\u5049'), ('\u30de\u30de', '\u30d1\u30d1'), ('\uc5c4\ub9c8', '\uc544\ube60'),
]


@pytest.mark.parametrize('name, other', LOOK_ALIKE_PAIRS)
def test_look_alikes_from_the_unicode_confusables_data_are_found(name, other):
    from wechat_bridge.send.names import look_alike
    assert name != other and look_alike(name, other) and look_alike(other, name)
    assert resolve_recipient(None, CONV, repository=Directory(name, other)).name_count == 2
    assert resolve_recipient(None, CONV, repository=Directory(other, name)).name_count == 2


@pytest.mark.parametrize('name, other', DISTINCT_PAIRS)
def test_names_that_a_person_can_tell_apart_are_not_look_alikes(name, other):
    from wechat_bridge.send.names import look_alike
    assert not look_alike(name, other) and not look_alike(other, name)
    assert resolve_recipient(None, CONV, repository=Directory(name, other)).name_count == 1
    assert resolve_recipient(None, CONV, repository=Directory(other, name)).name_count == 1


def test_no_two_different_ascii_letters_are_look_alikes_except_the_known_ones():
    import itertools
    import string
    from wechat_bridge.send.names import look_alike, name_keys
    chars = string.ascii_letters + string.digits + '|'
    alike = {a + b for a, b in itertools.combinations(chars, 2)
             if a.lower() != b.lower() and look_alike('x' + a + 'x', 'x' + b + 'x')}
    assert alike == {'lI', 'l1', 'l|', 'I1', 'I|', '1|', 'IL', 'L1', 'L|', 'o0', 'O0'}
    by_key = [{a + b for a, b in itertools.combinations(chars, 2)
               if a.lower() != b.lower() and name_keys('x' + a + 'x')[at] == name_keys('x' + b + 'x')[at]}
              for at in range(3)]
    assert by_key == [{'O0', 'o0'}, {'1|', 'I1', 'I|', 'O0', 'l1', 'lI', 'l|'},
                      {'1|', 'I1', 'IL', 'I|', 'L1', 'L|', 'O0', 'l1', 'lI', 'l|', 'o0'}]


THREE_KEYS = [   # name, case-blind key, key as written, key of versions 0.3
    ('Iris', 'iris', 'lris', 'lris'),
    ('lris', 'lris', 'lris', 'lris'),
    ('1ris', '1ris', 'lris', 'lris'),
    ('|ris', '|ris', 'lris', 'lris'),
    ('iris', 'iris', 'iris', 'iris'),
    ('IAN', 'ian', 'lAN', 'lan'),
    ('LAN', 'lan', 'LAN', 'lan'),
    ('Mia', 'mia', 'Mia', 'mia'),
    ('MIA', 'mia', 'MlA', 'mla'),
    ('0tto', 'otto', 'Otto', 'otto'),
    ('Otto', 'otto', 'Otto', 'otto'),
    ('otto', 'otto', 'otto', 'otto'),
    ('Torn', 'torn', 'Tom', 'torn'),
    ('Tom', 'tom', 'Tom', 'tom'),
    ('torn', 'torn', 'tom', 'torn'),
    ('M om\u200b', 'mom', 'Mom', 'mom'),
    ('\u041c\u043e\u043c', 'mom', 'Mom', 'mom'),
    ('\uff29\uff41', 'ia', 'la', 'la'),
    ('\u0130ris', 'iris', '\u0130ris', 'i\u0307ris'),
    ('Stra\xdfe', 'strasse', 'Strabe', 'strasse'),
    ('\u03bdick', 'vick', 'vick', 'nick'),
    ('\u03a5an', 'uan', 'Yan', 'yan'),
    ('\u13aa', 'a', 'A', '\u13aa'),
    ('\u0555', 'o', 'O', '\u0585'),
    ('\u2160', 'i', 'l', 'l'),
    ('\u01c0', 'l', 'l', '\u01c0'),
    ('\u2223', 'l', 'l', '\u2223'),
    ('\u07c0', 'o', 'O', '\u07c0'),
    ('A|B', 'a|b', 'AlB', 'alb'),
    ('R2D2', 'r2d2', 'R2D2', 'r2d2'),
    ('\u674e\u660e', '\u674e\u660e', '\u674e\u660e', '\u674e\u660e'),
]


@pytest.mark.parametrize('name, folded, cased, first', THREE_KEYS)
def test_each_of_the_three_keys_has_its_recorded_value(name, folded, cased, first):
    """One equal key is enough for a look-alike, so a fault in one key can hide behind another. Each key is held
    by itself here."""
    from wechat_bridge.send import names
    assert (names.name_key(name), names.cased_key(name), names.first_key(name)) == (folded, cased, first)
    assert names.name_keys(name) == (folded, cased, first)


JOINED_BY = [   # a look-alike pair, and which of the three keys are equal for it (case-blind, as written, 0.3)
    ('Alice Example', '\u13aalice Example', '110'),
    ('Bob', 'B\u0585b', '110'),
    ('Alice', '\ua4eelice', '110'),
    ('Bill', 'Bi\u01c0l', '110'),
    ('Ivan', 'I\u03bdan', '110'),
    ('Scope', '\u0405\u0441\u043e\u0440\u0435', '111'),
    ('Hello', '\U0001d407\U0001d41e\U0001d425\U0001d425\U0001d428', '111'),
    ('Mia', 'M\u0406A', '101'),
    ('Iris', 'lris', '011'),
    ('Iris', '1ris', '011'),
    ('Iris', '|ris', '011'),
    ('Ian', 'lan', '011'),
    ('AI', 'Al', '011'),
    ('BILL', 'B1LL', '011'),
    ('mom', 'rnom', '010'),
    ('Pam', 'Parn', '010'),
    ('Tom', 'Torn', '010'),
    ('Otto', '0tt0', '101'),
    ('OTTO', '0TT0', '111'),
    ('IAN', 'LAN', '001'),
    ('Ian', 'Lan', '001'),
    ('1ily', 'Lily', '001'),
    ('AI', 'al', '001'),
    ('Ia', 'lA', '001'),
    ('Team 10', 'Team lo', '001'),
    ('\u017f\u03a5', 'sY', '011'),
    ('\u03bdick', 'nick', '001'),
    ('\u03c5an', 'yan', '001'),
]


@pytest.mark.parametrize('one, other, equal', JOINED_BY)
def test_each_look_alike_pair_is_joined_by_the_recorded_keys(one, other, equal):
    from wechat_bridge.send.names import name_keys
    assert ''.join('1' if mine == theirs else '0' for mine, theirs in zip(name_keys(one), name_keys(other))) == equal


def test_the_recorded_pairs_are_the_listed_look_alike_pairs():
    assert [(one, other) for one, other, _ in JOINED_BY] == LOOK_ALIKE_PAIRS
    assert {equal for _, _, equal in JOINED_BY} >= {'001', '010', '011', '101', '110', '111'}


FIRST_KEYS = [   # name, its key in versions 0.3
    ('Mom', 'mom'), ('M om\u200b', 'mom'), ('\u041c\u043e\u043c', 'mom'), ('M0m', 'mom'), ('Iris', 'lris'), ('lris', 'lris'), ('1ris', 'lris'),
    ('iris', 'iris'), ('IAN', 'lan'), ('LAN', 'lan'), ('Mia', 'mia'), ('MIA', 'mla'), ('\u03bdick', 'nick'), ('\u03a5an', 'yan'),
    ('\uff29\uff41', 'la'), ('\u674e\u660e', '\u674e\u660e'), ('Stra\u00dfe', 'strasse'), ('\u0130', 'i\u0307'),
]


@pytest.mark.parametrize('name, key', FIRST_KEYS)
def test_the_key_of_versions_0_3_is_kept_as_it_was(name, key):
    """A pair that 0.3 counted as look-alikes still counts: its key is one of the three, unchanged. This includes
    the flaw that capital I never meets small i ("MIA" gives "mla"); the case-blind key covers that pair."""
    from wechat_bridge.send.names import first_key, name_keys
    assert first_key(name) == key and name_keys(name)[2] == key


def test_the_key_of_versions_0_3_gives_the_recorded_result_for_every_character():
    """The two digests come from the name_key of 0.3.2 itself: its key of every code point between two letters,
    and of every pair of ASCII, Greek and Cyrillic characters and some special ones."""
    import hashlib
    import sys
    import unicodedata
    from wechat_bridge.send.names import first_key
    assert unicodedata.unidata_version == '16.0.0'
    single = hashlib.sha256()
    for point in range(sys.maxunicode + 1):
        if not 0xD800 <= point <= 0xDFFF:
            single.update(first_key('x' + chr(point) + 'z').encode() + b'\n')
    assert single.hexdigest() == '812b38bb847c0f6c821948485392d1f7c76f6a1e407ce290c65e363e11fcf615'
    alphabet = [chr(p) for p in (*range(0x20, 0x7F), *range(0x370, 0x400), *range(0x400, 0x530),
                                 0xDF, 0x130, 0x131, 0x17F, 0x251, 0x261, 0x1D26, 0x200B, 0x2160, 0xFF29)]
    pairs = hashlib.sha256()
    for one in alphabet:
        for two in alphabet:
            pairs.update(first_key(one + two).encode() + b'\n')
    assert pairs.hexdigest() == '583d9b9038ea6cfe8b6b082bdd7671605e92c67f6834ceef340254d4e706974b'


def test_one_equal_key_of_the_three_makes_a_look_alike():
    from wechat_bridge.send.names import look_alike_keys
    assert look_alike_keys(('a', 'b', 'c'), ('a', 'x', 'y')) and look_alike_keys(('a', 'b', 'c'), ('x', 'b', 'y'))
    assert look_alike_keys(('a', 'b', 'c'), ('x', 'y', 'c')) and not look_alike_keys(('a', 'b', 'c'), ('b', 'c', 'a'))
    with pytest.raises(ValueError):
        look_alike_keys(('a', 'b', 'c'), ('x', 'y'))


def test_a_data_file_that_is_not_the_expected_one_is_refused(tmp_path, monkeypatch):
    """A shortened file would still parse and would find fewer look-alikes, so the file is checked by its hash."""
    import hashlib
    from pathlib import Path
    from wechat_bridge.send import names
    data = Path(names.__file__).with_name('confusables.txt').read_bytes()
    assert hashlib.sha256(data).hexdigest() == names._DATA_SHA256
    assert len(names._standard_confusables()) == 6704
    for damaged in (data[:len(data) // 2], data[:data.rindex(b'\n', 0, len(data) // 2) + 1], data + b'0041;0042\n', b''):
        copy = tmp_path / 'names.py'
        (tmp_path / 'confusables.txt').write_bytes(damaged)
        monkeypatch.setattr(names, '__file__', str(copy))
        with pytest.raises(ValueError):
            names._standard_confusables()
    monkeypatch.undo()
    monkeypatch.setattr(names, '_DATA_SHA256', '0' * 64)
    with pytest.raises(ValueError):
        names._standard_confusables()


def test_the_confusables_data_file_is_whole_and_names_its_source():
    from pathlib import Path
    from wechat_bridge.send import names
    lines = Path(names.__file__).with_name('confusables.txt').read_text(encoding='ascii').splitlines()
    header = [line for line in lines if line.startswith('#')]
    rows = [line for line in lines if line and not line.startswith('#')]
    assert any('version 18.0.0' in line for line in header) and any('Unicode License V3' in line for line in header)
    assert len(rows) == 6704 and len({row.split(';')[0] for row in rows}) == 6704
    assert all(int(row.split(';')[0], 16) > 0x7f for row in rows)
    assert (Path(names.__file__).parents[3] / 'third_party/licenses/unicode-license-v3.txt').read_text().startswith('UNICODE LICENSE V3')
    # No ASCII character is rewritten by the map itself, so two ASCII letters never meet through it.
    assert not [point for point in names._MAP if point < 0x80]


def test_most_pairs_of_the_confusables_data_are_look_alikes():
    """Each source of the data against its prototype, where the Unicode tables of this Python know both. The pairs
    that are not found are compatibility characters that NFKC rewrites first, and a few signs. The counts are for
    Unicode 16.0 tables; they are fixed here so that a change shows."""
    import unicodedata
    from wechat_bridge.send import names
    assert unicodedata.unidata_version == '16.0.0'   # with other tables, count again and change the numbers below
    known = {point: prototype for point, prototype in names._standard_confusables().items()
             if 'Cn' not in {unicodedata.category(c) for c in chr(point) + prototype}}
    missed = [point for point, prototype in known.items()
              if not names.look_alike('x' + chr(point) + 'x', 'x' + prototype + 'x')]
    assert len(known) == 6527 and len(missed) == 177
    # The same count for each key by itself, so that a fault in one key cannot hide behind another.
    found = [sum(1 for point, prototype in known.items()
                 if names.name_keys('x' + chr(point) + 'x')[at] == names.name_keys('x' + prototype + 'x')[at])
             for at in range(3)]
    assert found == [5980, 6347, 2393]
    assert sum(1 for point in missed if unicodedata.normalize('NFKC', chr(point)) == chr(point)) == 9


def test_no_visible_character_vanishes_from_a_key():
    """A name must not lose a character that a person sees: an empty key is refused, and a shorter key would make
    two different names look-alikes. The data is newer than the Unicode tables of this Python, so a prototype can
    be a code point that those tables do not know."""
    import sys
    import unicodedata
    from wechat_bridge.send import names
    for point in range(sys.maxunicode + 1):
        c = chr(point)
        if (unicodedata.category(c) in names._DROPPED_CATEGORIES or c.isspace() or c in names._BLANKS
                or names.ignorable(c)):
            continue
        assert all(names.name_keys(c)), hex(point)
        assert 'xx' not in names.name_keys('x' + c + 'x'), hex(point)
    # A well and a child: both prototypes are outside Unicode 16.0.
    assert not names.look_alike('\u5c0f\u4e95', '\u5c0f\u5152') and not names.look_alike('\u5c0f\u4e95', '\u5c0f')
    assert resolve_recipient(None, CONV, repository=Directory('\u4e95', 'Dad')).name_count == 1


def test_a_name_that_differs_only_in_the_case_of_i_makes_the_recipient_ambiguous():
    for other in ('DANA QUILL', 'dANA qUILL', 'dana quill', 'Dana Qui\u01c0l', 'Dana QuiIl'):
        assert resolve_recipient(None, CONV, repository=Directory('Dana Quill', other)).name_count == 2, ascii(other)


def test_a_look_alike_contact_makes_the_recipient_ambiguous():
    cyrillic = resolve_recipient(None, CONV, repository=Directory('Mom', '\u041c\u043e\u043c'))
    assert cyrillic.name_count == 2
    assert resolve_recipient(None, CONV, repository=Directory('Mom', '\u674e\u660e')).name_count == 1
