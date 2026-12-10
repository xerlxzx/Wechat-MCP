import ast
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.setup import lldb_capture
from wechat_bridge.setup.lldb_capture import EXIT_CODES
from wechat_bridge.setup.system import CAPTURE_EXIT_STATUS, SystemBackend

HELPER = Path(lldb_capture.__file__)

CAUSE_EXITS = [
    (10, "debug_launch_failed"), (11, "capture_output_exists"), (12, "capture_source_symlink"),
    (13, "capture_no_encrypted_pages"), (14, "capture_launch_target_invalid"),
    (15, "capture_breakpoint_failed"), (16, "capture_owned_identity_unavailable"),
    (17, "capture_arch_unsupported"), (18, "capture_resume_failed"),
]


class FakeStdin(io.BytesIO):
    def close(self):
        self.sent = self.getvalue()
        super().close()


def run_backend_capture(tmp_path, monkeypatch, exit_code):
    backend = SystemBackend()
    backend.lldb_python = ""
    monkeypatch.setattr(backend, "preflight", lambda: None)
    launched = {}

    def popen(args, **kwargs):
        launched.update(args=args, env=kwargs["env"], stdin=FakeStdin())
        return SimpleNamespace(stdin=launched["stdin"], wait=lambda **kw: exit_code)
    monkeypatch.setattr("wechat_bridge.setup.system.subprocess.Popen", popen)
    plan = SimpleNamespace(directory=tmp_path, copy_path=tmp_path / "trial.app",
                           config=SimpleNamespace(account_root=tmp_path / "account_folder"))
    try:
        backend.capture(plan)
    finally:
        run_backend_capture.launched = launched


def test_helper_gets_a_minimal_environment_and_the_account_path_on_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONSTARTUP", "/planted.py")
    monkeypatch.setenv("DYLD_INSERT_LIBRARIES", "/planted.dylib")
    monkeypatch.setenv("UNRELATED_SECRET", "x")
    monkeypatch.setenv("HOME", "/home-for-test")
    run_backend_capture(tmp_path, monkeypatch, 0)
    launched = run_backend_capture.launched
    assert not {"PYTHONSTARTUP", "DYLD_INSERT_LIBRARIES", "UNRELATED_SECRET"} & set(launched["env"])
    assert launched["env"]["HOME"] == "/home-for-test"
    assert launched["env"]["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin" and "PYTHONPATH" in launched["env"]
    assert not any("account_folder" in arg for arg in launched["args"]) and "--db-root" not in launched["args"]
    assert launched["stdin"].sent == str(tmp_path / "account_folder" / "db_storage").encode() + b"\n"


def test_helper_without_a_database_root_on_stdin_fails_closed(tmp_path):
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "lldb.py").write_text("")
    result = subprocess.run([sys.executable, str(HELPER), "--exe", str(tmp_path / "missing"),
                             "--out", str(tmp_path / "captured.json"), "--owned", str(tmp_path / "owned.json")],
                            env=dict(os.environ, PYTHONPATH=str(stub)), cwd=tmp_path, input="",
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert [json.loads(line)["error"] for line in result.stdout.splitlines()] == ["capture_failed"]


@pytest.mark.parametrize("exit_code, expected", [
    (1, "capture_failed"), (2, "capture_failed"), (3, "capture_timeout"), (4, "capture_process_ended"),
    (5, "capture_failed"), (99, "capture_failed"), (-9, "capture_failed"), *CAUSE_EXITS,
])
def test_capture_subprocess_reports_distinct_failure(tmp_path, monkeypatch, exit_code, expected):
    with pytest.raises(BridgeError, match=f"^{expected}$"):
        run_backend_capture(tmp_path, monkeypatch, exit_code)


def test_capture_subprocess_success_raises_nothing(tmp_path, monkeypatch):
    run_backend_capture(tmp_path, monkeypatch, 0)


def test_exit_code_table_is_fixed_and_disjoint_from_reserved_statuses():
    assert sorted(EXIT_CODES.items(), key=lambda item: item[1]) == [(c, e) for e, c in CAUSE_EXITS]
    assert len(set(EXIT_CODES.values())) == len(EXIT_CODES)
    assert not set(EXIT_CODES.values()) & {0, 1, 2, 3, 4}
    assert all(re.fullmatch(r"[a-z]+(_[a-z]+)+", code) for code in CAPTURE_EXIT_STATUS.values())
    assert set(CAPTURE_EXIT_STATUS.values()) == set(EXIT_CODES) | {"capture_timeout", "capture_process_ended"}


def test_helper_raises_only_table_codes():
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    raised = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            name = getattr(node.exc.func, "id", None)
            assert name != "RuntimeError"
            if name == "CaptureFailure":
                raised.append(node.exc.args[0].value)
    assert sorted(raised) == sorted(set(EXIT_CODES) - {"debug_launch_failed"})


def test_unknown_capture_failure_code_falls_back():
    assert lldb_capture.CaptureFailure("not_a_code").code == "capture_failed"


def run_helper(tmp_path, *, out=None, exe=None, root=None):
    """Run the real helper with a stub lldb module; only pre-debugger checks run."""
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    (stub / "lldb.py").write_text("")
    result = subprocess.run([
        sys.executable, str(HELPER), "--exe", str(exe or tmp_path / "missing"),
        "--out", str(out or tmp_path / "state" / "captured.json"),
        "--owned", str(tmp_path / "state" / "owned.json"), "--timeout", "10",
    ], env=dict(os.environ, PYTHONPATH=str(stub)), cwd=tmp_path,
        input=str(root or tmp_path / "missing-root") + "\n", capture_output=True, text=True, timeout=30)
    return result.returncode, [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture
def helper_inputs(tmp_path):
    directory = tmp_path.resolve()
    exe = directory / "probe"
    exe.write_bytes(b"")
    root = directory / "db"
    root.mkdir()
    return directory, exe, root


def test_helper_reports_existing_output(helper_inputs):
    directory, exe, root = helper_inputs
    out = directory / "captured.json"
    out.write_text("{}")
    assert run_helper(directory, out=out, exe=exe, root=root) == (
        11, [{"type": "capture_error", "error": "capture_output_exists"}])


def test_helper_reports_source_symlink(helper_inputs):
    directory, exe, root = helper_inputs
    real = directory / "real.db"
    real.write_bytes(bytes(range(256)) * 16)
    (root / "link.db").symlink_to(real)
    assert run_helper(directory, exe=exe, root=root) == (
        12, [{"type": "capture_error", "error": "capture_source_symlink"}])


def test_helper_reports_no_encrypted_pages(helper_inputs):
    directory, exe, root = helper_inputs
    (root / "plain.db").write_bytes(b"SQLite format 3\0" + bytes(4080))
    assert run_helper(directory, exe=exe, root=root) == (
        13, [{"type": "capture_error", "error": "capture_no_encrypted_pages"}])


def test_helper_unknown_failure_stays_capture_failed(helper_inputs):
    directory, _, root = helper_inputs
    assert run_helper(directory, root=root) == (
        2, [{"type": "capture_error", "error": "capture_failed"}])
