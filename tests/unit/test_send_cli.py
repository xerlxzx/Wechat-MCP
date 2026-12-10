"""CLI send-message and send-unblock: the switch, a person at the terminal, bounded stdin and exit codes."""
import io
import json
import os

import pytest

from wechat_bridge import cli
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send import terminal
from wechat_bridge.send.log import SendLog, send_directory
from wechat_bridge.send.recipient import Recipient
from tests.unit.test_send import Fake

CONV = 'conversation_' + 'a' * 64


class FakeTerminal:
    def __init__(self, answer=True):
        self.answer, self.asked = answer, []
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def confirm_send(self, name, kind, text):
        self.asked.append(('send', name, kind, text)); return self.answer
    def confirm_unblock(self, conversation_id, name):
        self.asked.append(('unblock', conversation_id, name)); return self.answer


@pytest.fixture
def setup(tmp_path, source_root, monkeypatch):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.send import account, recipient
    config = create_config(tmp_path / 'state', source_root, repo_root=tmp_path / 'repo')
    monkeypatch.setattr(recipient, 'resolve_recipient', lambda cfg, cid: Recipient('Alice', 'direct', 1))
    monkeypatch.setattr(account, 'check_account', lambda cfg, pid, runner=None: None)
    return config


def run(config, monkeypatch, capsys, argv, *, stdin=b'hello\n', answer=True, driver=None):
    import sys
    from wechat_bridge.send import macos
    tty = FakeTerminal(answer)
    monkeypatch.setattr(terminal, 'Terminal', lambda: tty)
    fake = driver or Fake()
    fake.prepare = lambda: None
    monkeypatch.setattr(macos, 'MacDriver', lambda cfg: fake)
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(stdin)))
    code = cli.main(['--state-dir', str(config.state_dir), *argv])
    return code, json.loads(capsys.readouterr().out), tty, fake


SEND = ['send-message', '--conversation-id', CONV, '--recipient-name', 'Alice']


def test_send_message_without_the_switch_refuses_before_anything(setup, monkeypatch, capsys):
    code, out, tty, fake = run(setup, monkeypatch, capsys, SEND)
    assert (code, out) == (2, {'error': 'send_disabled', 'next_action': 'ask_user'})
    assert tty.asked == [] and fake.calls == []


def test_send_message_with_confirmation_sends_and_exits_zero(setup, monkeypatch, capsys):
    code, out, tty, fake = run(setup, monkeypatch, capsys, SEND + ['--enable-send'])
    assert code == 0 and out['state'] == 'sent'
    assert tty.asked == [('send', 'Alice', 'direct', 'hello')]
    assert 'click' in fake.calls
    assert send_directory(setup).stat().st_mode & 0o777 == 0o700   # the log lives inside the state directory


def test_a_declined_confirmation_sends_nothing(setup, monkeypatch, capsys):
    code, out, tty, fake = run(setup, monkeypatch, capsys, SEND + ['--enable-send'], answer=False)
    assert (code, out['error'], out['next_action']) == (2, 'send_cancelled', 'stop_and_report')
    assert fake.calls == []


def test_unconfirmed_exits_three_and_blocks_until_unblock(setup, monkeypatch, capsys):
    code, out, *_ = run(setup, monkeypatch, capsys, SEND + ['--enable-send'], driver=Fake(echo=False))
    assert code == 3 and out['state'] == 'unconfirmed' and out['blocked'] is True
    monkeypatch.setattr('wechat_bridge.send.log.MIN_INTERVAL_SECONDS', 0)
    code, out, *_ = run(setup, monkeypatch, capsys, SEND + ['--enable-send'], stdin=b'another text')
    assert (code, out['error'], out['next_action']) == (2, 'refused_conversation_blocked', 'ask_user')
    code, out, tty, _ = run(setup, monkeypatch, capsys, ['send-unblock', '--conversation-id', CONV], answer=False)
    assert out['error'] == 'send_cancelled' and CONV in SendLog(send_directory(setup), b'').blocks()
    code, out, tty, _ = run(setup, monkeypatch, capsys, ['send-unblock', '--conversation-id', CONV])
    assert (code, out) == (0, {'status': 'unblocked', 'conversation_id': CONV})
    assert tty.asked == [('unblock', CONV, 'Alice')]
    assert '"event": "unblock"' in (send_directory(setup) / 'send-log.jsonl').read_text()
    code, out, tty, _ = run(setup, monkeypatch, capsys, ['send-unblock', '--conversation-id', CONV])
    assert out == {'status': 'not_blocked', 'conversation_id': CONV} and tty.asked == []


def test_send_unblock_refuses_a_malformed_id(setup, monkeypatch, capsys):
    code, out, tty, _ = run(setup, monkeypatch, capsys, ['send-unblock', '--conversation-id', 'x'])
    assert (code, out['error']) == (2, 'invalid_id') and tty.asked == []


def test_no_controlling_terminal_refuses(setup, monkeypatch, capsys, tmp_path):
    import sys
    plain = tmp_path / 'not-a-tty'; plain.write_text('')
    monkeypatch.setattr(terminal, 'TTY', str(plain))
    monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(b'hi')))
    assert cli.main(['--state-dir', str(setup.state_dir), *SEND, '--enable-send']) == 2
    assert json.loads(capsys.readouterr().out)['error'] == 'send_confirmation_unavailable'
    monkeypatch.setattr(terminal, 'TTY', str(tmp_path / 'missing'))
    assert cli.main(['--state-dir', str(setup.state_dir), 'send-unblock', '--conversation-id', CONV]) == 2
    assert json.loads(capsys.readouterr().out)['error'] == 'send_confirmation_unavailable'


def test_no_flag_skips_the_confirmation():
    options = {o for a in cli.build_parser()._subparsers._group_actions[0].choices['send-message']._actions
               for o in a.option_strings}
    assert options == {'-h', '--help', '--conversation-id', '--recipient-name', '--enable-send'}


@pytest.mark.parametrize('data, expected', [
    (b'hello\n\n', 'hello'), (b'two\nlines\n', 'two\nlines'), ('中文'.encode(), '中文'),
])
def test_stdin_text_is_read_and_trimmed(data, expected):
    assert cli.read_message_text(io.BytesIO(data)) == expected


@pytest.mark.parametrize('data', [b'x' * 8003, b'\xff\xfe'])
def test_stdin_is_bounded_and_strict(data):
    with pytest.raises(BridgeError) as info:
        cli.read_message_text(io.BytesIO(data))
    assert info.value.code == 'invalid_text'


def test_terminal_reads_the_answer_from_a_real_pty():
    master, slave = os.openpty()
    try:
        os.write(master, b'send\n')
        with terminal.Terminal(os.ttyname(slave)) as tty:
            assert tty.confirm_send('Alice\x1b[2J', 'direct', 'hi‮') is True
        shown = os.read(master, 4096).decode()
        assert '\\u{001b}' in shown and '\x1b' not in shown and '\\u{202e}' in shown
        os.write(master, b'yes\n')
        with terminal.Terminal(os.ttyname(slave)) as tty:
            assert tty.confirm_send('Alice', 'group', 'hi') is False
    finally:
        os.close(master); os.close(slave)


def test_printable_keeps_newlines_only_when_asked():
    assert terminal.printable('a\nb') == 'a\\u{000a}b'
    assert terminal.printable('a\nb', keep_newlines=True) == 'a\nb'


def test_serve_passes_the_send_switch(tmp_path, monkeypatch):
    started = {}
    monkeypatch.setattr('wechat_bridge.mcp.server.serve', lambda config, **kwargs: started.update(kwargs))
    assert cli.main(['--state-dir', str(tmp_path / 'missing'), 'serve', '--enable-send']) == 0
    assert started['enable_send'] is True
