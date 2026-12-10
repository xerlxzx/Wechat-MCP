import os
import pytest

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
