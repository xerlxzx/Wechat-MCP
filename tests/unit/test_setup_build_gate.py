"""Setup refuses every installed build on which capture is not validated, before any change."""
import plistlib

import pytest

from tests.integration.test_key_coverage import case
from tests.support.setup import FakeBackend
from wechat_bridge.core.config import read_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.setup.prepare import SETUP_VALIDATED_BUILDS
from wechat_bridge.source.release import SUPPORTED_RELEASES


def setup_case(tmp_path):
    cfg, inventory, manifest = case(tmp_path)
    backend = FakeBackend(tmp_path)
    backend.candidates = {e.relative_path: {"enc_key": e.raw_key.hex()} for e in manifest.entries}
    return cfg, inventory, backend


def plan_dirs(cfg):
    root = cfg.state_dir / "setup"
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def prepare(cfg, inventory, backend):
    from wechat_bridge.setup.prepare import prepare_setup
    return prepare_setup(cfg, inventory, backend=backend)


def test_validated_builds_are_a_listed_subset_without_4_2_0():
    assert SETUP_VALIDATED_BUILDS == {"270102", "270135"}
    assert SETUP_VALIDATED_BUILDS <= set(SUPPORTED_RELEASES)
    assert "270348" not in SETUP_VALIDATED_BUILDS


@pytest.mark.parametrize("build", ["270102", "270135"])
def test_validated_build_prepares(tmp_path, build):
    cfg, inventory, backend = setup_case(tmp_path)
    backend.set_release(build, "4.1.15")
    plan = prepare(cfg, inventory, backend)
    assert plan_dirs(cfg) == [plan.plan_id]


@pytest.mark.parametrize("build, version", [
    ("270348", "4.2.0"),     # supported for reads, not validated for setup
    ("280001", "4.3.0"),     # unlisted
    ("270102", "4.2.0"),     # validated build with the wrong version
    ("270348", "4.1.15"),    # mixed pair
    (270102, "4.1.15"),      # build is not a string
    (["270102"], "4.1.15"),  # build is an array
    ({"b": "270102"}, "4.1.15"),  # build is a dictionary
    ("270102", 4.1),         # version is not a string
    (None, None),            # keys missing
])
def test_unvalidated_build_is_refused_before_any_plan(tmp_path, build, version):
    cfg, inventory, backend = setup_case(tmp_path)
    info = {k: v for k, v in (("CFBundleVersion", build), ("CFBundleShortVersionString", version)) if v is not None}
    (backend.app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    with pytest.raises(BridgeError, match="^setup_build_unvalidated$"):
        prepare(cfg, inventory, backend)
    assert plan_dirs(cfg) == []


@pytest.mark.parametrize("content", [
    None,                                                       # Info.plist missing
    b"\x00\x01not a plist",                                     # not a plist
    plistlib.dumps({"CFBundleVersion": "270102"})[:60],         # truncated XML
    plistlib.dumps(["270102", "4.1.15"]),                       # root is not a dictionary
    b'<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleVersion</key>'
    b'<integer>x</integer></dict></plist>',                    # malformed value
])
def test_malformed_info_plist_is_refused_before_any_plan(tmp_path, content):
    cfg, inventory, backend = setup_case(tmp_path)
    path = backend.app / "Contents/Info.plist"
    if content is None: path.unlink()
    else: path.write_bytes(content)
    with pytest.raises(BridgeError, match="^source_version_unavailable$"):
        prepare(cfg, inventory, backend)
    assert plan_dirs(cfg) == []


def test_run_refuses_a_build_that_changed_after_prepare(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    cfg, inventory, backend = setup_case(tmp_path)
    plan = prepare(cfg, inventory, backend)
    backend.running = False
    backend.set_release("270348", "4.2.0")
    with pytest.raises(BridgeError, match="^setup_build_unvalidated$"):
        run_capture(plan, backend=backend)
    assert not (cfg.state_dir / "setup/active.json").exists()
    assert not plan.copy_path.exists()
    assert backend.signed == []
    assert read_private_json(plan.directory / "journal.json")["stage"] == "prepared"
