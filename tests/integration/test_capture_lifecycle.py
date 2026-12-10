"""Exercise the real LLDB helper against our own harmless executable only.

The passphrase report checks: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import json
import os
from pathlib import Path
import subprocess

import pytest

from tests.support.encrypted import create_database
from wechat_bridge.setup import lldb_capture
from wechat_bridge.setup.system import helper_environment, process_identity

# Starts Apple LLDB; opt-in with WECHAT_BRIDGE_LLDB_TESTS=1 (tests/conftest.py).
pytestmark = pytest.mark.lldb


@pytest.mark.parametrize("exit_code", [0, 255])
def test_native_process_exit_without_keys_is_not_timeout(tmp_path, exit_code):
    result, events, directory = run_probe(tmp_path, f"return {exit_code};")
    assert result.returncode == 4, (result.stdout, result.stderr)
    ended = next(e for e in events if e["type"] == "process_ended")
    assert ended["exit_status"] == exit_code
    finished = next(e for e in events if e["type"] == "capture_finished")
    assert finished["passphrase_candidates"] == [] and finished["passphrase_candidates_error"] is False
    assert finished["master_secrets_handed_over"] == 0 and "secrets" not in finished
    assert finished["matched_salt_calls_256000"] == finished["matched_salt_calls_2"] == 0
    assert not (directory / "captured.json").exists()


def test_native_capture_deadline_remains_timeout_and_closes_owned_process(tmp_path):
    result, events, directory = run_probe(tmp_path, "sleep(60); return 0;")
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert not any(e["type"] == "process_ended" for e in events)
    owned = json.loads((directory / "owned.json").read_text())
    assert process_identity(owned["pid"]) is None
    assert not (directory / "captured.json").exists()


def run_probe(tmp_path, body, *, root=None, headers=""):
    directory = tmp_path.resolve()
    source, executable = directory / "probe.c", directory / "probe"
    source.write_text("#include <unistd.h>\n" + headers + "int main(void) { " + body + " }\n")
    subprocess.run(["/usr/bin/clang", str(source), "-o", str(executable)],
                   check=True, capture_output=True, timeout=30)
    if root is None:
        root = directory / "db"
        create_database(root / "fixture.db", wal=False).close()
    lldb_python = subprocess.check_output(["/usr/bin/lldb", "-P"], text=True).strip()
    result = subprocess.run([
        "/usr/bin/python3", "-s", str(Path(lldb_capture.__file__)),
        "--exe", str(executable),
        "--out", str(directory / "captured.json"),
        "--owned", str(directory / "owned.json"), "--timeout", "10",
    ], env=helper_environment(lldb_python),
        input=str(root) + "\n", capture_output=True, text=True, timeout=45)
    events = [json.loads(line) for line in result.stdout.splitlines()]
    return result, events, directory


def test_native_capture_hands_over_a_passphrase_that_opens_two_databases(tmp_path):
    """Our probe derives keys from one synthetic passphrase the way SQLCipher does."""
    passphrase = b"synthetic shared passphrase"
    directory = tmp_path.resolve()
    root = directory / "db"
    for name in ("one.db", "two.db"):
        create_database(root / name, wal=False, passphrase=passphrase).close()
    calls = "".join(
        f'  {{ FILE *f = fopen("{root / name}", "rb"); unsigned char salt[16], key[32];\n'
        f'    if (!f || fread(salt, 1, 16, f) != 16) return 1; fclose(f);\n'
        f'    CCKeyDerivationPBKDF(kCCPBKDF2, secret, sizeof(secret) - 1, salt, 16,\n'
        f'                         kCCPRFHmacAlgSHA512, 256000, key, 32); }}\n'
        for name in ("one.db", "two.db"))
    body = (f'const char secret[] = "{passphrase.decode()}";\n' + calls + "  sleep(30); return 0;")
    result, events, directory = run_probe(directory, body, root=root,
                                          headers="#include <stdio.h>\n#include <CommonCrypto/CommonKeyDerivation.h>\n")
    assert result.returncode == 0, (result.stdout, result.stderr)
    finished = next(e for e in events if e["type"] == "capture_finished")
    assert finished["master_secrets_handed_over"] == 1
    assert [e["databases_verified"] for e in finished["passphrase_candidates"]] == [2]
    assert passphrase.hex() not in result.stdout and passphrase.decode() not in result.stdout
    captured = json.loads((directory / "captured.json").read_text())
    assert captured["master_secrets"] == [passphrase.hex()]
    assert set(captured["keys"]) == {"one.db", "two.db"}
    assert not (directory / "captured.new").exists()


def test_native_capture_hands_over_nothing_once_setup_run_has_gone(tmp_path):
    """A helper whose parent exited (setup run killed) keeps its keys but hands over no secret."""
    import sys
    import time
    passphrase = b"synthetic shared passphrase"
    directory = tmp_path.resolve()
    root = directory / "db"
    for name in ("one.db", "two.db"):
        create_database(root / name, wal=False, passphrase=passphrase).close()
    executable = _passphrase_probe(directory, root, passphrase)
    lldb_python = subprocess.check_output(["/usr/bin/lldb", "-P"], text=True).strip()
    log = directory / "capture.log"
    wrapper = directory / "wrapper.py"
    # The wrapper starts the helper the way setup run does, then exits at once.
    wrapper.write_text(
        "import subprocess, sys\n"
        "log = open(sys.argv[2], 'wb')\n"
        "child = subprocess.Popen(sys.argv[3:], stdin=subprocess.PIPE, stdout=log, stderr=log,\n"
        "                         start_new_session=True)\n"
        "child.stdin.write(sys.argv[1].encode() + b'\\n'); child.stdin.close()\n")
    subprocess.run([sys.executable, str(wrapper), str(root), str(log), "/usr/bin/python3", "-s",
                    str(Path(lldb_capture.__file__)), "--exe", str(executable),
                    "--out", str(directory / "captured.json"), "--owned", str(directory / "owned.json"),
                    "--timeout", "20"],
                   env=helper_environment(lldb_python), check=True, timeout=30)
    deadline = time.monotonic() + 90
    events = []
    while time.monotonic() < deadline:
        events = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
        if any(e["type"] in ("capture_finished", "capture_error") for e in events):
            break
        time.sleep(0.5)
    finished = next(e for e in events if e["type"] == "capture_finished")
    assert finished["master_secrets_handed_over"] == 0
    assert [e["databases_verified"] for e in finished["passphrase_candidates"]] == [2]
    captured = json.loads((directory / "captured.json").read_text())
    assert "master_secrets" not in captured and set(captured["keys"]) == {"one.db", "two.db"}
    assert passphrase.hex() not in (directory / "captured.json").read_text()


def _passphrase_probe(directory, root, passphrase):
    """Compile a probe that derives each database key from one passphrase, as SQLCipher does."""
    source, executable = directory / "probe.c", directory / "probe"
    calls = "".join(
        f'  {{ FILE *f = fopen("{root / name}", "rb"); unsigned char salt[16], key[32];\n'
        f'    if (!f || fread(salt, 1, 16, f) != 16) return 1; fclose(f);\n'
        f'    CCKeyDerivationPBKDF(kCCPBKDF2, secret, sizeof(secret) - 1, salt, 16,\n'
        f'                         kCCPRFHmacAlgSHA512, 256000, key, 32); }}\n'
        for name in ("one.db", "two.db"))
    source.write_text("#include <unistd.h>\n#include <stdio.h>\n#include <CommonCrypto/CommonKeyDerivation.h>\n"
                      f'int main(void) {{ const char secret[] = "{passphrase.decode()}";\n'
                      + calls + "  sleep(30); return 0; }\n")
    subprocess.run(["/usr/bin/clang", str(source), "-o", str(executable)],
                   check=True, capture_output=True, timeout=30)
    return executable
