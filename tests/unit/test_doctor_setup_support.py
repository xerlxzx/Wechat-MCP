"""doctor says whether setup accepts the installed WeChat build before the person reaches discover or setup."""
import json
import plistlib

import pytest

from wechat_bridge.core.next_action import for_state


def installed(tmp_path, monkeypatch, build, version):
    """Point doctor at a synthetic Info.plist for this build."""
    from wechat_bridge.source import release
    path = tmp_path / "Info.plist"
    path.write_bytes(plistlib.dumps({"CFBundleVersion": build, "CFBundleShortVersionString": version}))
    monkeypatch.setattr(release, "INFO_PLIST", path)


def requirements_met(monkeypatch, tmp_path):
    library = tmp_path / "libsqlcipher.dylib"
    library.write_bytes(b"stand-in")
    monkeypatch.setattr("wechat_bridge.environment.DEFAULT_LIBRARY", library)


@pytest.mark.parametrize("build,version,supported", [
    ("270102", "4.1.15", True), ("270135", "4.1.15", True),
    ("270348", "4.2.0", False), ("270604", "4.2.1", False), ("270102", "4.2.0", False)])
def test_doctor_reports_setup_support_for_the_installed_build(tmp_path, monkeypatch, build, version, supported):
    from wechat_bridge.environment import SETUP_UNSUPPORTED_NOTE, doctor
    installed(tmp_path, monkeypatch, build, version)
    result = doctor(tmp_path / "state")
    assert (result["wechat_build"], result["wechat_version"], result["setup_supported"]) == (build, version, supported)
    assert result.get("setup_support_note") == (None if supported else SETUP_UNSUPPORTED_NOTE)


def test_the_note_names_no_command():
    from wechat_bridge.environment import SETUP_UNSUPPORTED_NOTE
    assert "--" not in SETUP_UNSUPPORTED_NOTE and "wechat-bridge" not in SETUP_UNSUPPORTED_NOTE


def test_without_wechat_setup_support_is_unknown(tmp_path, monkeypatch):
    from wechat_bridge.cli import doctor
    from wechat_bridge.source import release
    monkeypatch.setattr(release, "INFO_PLIST", tmp_path / "missing.plist")
    result = doctor(tmp_path / "state")
    assert result["setup_supported"] is None and "setup_support_note" not in result


def test_a_new_install_on_an_unvalidated_build_hears_wait_before_discover(tmp_path, monkeypatch, capsys):
    from wechat_bridge.cli import main
    installed(tmp_path, monkeypatch, "270604", "4.2.1")
    requirements_met(monkeypatch, tmp_path)
    assert main(["--state-dir", str(tmp_path / "state"), "doctor"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["configured"] is False and result["setup_supported"] is False
    assert result["next_action"] == "wait_for_project_update"


def test_saved_keys_keep_the_pipeline_on_an_unvalidated_build(tmp_path, monkeypatch, capsys):
    """An existing user whose WeChat updated is not told to wait: saved keys can still read."""
    from wechat_bridge.cli import main
    installed(tmp_path, monkeypatch, "270604", "4.2.1")
    requirements_met(monkeypatch, tmp_path)
    state = tmp_path / "state"; state.mkdir()
    (state / "keys.json").write_text("{}")
    assert main(["--state-dir", str(state), "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_discover"


def test_a_validated_build_still_starts_with_discover(tmp_path, monkeypatch, capsys):
    from wechat_bridge.cli import main
    installed(tmp_path, monkeypatch, "270102", "4.1.15")
    requirements_met(monkeypatch, tmp_path)
    assert main(["--state-dir", str(tmp_path / "state"), "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_discover"


def test_state_order_puts_the_setup_refusal_after_requirements_and_before_config():
    assert for_state(requirements_met=False, configured=False, key_error="setup_required",
                     setup_allowed=False) == "install_requirements"
    assert for_state(configured=False, key_error="setup_required", setup_allowed=False) == "wait_for_project_update"
    assert for_state(configured=False, key_error="setup_required", setup_allowed=True) == "run_discover"
    assert for_state(configured=False, key_error="setup_required", setup_allowed=None) == "run_discover"
    assert for_state(configured=False, key_error=None, setup_allowed=False) == "run_discover"


def test_doctor_and_setup_prepare_use_one_rule(tmp_path):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.setup.prepare import require_validated_build, setup_validated
    for build, version in (("270102", "4.1.15"), ("270348", "4.2.0"), ("270604", "4.2.1"), ("270135", "4.1.14")):
        app = tmp_path / build / version / "WeChat.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(
            plistlib.dumps({"CFBundleVersion": build, "CFBundleShortVersionString": version}))
        try:
            require_validated_build(app)
            accepted = True
        except BridgeError as error:
            assert error.code == "setup_build_unvalidated"
            accepted = False
        assert accepted == setup_validated(build, version)


def test_doctor_checks_the_library_that_config_names(tmp_path, monkeypatch, capsys, source_root):
    """A default library on disk does not make doctor say true when config.json names another, missing one."""
    from wechat_bridge.cli import main
    from wechat_bridge.core import config
    from wechat_bridge.core.config import create_config
    installed(tmp_path, monkeypatch, "270102", "4.1.15")
    requirements_met(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "DEFAULT_LIBRARY", tmp_path / "gone/libsqlcipher.dylib")
    state = tmp_path / "state"
    create_config(state, source_root, sqlcipher_library=tmp_path / "gone/libsqlcipher.dylib")
    assert main(["--state-dir", str(state), "doctor"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["sqlcipher_available"] is False and result["next_action"] == "install_requirements"
