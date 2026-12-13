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
    from wechat_bridge.send.names import name_key
    latin = name_key('Mom')
    for lookalike in ('\u041c\u043e\u043c', '\u039c\u03bfm', 'M\u043em', 'M0m', 'mOm', 'M\u2800om', 'Mom\ue000'):
        assert name_key(lookalike) == latin, ascii(lookalike)
    assert name_key('Iris') == name_key('lris') == name_key('1ris')
    assert name_key('Alice') != name_key('Alicia')
    assert name_key('\u674e\u660e') == '\u674e\u660e'
    assert name_key('\u674e\u660e') != name_key('\u674e\u7ea2') and name_key('\u7ea2') != name_key('\u7ec5')
    assert name_key('\u30de\u30de') == '\u30de\u30de' and name_key('\uc5c4\ub9c8') == '\uc5c4\ub9c8'


def test_names_that_differ_only_in_case_share_a_skeleton():
    from wechat_bridge.send.names import name_key
    for name in ('Mia', 'Quill', 'Dana Quill', 'Iris Lin', 'william', 'ILLINOIS', 'Zo\u00eb'):
        keys = {name_key(form) for form in (name, name.upper(), name.lower(), name.swapcase(), name.title())}
        assert len(keys) == 1, name
    # A dotted capital I folds to i and a combining dot.
    assert name_key('\u0130stanbul') == name_key('Istanbul') == name_key('istanbul')


def test_look_alikes_from_the_unicode_confusables_data_share_a_skeleton():
    from wechat_bridge.send.names import name_key
    pairs = [('Alice Example', '\u13aalice Example'),    # Cherokee letter go for A
             ('Bob', 'B\u0585b'),                         # Armenian oh for o
             ('Alice', '\ua4eelice'),                     # Lisu letter a for A
             ('Bill', 'Bi\u01c0l'),                       # dental click for l
             ('Mom', 'rnom'), ('Pam', 'Parn'), ('Tom', 'Torn'),
             ('Ian', 'lan'), ('Ian', '1an'), ('Ian', '|an'), ('Otto', '0tt0'),
             ('Scope', '\u0405\u0441\u043e\u0440\u0435'),     # Cyrillic letters only
             ('Hello', '\U0001d407\U0001d41e\U0001d425\U0001d425\U0001d428')]   # mathematical bold
    for name, look_alike in pairs:
        assert name != look_alike and name_key(name) == name_key(look_alike), ascii(look_alike)
    # Names that a person can tell apart stay apart.
    for one, other in [('Alice', 'Alicia'), ('Jose', 'Jos\u00e9'), ('Ana', 'Anna'), ('Mom', 'Mum'), ('Tim', 'Tom'),
                       ('\u674e\u660e', '\u674e\u7ea2'), ('\u5c0f\u660e', '\u5c0f\u7ea2'), ('\u30de\u30de', '\u30d1\u30d1')]:
        assert name_key(one) != name_key(other), ascii(other)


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


def test_a_name_that_differs_only_in_the_case_of_i_makes_the_recipient_ambiguous():
    for other in ('DANA QUILL', 'dANA qUILL', 'dana quill', 'Dana Qu1ll', 'Dana Qui\u01c0l'):
        assert resolve_recipient(None, CONV, repository=Directory('Dana Quill', other)).name_count == 2, ascii(other)


def test_a_look_alike_contact_makes_the_recipient_ambiguous():
    cyrillic = resolve_recipient(None, CONV, repository=Directory('Mom', '\u041c\u043e\u043c'))
    assert cyrillic.name_count == 2
    assert resolve_recipient(None, CONV, repository=Directory('Mom', '\u674e\u660e')).name_count == 1
