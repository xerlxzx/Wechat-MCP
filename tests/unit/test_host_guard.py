"""The suite-wide guard fails any read of the host's WeChat app or account container."""
import os
from pathlib import Path
import subprocess

import pytest

from tests.support import host_guard
from wechat_bridge.core.config import DEFAULT_ACCOUNTS

APP_PLIST = Path("/Applications/WeChat.app/Contents/Info.plist")


@pytest.fixture
def expect_hit():
    """Run one guarded call, check that it raised and was recorded, then clear the record."""
    def run(call):
        with pytest.raises(host_guard.HostAccessError):
            call()
        assert host_guard.violations, "the guard raised without recording"
        host_guard.violations.clear()
    return run


@pytest.mark.parametrize("path", [APP_PLIST, DEFAULT_ACCOUNTS, DEFAULT_ACCOUNTS / "account" / "db_storage"],
                         ids=["app-plist", "accounts", "account-db"])
@pytest.mark.parametrize("call", [
    pytest.param(lambda p: p.open("rb"), id="Path.open"),
    pytest.param(lambda p: open(p, "rb"), id="open"),
    pytest.param(lambda p: os.open(p, os.O_RDONLY), id="os.open"),
    pytest.param(lambda p: p.is_file(), id="Path.is_file"),
    pytest.param(lambda p: p.exists(), id="Path.exists"),
    pytest.param(lambda p: p.stat(), id="Path.stat"),
    pytest.param(lambda p: os.lstat(p), id="os.lstat"),
    pytest.param(lambda p: list(p.iterdir()), id="Path.iterdir"),
    pytest.param(lambda p: os.listdir(p), id="os.listdir"),
    pytest.param(lambda p: list(os.scandir(p)), id="os.scandir"),
])
def test_guard_fails_every_access_to_a_host_path(expect_hit, path, call):
    expect_hit(lambda: call(path))


def test_guard_fails_a_subprocess_that_names_the_app(expect_hit):
    expect_hit(lambda: subprocess.run(["/usr/bin/true", "/Applications/WeChat.app"], check=False))


def test_guard_matches_case_insensitively_and_ignores_other_paths(tmp_path):
    assert host_guard.guarded_root("/applications/wechat.APP/Contents") is not None
    assert host_guard.guarded_root("/Applications/WeChat.application") is None
    assert host_guard.guarded_root(tmp_path) is None
    assert host_guard.guarded_root(3) is None
    (tmp_path / "f").write_text("x")
    assert (tmp_path / "f").is_file()
