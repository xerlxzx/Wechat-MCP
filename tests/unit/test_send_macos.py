"""MacDriver: the private helper build, the checks before each run, and the helper protocol. No helper ever runs.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from wechat_bridge.send.driver import PressUncertain, UiError
from wechat_bridge.send.macos import BUILD_DIR, MacDriver, PREFIX, SOURCE


class Runner:
    """Stands in for xcrun swiftc and for the compiled helper."""
    def __init__(self, replies=None, build_rc=0):
        self.builds, self.runs, self.replies, self.build_rc = [], [], replies or {}, build_rc

    def __call__(self, args, **kwargs):
        if args[0] == '/usr/bin/xcrun':
            self.builds.append((args, kwargs))
            if self.build_rc == 0:
                Path(args[args.index('-o') + 1]).write_bytes(b'fake helper binary %d' % len(self.builds))
            return subprocess.CompletedProcess(args, self.build_rc, b'', b'')
        self.runs.append((args, kwargs))
        reply = self.replies.get(args[1], {'ok': True})
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, tuple):     # (stdout, stderr)
            return subprocess.CompletedProcess(args, 0, reply[0], reply[1])
        return subprocess.CompletedProcess(args, 0, reply if isinstance(reply, str) else json.dumps(reply), '')


def driver(tmp_path, runner=None):
    config = SimpleNamespace(state_dir=tmp_path / 'state')
    config.state_dir.mkdir(mode=0o700)
    runner = runner or Runner()
    return MacDriver(config, runner=runner), runner, config.state_dir / BUILD_DIR


def code(callable_, kind=UiError):
    with pytest.raises(kind) as info:
        callable_()
    return info.value.code


def test_build_uses_absolute_xcrun_a_clean_env_and_a_private_folder(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', str(tmp_path / 'evil') + ':/usr/bin')
    monkeypatch.setenv('DEVELOPER_DIR', str(tmp_path / 'evil'))
    mac, runner, folder = driver(tmp_path)
    mac.prepare()
    (args, kwargs), = runner.builds
    assert args[:3] == ['/usr/bin/xcrun', 'swiftc', '-O']
    assert kwargs['env']['PATH'] == '/usr/bin:/bin:/usr/sbin:/sbin' and 'DEVELOPER_DIR' not in kwargs['env']
    assert Path(args[-1]).parent == folder and Path(args[-1]).read_bytes() == SOURCE.read_bytes()   # compiles a private copy
    assert folder.stat().st_mode & 0o777 == 0o700
    binary = next(p for p in folder.iterdir() if p.name.startswith(PREFIX) and '.' not in p.name)
    assert binary.stat().st_mode & 0o777 == 0o700
    assert (folder / (binary.name + '.json')).stat().st_mode & 0o777 == 0o600


def test_helper_is_checked_before_every_run_and_rebuilt_when_replaced(tmp_path):
    mac, runner, folder = driver(tmp_path, Runner({'trusted': {'trusted': True}}))
    assert mac.trusted() and mac.trusted()
    assert len(runner.builds) == 1 and len(runner.runs) == 2
    binary = Path(runner.runs[0][0][0])
    binary.write_bytes(b'planted')   # same name, same mode, different content
    assert mac.trusted()
    assert len(runner.builds) == 2 and binary.read_bytes() != b'planted'


@pytest.mark.parametrize('tamper', ['mode', 'symlink', 'record'])
def test_a_writable_symlinked_or_unrecorded_helper_is_rebuilt(tmp_path, tamper):
    mac, runner, folder = driver(tmp_path, Runner({'trusted': {'trusted': True}}))
    mac.trusted()
    binary = Path(runner.runs[0][0][0])
    if tamper == 'mode':
        binary.chmod(0o777)
    elif tamper == 'symlink':
        target = tmp_path / 'elsewhere'; target.write_bytes(binary.read_bytes()); target.chmod(0o700)
        binary.unlink(); binary.symlink_to(target)
    else:
        (folder / (binary.name + '.json')).unlink()
    mac.trusted()
    assert len(runner.builds) == 2
    assert not binary.is_symlink() and binary.stat().st_mode & 0o777 == 0o700


def test_stale_builds_are_removed(tmp_path):
    mac, runner, folder = driver(tmp_path)
    folder.mkdir(mode=0o700)
    (folder / (PREFIX + '0123456789abcdef')).write_bytes(b'old')
    mac.prepare()
    assert not (folder / (PREFIX + '0123456789abcdef')).exists()


def test_a_failed_build_is_helper_unavailable(tmp_path):
    mac, runner, _ = driver(tmp_path, Runner(build_rc=1))
    assert code(mac.trusted) == 'helper_unavailable'
    mac.prepare()   # never raises


def test_a_public_build_folder_is_refused(tmp_path):
    mac, runner, folder = driver(tmp_path)
    folder.mkdir(mode=0o755); folder.chmod(0o755)
    assert code(mac.trusted) == 'helper_untrusted'
    assert runner.builds == []


def test_argv_carries_only_the_command_and_the_name_goes_on_stdin(tmp_path):
    mac, runner, _ = driver(tmp_path)
    mac.open_chat(77, 'Fictional Name', 'group')
    mac.click_send(77, 'Fictional Name', 'direct', 'hello', ('a line', 'another line'))
    for args, kwargs in runner.runs:
        assert len(args) == 2 and 'Fictional Name' not in ' '.join(args)
    request = json.loads(runner.runs[0][1]['input'])
    assert request == {'pid': 77, 'name': 'Fictional Name', 'kind': 'group', 'text': '', 'proof': []}
    press = json.loads(runner.runs[1][1]['input'])
    assert press == {'pid': 77, 'name': 'Fictional Name', 'kind': 'direct', 'text': 'hello', 'proof': ['a line', 'another line']}
    assert json.loads(runner.runs[1][1]['input'])['text'] == 'hello'


def test_pid_and_state_replies_are_validated(tmp_path):
    mac, runner, _ = driver(tmp_path, Runner({'pid': {'pid': 55}, 'state': {'state': {
        'title': 'A', 'count_label': None, 'composer_text': '', 'send_enabled': True, 'bubbles': ['x', 3], 'bubble_count': 2}}}))
    assert mac.wechat_pid() == 55
    state = mac.state(55)
    assert (state.title, state.count_label, state.composer_text, state.send_enabled, state.bubbles) == ('A', None, '', True, ('x',))
    assert state.bubble_count == 2
    del mac.runner.replies['state']['state']['bubble_count']       # without the count of the helper, no bubble is given
    assert (mac.state(55).title, mac.state(55).bubbles, mac.state(55).bubble_count) == ('A', (), None)
    for bad in ({'pid': 0}, {'pid': '55'}, {'pid': True}):
        mac.runner.replies['pid'] = bad
        assert code(mac.wechat_pid) == 'ui_unavailable'


def test_helper_error_codes_pass_through_only_when_known(tmp_path, capsys):
    mac, runner, _ = driver(tmp_path, Runner({'open': {'error': 'chat_name_ambiguous'},
                                              'activate': {'error': 'Fictional Name leaked'},
                                              'state': {'error': 'chat_not_in_list', 'diag': 'rows_now=3 steps=2'}}))
    assert code(lambda: mac.open_chat(1, 'n', 'direct')) == 'chat_name_ambiguous'
    assert code(lambda: mac.activate(1)) == 'ui_unavailable'
    assert code(lambda: mac.state(1)) == 'chat_not_in_list'
    assert 'rows_now=3 steps=2' in capsys.readouterr().err


MARK = 'wechat_ui: pressing\n'


@pytest.mark.parametrize('reply', [('not json', MARK), ('', 'other line\n' + MARK), subprocess.TimeoutExpired('x', 1, stderr=MARK),
                                   subprocess.TimeoutExpired('x', 1, stderr=MARK.encode())])
def test_unclear_output_after_the_press_mark_is_press_uncertain_elsewhere_ui_error(tmp_path, reply):
    mac, runner, _ = driver(tmp_path, Runner({'click_send': reply, 'set_composer': reply}))
    assert code(lambda: mac.click_send(1, 'n', 'direct', 't', ('p',)), PressUncertain) == 'ui_unavailable'
    assert code(lambda: mac.set_composer(1, 'n', 'direct', 't', ('p',))) == 'ui_unavailable'


@pytest.mark.parametrize('reply', ['not json', ('not json', 'wechat_ui: pressing later\n'), subprocess.TimeoutExpired('x', 1),
                                   subprocess.TimeoutExpired('x', 1, stderr='scrolling\n'), OSError()])
def test_a_press_step_that_ends_without_a_reply_before_the_mark_pressed_nothing(tmp_path, reply):
    """The helper writes the mark right before the press. A run that ends without a reply and without the mark,
    for example at its time limit while it scrolls the chat, ended before the press: nothing can have been sent."""
    mac, runner, _ = driver(tmp_path, Runner({'click_send': reply}))
    assert code(lambda: mac.click_send(1, 'n', 'direct', 't', ('p',))) == 'ui_unavailable'


def test_the_press_mark_of_the_driver_is_the_one_that_the_helper_writes_right_before_the_press():
    from pathlib import Path
    import wechat_bridge.send.macos as macos
    source = (Path(macos.__file__).parent / 'wechat_ui.swift').read_text(encoding='utf-8')
    assert f'let pressMark = "{macos.PRESS_MARK}"\n' in source
    press = source[source.index('case "click_send":'):source.index('case "clear_composer":')]
    mark = '    FileHandle.standardError.write(Data((pressMark + "\\n").utf8))\n    mouseClick(b, recheck:'
    assert mark in press and press.count('pressMark') == 1 and press.index('scrollToEnd(w)') < press.index('pressMark')


def test_a_refusal_reply_at_the_press_is_a_ui_error(tmp_path):
    mac, runner, _ = driver(tmp_path, Runner({'click_send': {'error': 'state_changed'}}))
    assert code(lambda: mac.click_send(1, 'n', 'direct', 't', ('p',))) == 'state_changed'


def test_helper_source_takes_names_from_stdin_and_refuses_duplicate_rows():
    source = SOURCE.read_text(encoding='utf-8')
    assert 'CommandLine.arguments.count == 2' in source and 'CommandLine.arguments[2]' not in source
    assert 'chat_name_ambiguous' in source and 'wechat_changed' in source and 'wechat_ambiguous' in source


def test_helper_never_presses_a_control_it_cannot_identify():
    """Every click target is found by an AX identifier or by the Send title; no tab-bar walk, no empty-identifier button."""
    import re
    source = SOURCE.read_text(encoding='utf-8')
    assert 'ident($0).isEmpty' not in source and 'for (btn,' not in source
    assert 'fail("chat_list_not_showing")' in source
    clicks = re.findall(r'\bmouseClick\((?!_ )(\w+)', source)
    assert sorted(set(clicks)) == ['b', 'rw']   # rw: the session_item_ row; b: the one 发送 button
    assert 'URLSession' not in source and 'NSPasteboard' not in source and 'keyboardEvent' not in source


def test_helper_compares_names_and_text_scalar_by_scalar():
    """String == is canonical equivalence (NFC equals NFD); the bridge compares code points, so the helper must too."""
    import re
    source = SOURCE.read_text(encoding='utf-8')
    assert 'Array(s.unicodeScalars)' in source
    assert not re.search(r'(==|!=)\s*(name|text)\b|\b(name|text)\s*(==|!=)', source)
    assert 'dropFirst("session_item_"' not in source and 'hasPrefix("session_item_")' not in source
    assert 'same(s?["title"] as? String, name)' in source
    assert source.count('same(s?["composer_text"] as? String, text)') == 2
    assert 'rowName($0) == nameScalars' in source


def test_names_reach_the_helper_with_their_code_points_unchanged(tmp_path):
    mac, runner, _ = driver(tmp_path, Runner({'open': {'ok': True}}))
    mac.open_chat(1, 'Café', 'direct')
    assert json.loads(runner.runs[-1][1]['input'])['name'] == 'Café'
