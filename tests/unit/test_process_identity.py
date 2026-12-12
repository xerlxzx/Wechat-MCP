"""The owned-process identity reads ps in the C locale, so a Chinese locale cannot break setup."""
import os
import subprocess
from types import SimpleNamespace

import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.setup import lldb_capture, system
from wechat_bridge.setup.lldb_capture import CaptureFailure, launched_identity, parse_identity

EXE = "/tmp/synthetic/WeChat-trial.app/Contents/MacOS/WeChat"
# Synthetic ps lines: the C locale prints a five-field date; zh_CN folds month and day into fewer fields.
C_LINE = f"Sat Jan  3 04:05:06 2026     {EXE}\n"
ZH_LINE = f"六  1月/03 04:05:06 2026     {EXE}\n"


def test_c_locale_line_parses_to_start_time_and_executable():
    assert parse_identity(C_LINE) == ("Sat Jan 3 04:05:06 2026", EXE)


def test_an_executable_path_with_spaces_stays_whole():
    assert parse_identity("Sat Jan  3 04:05:06 2026 /tmp/a b/WeChat\n") == ("Sat Jan 3 04:05:06 2026", "/tmp/a b/WeChat")


@pytest.mark.parametrize("line", [ZH_LINE, "", "Sat Jan 3\n"])
def test_a_line_without_five_date_fields_is_refused(line):
    assert parse_identity(line) is None


def fake_ps(lines, calls):
    """A ps stand-in: returns the next line, records the environment, prints zh_CN unless LC_ALL is C."""
    def run(args, **kwargs):
        calls.append(kwargs.get("env"))
        line = lines.pop(0) if len(lines) > 1 else lines[0]
        if (kwargs.get("env") or {}).get("LC_ALL") != "C" and line:
            line = ZH_LINE
        return SimpleNamespace(returncode=0 if line else 1, stdout=line)
    return run


def test_helper_reads_ps_in_the_c_locale_whatever_the_caller_locale(monkeypatch):
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    calls = []
    assert launched_identity(123, EXE, run=fake_ps([C_LINE], calls), sleep=lambda s: None) == (
        "Sat Jan 3 04:05:06 2026", EXE)
    assert calls[0]["LC_ALL"] == "C" and calls[0]["LANG"] == "C"


def test_helper_retries_while_the_new_process_is_not_yet_visible():
    calls, now = [], [0.0]
    lines = ["", f"Sat Jan  3 04:05:06 2026 /usr/libexec/other\n", C_LINE]
    identity = launched_identity(123, EXE, run=fake_ps(lines, calls), clock=lambda: now[0],
                                 sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert identity == ("Sat Jan 3 04:05:06 2026", EXE) and len(calls) == 3


def test_helper_retry_is_bounded_and_fails_with_the_identity_code():
    calls, now = [], [0.0]
    with pytest.raises(CaptureFailure) as raised:
        launched_identity(123, EXE, run=fake_ps([""], calls), clock=lambda: now[0],
                          sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert raised.value.code == "capture_owned_identity_unavailable"
    assert now[0] <= lldb_capture.IDENTITY_RETRY_SECONDS + lldb_capture.IDENTITY_RETRY_PAUSE
    assert len(calls) <= lldb_capture.IDENTITY_RETRY_SECONDS / lldb_capture.IDENTITY_RETRY_PAUSE + 2


def test_helper_never_accepts_another_executable():
    now = [0.0]
    with pytest.raises(CaptureFailure):
        launched_identity(123, EXE, run=fake_ps(["Sat Jan  3 04:05:06 2026 /bin/zsh\n"], []),
                          clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))


def test_setup_run_reads_ps_in_the_c_locale(monkeypatch):
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    calls = []
    monkeypatch.setattr(system.subprocess, "run", fake_ps([C_LINE], calls))
    assert system.process_identity(123) == {"pid": 123, "started": "Sat Jan 3 04:05:06 2026", "executable": EXE}
    assert calls[0]["LC_ALL"] == "C" and calls[0]["LANG"] == "C"


def test_setup_run_refuses_a_malformed_ps_line(monkeypatch):
    monkeypatch.setattr(system.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=ZH_LINE))
    with pytest.raises(BridgeError, match="process_inspection_unknown"):
        system.process_identity(123)


def test_real_ps_in_a_chinese_locale_still_gives_one_identity_for_this_process(monkeypatch):
    """Both sides read the same running process (this test) and agree, with zh_CN set in the caller."""
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    code, out = lldb_capture.ps_identity(os.getpid())
    assert code == 0 and parse_identity(out) is not None
    current = system.process_identity(os.getpid())
    assert current["started"] == parse_identity(out)[0]
    assert current["started"].isascii()


def test_ps_identity_passes_a_fixed_environment():
    seen = {}
    def run(args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, C_LINE, "")
    assert lldb_capture.ps_identity(7, run=run) == (0, C_LINE)
    assert seen["env"] == lldb_capture.PS_ENVIRONMENT
