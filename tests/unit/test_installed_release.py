"""The shared Info.plist reader never lets a malformed file escape as an unhandled exception."""
import plistlib

import pytest

from tests.support.schemas import account_case
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.source.release import read_installed_release

MALFORMED = [
    pytest.param(None, id="missing"),
    pytest.param(b"\x00\x01not a plist", id="not-a-plist"),
    pytest.param(b"", id="empty"),
    pytest.param(plistlib.dumps({"CFBundleVersion": "270102"})[:60], id="truncated-xml"),
    pytest.param(plistlib.dumps({"a": "b"}, fmt=plistlib.FMT_BINARY)[:20], id="truncated-binary"),
    pytest.param(plistlib.dumps(["270102", "4.1.15"]), id="list-root"),
    pytest.param(plistlib.dumps("270102"), id="string-root"),
    pytest.param(b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleVersion</key>'
                 b'<integer>x</integer></dict></plist>', id="malformed-value"),
]


def write_plist(tmp_path, content):
    path = tmp_path / "Info.plist"
    if content is not None:
        path.write_bytes(content)
    return path


def test_reader_returns_build_and_version(tmp_path):
    path = write_plist(tmp_path, plistlib.dumps({"CFBundleVersion": "270102", "CFBundleShortVersionString": "4.1.15"}))
    assert read_installed_release(path) == ("270102", "4.1.15")


def test_reader_returns_none_for_missing_keys(tmp_path):
    assert read_installed_release(write_plist(tmp_path, plistlib.dumps({}))) == (None, None)


@pytest.mark.parametrize("content", MALFORMED)
def test_reader_refuses_malformed_plist(tmp_path, content):
    with pytest.raises(BridgeError, match="^source_version_unavailable$"):
        read_installed_release(write_plist(tmp_path, content))


@pytest.mark.parametrize("content", MALFORMED)
def test_open_adapter_refuses_malformed_installed_plist(tmp_path, monkeypatch, content):
    from wechat_bridge.adapters import wechat_4_1
    cfg = account_case(tmp_path)
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", write_plist(tmp_path, content))
    with pytest.raises(BridgeError, match="^source_version_unavailable$"):
        wechat_4_1.open_adapter(cfg)
