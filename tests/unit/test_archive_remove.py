"""archive-remove deletes only the v0.2.0 archive files, only after a typed confirmation at a terminal."""
import fcntl
import io
import json
import os

import pytest

from wechat_bridge.core.errors import BridgeError

ARCHIVE = ("archive.sqlite3", "archive.sqlite3-wal", "archive.sqlite3-shm", "archive.sqlite3-journal",
           ".archive-import.lock", ".archive-watcher.lock")
# Every other file a state directory can hold; archive-remove must leave each one alone.
KEPT = ("keys.json", "master_secrets.json", "identity.json", "inventory.json", "config.json",
        "adapter-schemas.json", "image-material.json", "captured.json", ".lock", ".setup.lock",
        "proofs/one.json", "setup/active.json", "send/log.jsonl", "archive.sqlite3.bak", "notes-archive.sqlite3")


class Terminal(io.StringIO):
    """A stream that reports a terminal; the input is what the person types."""
    def isatty(self):
        return True


def state_dir(tmp_path, names=ARCHIVE + KEPT):
    state = tmp_path / "state"
    for name in names:
        path = state / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(b"synthetic")
    return state


def remaining(state):
    return sorted(p.relative_to(state).as_posix() for p in state.rglob("*") if p.is_file())


def remove(state, typed):
    from wechat_bridge.legacy_archive import remove_legacy_archive
    prompt = Terminal()
    result = remove_legacy_archive(state, stdin=Terminal(typed), stderr=prompt)
    return result, prompt.getvalue()


def test_typed_delete_removes_only_the_archive_files(tmp_path):
    state = state_dir(tmp_path)
    result, prompt = remove(state, "delete\n")
    assert result == {"status": "removed", "removed": list(ARCHIVE)}
    assert remaining(state) == sorted(KEPT)
    for name in ARCHIVE:
        assert name in prompt
    assert "synthetic" not in prompt and str(tmp_path) not in prompt
    assert "Type delete" in prompt
    assert "can hold messages that WeChat no longer has" in prompt and "they are gone" in prompt


@pytest.mark.parametrize("typed", ["", "\n", "yes\n", "DELETE\n", "delete please\n", "del"])
def test_any_other_answer_changes_nothing(tmp_path, typed):
    state = state_dir(tmp_path)
    before = remaining(state)
    assert remove(state, typed)[0] == {"status": "not_removed", "removed": []}
    assert remaining(state) == before


def test_without_a_terminal_it_refuses_and_changes_nothing(tmp_path):
    from wechat_bridge.legacy_archive import remove_legacy_archive
    state = state_dir(tmp_path)
    before = remaining(state)
    for stdin, stderr in ((io.StringIO("delete\n"), Terminal()), (Terminal("delete\n"), io.StringIO())):
        with pytest.raises(BridgeError) as info:
            remove_legacy_archive(state, stdin=stdin, stderr=stderr)
        assert info.value.code == "confirmation_required"
    assert remaining(state) == before


@pytest.mark.parametrize("lock", [".archive-import.lock", ".archive-watcher.lock"])
def test_a_held_v0_2_0_lock_refuses_before_the_prompt(tmp_path, lock):
    state = state_dir(tmp_path)
    before = remaining(state)
    fd = os.open(state / lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # what a running v0.2.0 server holds
        with pytest.raises(BridgeError) as info:
            remove(state, "delete\n")
        assert info.value.code == "archive_in_use"
    finally:
        os.close(fd)
    assert remaining(state) == before
    assert remove(state, "delete\n")[0]["status"] == "removed"


def test_lock_files_are_never_created(tmp_path):
    state = state_dir(tmp_path, ("archive.sqlite3", "keys.json"))
    assert remove(state, "delete\n")[0] == {"status": "removed", "removed": ["archive.sqlite3"]}
    assert remaining(state) == ["keys.json"]


def test_nothing_to_remove_needs_no_terminal(tmp_path):
    from wechat_bridge.legacy_archive import remove_legacy_archive
    state = state_dir(tmp_path, KEPT)
    result = remove_legacy_archive(state, stdin=io.StringIO(), stderr=io.StringIO())
    assert result == {"status": "nothing_to_remove", "removed": []}
    assert remaining(state) == sorted(KEPT)
    assert remove_legacy_archive(tmp_path / "missing", stdin=io.StringIO(), stderr=io.StringIO())["status"] == "nothing_to_remove"


def test_a_link_is_removed_and_its_target_is_kept(tmp_path):
    state = state_dir(tmp_path, ("keys.json",))
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"synthetic")
    (state / "archive.sqlite3").symlink_to(outside)
    assert remove(state, "delete\n")[0]["removed"] == ["archive.sqlite3"]
    assert outside.read_bytes() == b"synthetic"
    assert not (state / "archive.sqlite3").is_symlink()


def test_a_linked_lock_file_is_refused(tmp_path):
    state = state_dir(tmp_path, ("archive.sqlite3",))
    (tmp_path / "elsewhere").write_bytes(b"")
    (state / ".archive-watcher.lock").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(BridgeError) as info:
        remove(state, "delete\n")
    assert info.value.code == "unsafe_state_path"
    assert (state / "archive.sqlite3").exists()


def test_a_linked_state_directory_is_refused(tmp_path):
    real = state_dir(tmp_path, ("archive.sqlite3",))
    link = tmp_path / "linked"
    link.symlink_to(real)
    with pytest.raises(BridgeError) as info:
        remove(link, "delete\n")
    assert info.value.code == "unsafe_state_path"
    assert (real / "archive.sqlite3").exists()


def test_a_failed_unlink_is_reported_by_name(tmp_path, monkeypatch):
    from wechat_bridge import legacy_archive
    state = state_dir(tmp_path, ("archive.sqlite3", "archive.sqlite3-wal"))
    real = os.unlink

    def unlink(path, *, dir_fd=None):
        if str(path).endswith("-wal"):
            raise PermissionError(13, "denied")
        real(path, dir_fd=dir_fd)
    monkeypatch.setattr(legacy_archive.os, "unlink", unlink)
    result, _ = remove(state, "delete\n")
    assert result == {"status": "partly_removed", "removed": ["archive.sqlite3"], "not_removed": ["archive.sqlite3-wal"]}


def test_a_state_directory_swapped_for_a_link_after_the_check_is_not_followed(tmp_path):
    from wechat_bridge.legacy_archive import remove_legacy_archive
    state = state_dir(tmp_path, ("archive.sqlite3", "keys.json"))
    other = state_dir(tmp_path / "other", ("archive.sqlite3", "keys.json"))

    class Swapping(Terminal):
        def readline(self, size=-1):
            # The person answers; between the check and the unlink the path becomes a link.
            os.rename(state, tmp_path / "moved")
            state.symlink_to(other)
            return "delete\n"
    with pytest.raises(BridgeError) as info:
        remove_legacy_archive(state, stdin=Swapping(), stderr=Terminal())
    assert info.value.code == "unsafe_state_path"
    assert (other / "archive.sqlite3").exists()
    assert (tmp_path / "moved" / "archive.sqlite3").exists()


def test_cli_without_a_terminal_prints_the_code_and_next_action(tmp_path, capsys):
    from wechat_bridge.cli import main
    state = state_dir(tmp_path)
    assert main(["--state-dir", str(state), "archive-remove"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "confirmation_required", "next_action": "ask_user"}
    assert (state / "archive.sqlite3").exists()


def test_cli_removes_after_the_typed_confirmation(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    state = state_dir(tmp_path)
    monkeypatch.setattr("sys.stdin", Terminal("delete\n"))
    monkeypatch.setattr("sys.stderr", Terminal())
    assert main(["--state-dir", str(state), "archive-remove"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "removed", "removed": list(ARCHIVE)}
    assert remaining(state) == sorted(KEPT)


def test_cli_with_nothing_to_remove_exits_zero(tmp_path, capsys):
    from wechat_bridge.cli import main
    assert main(["--state-dir", str(state_dir(tmp_path, KEPT)), "archive-remove"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "nothing_to_remove"
