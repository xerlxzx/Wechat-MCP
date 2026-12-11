import os
import pytest


def pytest_collection_modifyitems(config, items):
    """Tests marked lldb start Apple LLDB and run only with WECHAT_BRIDGE_LLDB_TESTS=1.

    They are the one allowed skip in a full run (.github/CONTRIBUTING.md). Run
    them when setup/ changes and before each release.
    """
    if os.environ.get("WECHAT_BRIDGE_LLDB_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="opt-in LLDB test: set WECHAT_BRIDGE_LLDB_TESTS=1")
    for item in items:
        if item.get_closest_marker("lldb") is not None:
            item.add_marker(skip)

@pytest.fixture
def source_root(tmp_path):
    root = tmp_path / "accounts" / "synthetic-account"
    for i, relative in enumerate(("contact/contact.db", "session/session.db",
            "message/message_resource.db", "hardlink/hardlink.db",
            "message/message_0.db", "message/message_1.db")):
        path = root / "db_storage" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes([i + 1]) * 16 + b"fixture")
    (root / "msg" / "file").mkdir(parents=True)
    return root


@pytest.fixture(autouse=True)
def stand_in_wxgf_decoders(monkeypatch, tmp_path_factory):
    """Every test sees the same WXGF decoders: the stand-in pillow-heif and no ffmpeg.

    The real pillow-heif (an opt-in GPLv2 extra) and any installed ffmpeg never run
    in the suite. A test turns ffmpeg on by pointing WECHAT_BRIDGE_FFMPEG at a script.
    """
    from tests.support.wxgf import FakePillowHeif
    from wechat_bridge.attachments import wxgf
    monkeypatch.setattr(wxgf, "_pillow_heif", lambda: FakePillowHeif)
    monkeypatch.setenv("WECHAT_BRIDGE_FFMPEG", str(tmp_path_factory.getbasetemp() / "no-ffmpeg-here"))


@pytest.fixture(autouse=True)
def stand_in_installed_release(monkeypatch, tmp_path_factory):
    """The suite never reads the host's WeChat Info.plist: a listed synthetic build stands in.

    The adapter reads wechat_4_1.INFO_PLIST and doctor reads release.INFO_PLIST.
    A test that needs another build points the one it exercises at its own plist.
    """
    import plistlib
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import release
    path = tmp_path_factory.getbasetemp() / "stand-in-Info.plist"
    path.write_bytes(plistlib.dumps({"CFBundleVersion": "270102", "CFBundleShortVersionString": "4.1.15"}))
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", path)
    monkeypatch.setattr(release, "INFO_PLIST", path)


@pytest.fixture(scope="session", autouse=True)
def host_access_guard():
    """For the whole session, any open, listdir, scandir or stat of the host's WeChat paths fails."""
    from tests.support import host_guard
    host_guard.install()
    yield host_guard
    host_guard.uninstall()


@pytest.fixture(autouse=True)
def no_host_access(host_access_guard):
    """Fail the test if it reached a guarded path, even when the code under test caught the error."""
    yield
    hits, host_access_guard.violations[:] = list(host_access_guard.violations), []
    assert not hits, f"host access during the test: {hits}"


@pytest.fixture(autouse=True)
def no_real_accessibility(monkeypatch):
    """The offspace path never reaches the real Accessibility layer in tests: each test passes a fake."""
    from wechat_bridge import offspace

    def refuse():
        raise AssertionError("a test reached the real Accessibility layer")
    monkeypatch.setattr(offspace, "system_layer", refuse)


@pytest.fixture(autouse=True)
def search_filter_always_on(monkeypatch):
    """Searches use the SQL prefilter however few index rows they read, so the synthetic cases test its SQL.

    test_search_fallback's threshold test sets the real value.
    """
    from wechat_bridge.search import live
    monkeypatch.setattr(live, "SEARCH_FILTER_MIN_ROWS", 0)
