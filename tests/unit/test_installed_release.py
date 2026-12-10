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


# The three malformed shapes that used to escape doctor as internal_error.
DOCTOR_MALFORMED = [p for p in MALFORMED if p.id in ("truncated-xml", "list-root", "malformed-value")]


def point_installed_plist(monkeypatch, path):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.source import release
    monkeypatch.setattr(release, "INFO_PLIST", path)
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", path)


def test_doctor_reports_the_installed_release(tmp_path, monkeypatch):
    from wechat_bridge.cli import doctor
    point_installed_plist(monkeypatch, write_plist(tmp_path, plistlib.dumps(
        {"CFBundleVersion": "270348", "CFBundleShortVersionString": "4.2.0"})))
    result = doctor(tmp_path / "state")
    assert (result["wechat_version"], result["wechat_build"]) == ("4.2.0", "270348")


@pytest.mark.parametrize("content", DOCTOR_MALFORMED)
def test_doctor_reads_a_malformed_plist_as_wechat_missing(tmp_path, monkeypatch, capsys, content):
    import json
    from wechat_bridge.cli import doctor, main
    point_installed_plist(monkeypatch, write_plist(tmp_path, content))
    result = doctor(tmp_path / "state")
    assert result["wechat_version"] is None and "wechat_build" not in result
    assert main(["--state-dir", str(tmp_path / "state"), "doctor"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["wechat_version"] is None
    assert printed["next_action"] == "install_requirements"


@pytest.mark.parametrize("content", DOCTOR_MALFORMED)
def test_status_tool_survives_a_malformed_plist(tmp_path, monkeypatch, content):
    from wechat_bridge.mcp.service import ToolService
    cfg = account_case(tmp_path)
    point_installed_plist(monkeypatch, write_plist(tmp_path, content))
    status = ToolService(cfg).status()
    assert status["environment"]["wechat_version"] is None
    assert status["next_action"] == "install_requirements"


@pytest.mark.parametrize("content", DOCTOR_MALFORMED)
def test_cli_archive_commands_report_source_version_unavailable(tmp_path, monkeypatch, capsys, content):
    import json
    from tests.integration.test_importer import import_case
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path)
    point_installed_plist(monkeypatch, write_plist(tmp_path, content))
    args = ["--state-dir", str(cfg.state_dir)]
    assert main(args + ["archive-refresh"]) == 2
    failed = json.loads(capsys.readouterr().out)
    assert (failed["error"], failed["next_action"]) == ("source_version_unavailable", "install_requirements")
    assert main(args + ["archive-status"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] == "install_requirements"
