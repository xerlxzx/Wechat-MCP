"""The trial copy: re-signed with its own entitlements, never the installed app, and deleted at recovery.

The entitlement test: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import os
import plistlib
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tests.unit.test_setup import prepared
from wechat_bridge.core.config import read_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.setup import system
from wechat_bridge.setup.system import SystemBackend

ENTITLEMENTS = {"com.apple.security.app-sandbox": True, "com.apple.security.network.client": True}


def trial_copy(tmp_path, name="WeChat-trial.app"):
    path = tmp_path.resolve() / "plan" / name
    (path / "Contents/MacOS").mkdir(parents=True)
    return path


def fake_codesign(monkeypatch, *, before=ENTITLEMENTS, after=ENTITLEMENTS, fail=None):
    """Record codesign calls; answer entitlement reads with `before` until the re-sign, then `after`."""
    calls, state = [], {"signed": False}
    def command(args, **kwargs):
        calls.append(args)
        if fail and fail in args: raise BridgeError("setup_command_failed")
        if "--entitlements" in args:
            value = after if state["signed"] else before
            return (b"" if value is None else plistlib.dumps(value) if isinstance(value, dict) else value), b""
        if "--force" in args: state["signed"] = True
        return b"", b""
    monkeypatch.setattr(system, "command", command)
    return calls


def test_sign_copy_preserves_entitlements_and_verifies_the_copy(tmp_path, monkeypatch):
    copy = trial_copy(tmp_path)
    calls = fake_codesign(monkeypatch)
    SystemBackend().sign_copy(copy)
    sign = next(args for args in calls if "--force" in args)
    assert sign == ["/usr/bin/codesign", "--force", "--deep", "--sign", "-",
                    "--preserve-metadata=entitlements", str(copy)]
    assert ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(copy)] in calls
    assert sum("--entitlements" in args for args in calls) == 2
    assert all(str(copy) == args[-1] for args in calls)


@pytest.mark.parametrize("after", [
    None,                                                      # entitlements dropped by the re-sign
    {"com.apple.security.app-sandbox": True},                  # one entitlement lost
    ENTITLEMENTS | {"com.apple.security.get-task-allow": True},  # one entitlement gained
])
def test_changed_entitlements_after_the_resign_are_refused(tmp_path, monkeypatch, after):
    fake_codesign(monkeypatch, after=after)
    with pytest.raises(BridgeError, match="^setup_entitlements_mismatch$"):
        SystemBackend().sign_copy(trial_copy(tmp_path))


@pytest.mark.parametrize("answer", [b"not a plist", b"<?xml version='1.0'?><plist><array/></plist>",
                                    b"<" * (system.ENTITLEMENTS_LIMIT + 1)])
def test_unreadable_entitlements_are_refused(tmp_path, monkeypatch, answer):
    fake_codesign(monkeypatch, before=answer)
    with pytest.raises(BridgeError, match="^setup_entitlements_mismatch$"):
        SystemBackend().sign_copy(trial_copy(tmp_path))


def test_failed_entitlement_read_is_refused_before_signing(tmp_path, monkeypatch):
    calls = fake_codesign(monkeypatch, fail="--entitlements")
    with pytest.raises(BridgeError, match="^setup_entitlements_mismatch$"):
        SystemBackend().sign_copy(trial_copy(tmp_path))
    assert not any("--force" in args for args in calls)


def test_a_copy_without_entitlements_stays_without(tmp_path, monkeypatch):
    fake_codesign(monkeypatch, before=None, after=None)
    SystemBackend().sign_copy(trial_copy(tmp_path))


@pytest.mark.parametrize("step", ["--force", "--verify"])
def test_codesign_failure_on_the_copy_has_its_own_code(tmp_path, monkeypatch, step):
    fake_codesign(monkeypatch, fail=step)
    with pytest.raises(BridgeError, match="^setup_sign_failed$"):
        SystemBackend().sign_copy(trial_copy(tmp_path))


def test_sign_copy_refuses_anything_but_the_trial_copy(tmp_path, monkeypatch):
    calls = fake_codesign(monkeypatch)
    backend = SystemBackend()
    target = trial_copy(tmp_path)
    link = target.parent / "link"
    link.symlink_to(target.parent)
    for path in (backend.app,                                  # the installed app itself
                 system.Path("/Applications/WeChat-trial.app"),  # a copy inside /Applications
                 trial_copy(tmp_path, "WeChat.app"),           # the wrong name
                 system.Path("WeChat-trial.app"),              # a relative path
                 link / "WeChat-trial.app",                    # a symlinked parent
                 target.parent / "missing" / "WeChat-trial.app"):  # no copy there
        with pytest.raises(BridgeError, match="^invalid_setup_copy$"):
            backend.sign_copy(path)
    assert calls == []


def test_copy_failure_has_its_own_code(tmp_path, monkeypatch):
    def failing(args, **kwargs): raise BridgeError("setup_command_failed")
    monkeypatch.setattr(system, "command", failing)
    with pytest.raises(BridgeError, match="^setup_copy_failed$"):
        SystemBackend().copy_bundle(tmp_path / "Source.app", tmp_path / "WeChat-trial.app")


def test_real_codesign_keeps_the_entitlements_of_a_synthetic_bundle(tmp_path):
    """Our own test program stands in for WeChat; a plain ad-hoc re-sign would drop these entitlements."""
    source = tmp_path.resolve() / "Probe.app"
    (source / "Contents/MacOS").mkdir(parents=True)
    (tmp_path / "probe.c").write_text("int main(void) { return 0; }\n")
    subprocess.run(["/usr/bin/clang", str(tmp_path / "probe.c"), "-o", str(source / "Contents/MacOS/Probe")],
                   check=True, capture_output=True, timeout=60)
    (source / "Contents/Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleExecutable": "Probe", "CFBundleIdentifier": "org.example.probe"}))
    (tmp_path / "entitlements.plist").write_bytes(plistlib.dumps(ENTITLEMENTS))
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--entitlements",
                    str(tmp_path / "entitlements.plist"), str(source)], check=True, capture_output=True, timeout=60)
    backend = SystemBackend()
    copy = tmp_path.resolve() / "plan" / "WeChat-trial.app"
    copy.parent.mkdir()
    backend.copy_bundle(source, copy)
    backend.sign_copy(copy)
    assert system.entitlements(copy) == ENTITLEMENTS
    assert system.entitlements(source) == ENTITLEMENTS


# Copy removal and the recovery lifecycle.

def plan_dir(tmp_path):
    directory = tmp_path.resolve() / "plan"
    directory.mkdir(exist_ok=True)
    return SimpleNamespace(directory=directory, copy_path=directory / "WeChat-trial.app")


def bundle(path):
    (path / "Contents/MacOS").mkdir(parents=True)
    (path / "Contents/MacOS/WeChat").write_bytes(b"copy")
    os.chmod(path / "Contents/MacOS/WeChat", 0o555)
    return path


def test_remove_copy_deletes_the_copy_and_the_disabled_copy(tmp_path):
    plan = plan_dir(tmp_path)
    bundle(plan.copy_path); bundle(plan.directory / "WeChat.disabled")
    (plan.directory / "plan.json").write_text("{}")
    assert SystemBackend().remove_copy(plan) is True
    assert sorted(p.name for p in plan.directory.iterdir()) == ["plan.json"]
    assert SystemBackend().remove_copy(plan) is True  # Nothing left: still done.


def test_remove_copy_never_follows_a_symlink(tmp_path):
    plan = plan_dir(tmp_path)
    outside = bundle(tmp_path / "outside.app")
    (plan.directory / "WeChat.disabled").symlink_to(outside)
    assert SystemBackend().remove_copy(plan) is False
    assert (outside / "Contents/MacOS/WeChat").exists()


def test_remove_copy_refuses_a_symlinked_plan_directory(tmp_path):
    real = plan_dir(tmp_path)
    bundle(real.copy_path)
    link = tmp_path / "link"
    link.symlink_to(real.directory)
    plan = SimpleNamespace(directory=link, copy_path=link / "WeChat-trial.app")
    assert SystemBackend().remove_copy(plan) is False
    assert real.copy_path.exists()


def test_remove_copy_refuses_a_file_in_place_of_the_copy(tmp_path):
    plan = plan_dir(tmp_path)
    plan.copy_path.write_bytes(b"not a bundle")
    assert SystemBackend().remove_copy(plan) is False
    assert plan.copy_path.exists()


def test_disable_copy_replaces_a_leftover_disabled_copy(tmp_path):
    plan = plan_dir(tmp_path)
    bundle(plan.copy_path)
    (bundle(plan.directory / "WeChat.disabled") / "old").write_text("x")
    SystemBackend().disable_copy(plan)
    assert not plan.copy_path.exists()
    assert not (plan.directory / "WeChat.disabled/old").exists()
    assert (plan.directory / "WeChat.disabled/Contents/MacOS/WeChat").exists()


def leftovers(plan):
    return [n for n in ("WeChat-trial.app", "WeChat.disabled") if os.path.lexists(plan.directory / n)]


@pytest.mark.parametrize("failure", [None, "capture_timeout", "setup_sign_failed", "setup_entitlements_mismatch",
                                     "cancel", "partial"])
def test_every_terminal_run_deletes_the_copy(tmp_path, failure):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    if failure == "partial":
        backend.candidates.pop(next(iter(backend.candidates)))
    elif failure in ("setup_sign_failed", "setup_entitlements_mismatch"):
        sign = backend.sign_copy
        def refuse(path, code=failure):
            sign(path); raise BridgeError(code)
        backend.sign_copy = refuse
    else:
        backend.fail = failure
    result = run_capture(plan, backend=backend)
    expected = {None: "verified", "cancel": "cancelled", "partial": "partial_coverage"}.get(failure, failure)
    assert (result.status, result.recovery_status) == (expected, "recovered")
    assert leftovers(plan) == []
    assert (backend.app / "Contents/MacOS/WeChat").read_bytes() == b"installed-app"


def test_failed_copy_delete_keeps_the_plan_open_until_recover_succeeds(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False; backend.remove_fails = True
    capture = backend.capture
    def capture_with_leftover(p):
        capture(p); (p.directory / "captured.new").write_text("partial helper output")
    backend.capture = capture_with_leftover
    result = run_capture(plan, backend=backend)
    # "verified" means captured.json existed and candidates.json was written.
    assert (result.status, result.recovery_status) == ("verified", "copy_cleanup_failed")
    # The app copy stays, but the key copies are deleted all the same.
    assert result.key_copies_removed is True
    assert not any(os.path.lexists(plan.directory / n) for n in ("captured.json", "captured.new", "candidates.json"))
    assert leftovers(plan) == ["WeChat.disabled"]
    journal = read_private_json(plan.directory / "journal.json")
    assert journal["stage"] == "copy_cleanup_failed" and journal["recovered"] is False
    assert (plan.config.state_dir / "setup/active.json").exists()
    assert backend.launched == 1  # The person gets WeChat back even so.
    backend.remove_fails = False
    assert recover_setup(plan, backend=backend).status == "recovered"
    assert leftovers(plan) == []
    assert not (plan.config.state_dir / "setup/active.json").exists()
    assert backend.launched == 1


def test_recover_deletes_a_disabled_copy_left_by_an_earlier_version(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    run_capture(plan, backend=backend)
    bundle(plan.directory / "WeChat.disabled")  # What v0.2.0 recovery left in place.
    backend.remove_fails = True
    result = recover_setup(plan, backend=backend)
    # The key copies of the verified plan are still deleted.
    assert (result.status, result.key_copies_removed) == ("copy_cleanup_failed", True)
    backend.remove_fails = False
    assert recover_setup(plan, backend=backend).status == "recovered"
    assert leftovers(plan) == []


def test_a_copy_that_may_still_run_is_never_deleted(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    backend.copy_bundle(backend.app, plan.copy_path)
    backend.owned_identity = (123, "start-a", str(plan.copy_path))
    backend.current_identity = (123, "start-b", "/other-app")
    assert recover_setup(plan, backend=backend).status == "manual_restore_required"
    assert leftovers(plan) == ["WeChat-trial.app"]


def test_cleanup_failed_has_a_recover_action(tmp_path):
    from wechat_bridge.cli import setup_outcome_action
    assert setup_outcome_action("verified", "copy_cleanup_failed", tmp_path) == "run_setup_recover"
