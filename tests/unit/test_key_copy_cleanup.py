import os
import shutil
import pytest
from tests.unit.test_setup import prepared
from wechat_bridge.core.config import read_private_json, write_private_json

SECRET_HEX = b"synthetic shared passphrase".hex()


def run(tmp_path, *, drop=0):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    for key in list(backend.candidates)[:drop]: del backend.candidates[key]
    return plan, backend, run_capture(plan, backend=backend)


def copies(plan): return [plan.directory / n for n in ("captured.json", "captured.new", "candidates.json")]


def disabled(plan): return plan.directory / "WeChat.disabled"


def no_secret_left(plan):
    """No file under the plan directory holds the synthetic secret."""
    return not any(SECRET_HEX.encode() in p.read_bytes() for p in plan.directory.rglob("*")
                   if p.is_file() and not p.is_symlink())


def test_verified_and_recovered_removes_the_copies_and_the_disabled_app(tmp_path):
    plan, backend, result = run(tmp_path)
    assert (result.status, result.recovery_status) == ("verified", "recovered")
    assert result.key_copies_removed is True and result.app_copy_removed is True
    assert not any(p.exists() for p in copies(plan))
    assert not disabled(plan).exists() and not plan.copy_path.exists()
    assert (plan.config.state_dir / "keys.json").is_file()
    assert (plan.directory / "plan.json").is_file() and (plan.directory / "journal.json").is_file()


def test_partial_coverage_removes_the_copies(tmp_path):
    plan, _, result = run(tmp_path, drop=1)
    assert result.status == "partial_coverage" and result.recovery_status == "recovered"
    assert result.key_copies_removed is True and result.app_copy_removed is True
    assert not any(p.exists() for p in copies(plan))


def test_unverified_keys_remove_the_copies(tmp_path):
    plan, backend, _ = prepared(tmp_path)
    from wechat_bridge.setup.capture import run_capture
    backend.running = False
    backend.candidates = {k: {"enc_key": "00" * 32} for k in backend.candidates}
    result = run_capture(plan, backend=backend)
    assert result.status != "verified" and result.key_copies_removed is True
    assert not any(p.exists() for p in copies(plan))


@pytest.mark.parametrize("failure", ["capture_timeout", "capture_process_ended", "cancel"])
def test_a_failed_capture_removes_what_the_helper_wrote(tmp_path, failure):
    from wechat_bridge.setup.capture import run_capture
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    def write_then_fail(p):
        write_private_json(p.directory / "captured.json", {"keys": backend.candidates, "master_secrets": [SECRET_HEX]})
        (p.directory / "captured.new").write_text(SECRET_HEX)
        if failure == "cancel": raise KeyboardInterrupt
        from wechat_bridge.core.errors import BridgeError
        raise BridgeError(failure)
    backend.capture = write_then_fail
    result = run_capture(plan, backend=backend)
    assert result.status == ("cancelled" if failure == "cancel" else failure)
    assert result.key_copies_removed is True
    assert not any(p.exists() for p in copies(plan))
    assert no_secret_left(plan)


def test_incomplete_recovery_removes_the_copies_and_keeps_the_app_until_recover_completes(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    backend.owned_identity = (1, "a", "/x"); backend.current_identity = (1, "b", "/y")
    result = run_capture(plan, backend=backend)
    assert result.status == "verified" and result.recovery_status == "manual_restore_required"
    assert result.key_copies_removed is True and result.app_copy_removed is False
    assert not any(p.exists() for p in copies(plan))
    assert plan.copy_path.exists()
    backend.current_identity = backend.owned_identity
    recovered = recover_setup(plan, backend=backend)
    assert recovered.status == "recovered" and recovered.key_copies_removed is True
    assert recovered.app_copy_removed is True
    assert not plan.copy_path.exists() and not disabled(plan).exists()


def test_changed_installed_signature_removes_the_copies_but_keeps_the_disabled_app(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    backend.copy_bundle(backend.app, plan.copy_path)
    write_private_json(plan.directory / "candidates.json", {"version": 1, "entries": []})
    backend.signature_value = "changed"
    result = recover_setup(plan, backend=backend)
    assert result.status == "original_signature_changed"
    assert result.key_copies_removed is True and result.app_copy_removed is False
    assert disabled(plan).exists()


def test_killed_setup_run_leaves_no_secret_after_recover(tmp_path):
    """A SIGKILL after the helper wrote its output skips every finally block; recover cleans up."""
    from wechat_bridge.setup.prepare import update_journal
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    backend.running = False
    backend.copy_bundle(backend.app, plan.copy_path)
    update_journal(plan, stage="capture_started")
    write_private_json(plan.config.state_dir / "setup/active.json", {"plan_id": plan.plan_id})
    write_private_json(plan.directory / "captured.json", {"keys": backend.candidates, "master_secrets": [SECRET_HEX]})
    (plan.directory / "captured.new").write_text(SECRET_HEX)
    result = recover_setup(plan, backend=backend)
    assert (result.status, result.key_copies_removed, result.app_copy_removed) == ("recovered", True, True)
    assert not any(p.exists() for p in copies(plan))
    assert no_secret_left(plan)


def test_the_secret_is_scrubbed_even_when_the_journal_is_unreadable(tmp_path):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    write_private_json(plan.directory / "captured.json", {"keys": {}, "master_secrets": [SECRET_HEX]})
    (plan.directory / "captured.new").write_text(SECRET_HEX)
    (plan.directory / "journal.json").write_text("not json")
    with pytest.raises(BridgeError):
        recover_setup(plan, backend=backend)
    assert no_secret_left(plan)
    assert read_private_json(plan.directory / "captured.json") == {"keys": {}}


def test_symlinked_copy_is_not_followed(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = run(tmp_path)
    target = tmp_path / "outside.json"; target.write_text("keep")
    link = plan.directory / "candidates.json"; link.symlink_to(target)
    result = recover_setup(plan, backend=backend)
    assert result.status == "recovered" and result.key_copies_removed is False
    assert link.is_symlink() and target.read_text() == "keep"


def test_symlinked_disabled_app_is_not_followed(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = run(tmp_path)
    target = tmp_path / "outside.app"; target.mkdir(); (target / "keep").write_text("keep")
    disabled(plan).symlink_to(target)
    result = recover_setup(plan, backend=backend)
    assert result.status == "recovered" and result.app_copy_removed is False
    assert disabled(plan).is_symlink() and (target / "keep").read_text() == "keep"


def test_disabled_app_that_is_a_file_stays(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = run(tmp_path)
    disabled(plan).write_text("not a bundle")
    result = recover_setup(plan, backend=backend)
    assert result.status == "recovered" and result.app_copy_removed is False
    assert disabled(plan).read_text() == "not a bundle"


def test_symlink_inside_the_disabled_app_is_not_followed(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = run(tmp_path)
    target = tmp_path / "outside"; target.mkdir(); (target / "keep").write_text("keep")
    (disabled(plan) / "Contents").mkdir(parents=True)
    (disabled(plan) / "Contents/Frameworks").symlink_to(target)
    result = recover_setup(plan, backend=backend)
    assert result.status == "recovered" and result.app_copy_removed is True
    assert not disabled(plan).exists() and (target / "keep").read_text() == "keep"


def test_disabled_app_deletion_failure_does_not_fail_recovery(tmp_path, monkeypatch):
    from wechat_bridge.setup import recovery
    def failing(*args, **kwargs): raise PermissionError("denied")
    monkeypatch.setattr(recovery.shutil, "rmtree", failing)
    monkeypatch.setattr(failing, "avoids_symlink_attacks", True, raising=False)
    plan, _, result = run(tmp_path)
    assert (result.status, result.recovery_status) == ("verified", "recovered")
    assert result.app_copy_removed is False and result.key_copies_removed is True
    assert disabled(plan).exists()
    assert read_private_json(plan.directory / "journal.json")["recovered"] is True


def test_an_older_plan_loses_its_disabled_app_on_the_next_recover(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = run(tmp_path)
    shutil.copytree(backend.app, disabled(plan))
    result = recover_setup(plan, backend=backend)
    assert result.status == "recovered" and result.app_copy_removed is True
    assert not disabled(plan).exists()


def test_unrelated_files_untouched_and_second_run_idempotent(tmp_path):
    from wechat_bridge.setup.recovery import recover_setup
    plan, backend, _ = prepared(tmp_path)
    from wechat_bridge.setup.capture import run_capture
    backend.running = False
    (plan.directory / "notes.txt").write_text("x")
    assert run_capture(plan, backend=backend).key_copies_removed is True
    keys = (plan.config.state_dir / "keys.json").read_bytes()
    again = recover_setup(plan, backend=backend)
    assert again.status == "recovered" and again.key_copies_removed is True and again.app_copy_removed is True
    assert (plan.directory / "notes.txt").read_text() == "x"
    assert (plan.config.state_dir / "keys.json").read_bytes() == keys


def test_deletion_failure_does_not_fail_setup(tmp_path, monkeypatch):
    from wechat_bridge.setup import recovery
    real = os.unlink
    def failing(path, *args, **kwargs):
        if path == "captured.json": raise PermissionError("denied")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(recovery.os, "unlink", failing)
    plan, _, result = run(tmp_path)
    assert (result.status, result.recovery_status) == ("verified", "recovered")
    assert result.key_copies_removed is False
    assert (plan.directory / "captured.json").exists()
    assert read_private_json(plan.directory / "journal.json")["recovered"] is True


@pytest.mark.parametrize("change", [
    {"capture_status": "partial_coverage"},
    {"capture_status": "cancelled"},
    {"capture_status": None},
    {"recovered": False},
    {"coverage": None},
])
def test_copies_are_removed_whatever_the_journal_says(tmp_path, change):
    from wechat_bridge.setup.recovery import _remove_key_copies
    plan, _, result = run(tmp_path)
    journal = plan.directory / "journal.json"
    write_private_json(journal, read_private_json(journal) | change)
    for path in copies(plan): path.write_text("{}")
    assert _remove_key_copies(plan) is True
    assert not any(p.exists() for p in copies(plan))


def test_copies_are_removed_without_a_keys_json(tmp_path):
    from wechat_bridge.setup.recovery import _remove_key_copies
    plan, _, _ = run(tmp_path)
    (plan.config.state_dir / "keys.json").unlink()
    for path in copies(plan): path.write_text("{}")
    assert _remove_key_copies(plan) is True
    assert not any(p.exists() for p in copies(plan))
