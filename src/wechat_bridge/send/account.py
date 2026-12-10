"""Account check: the running WeChat process must hold the configured account's databases open.

The recipient is resolved from the configured account, but the helper drives whatever account is logged in.
This check lists the open files of the one WeChat process the helper will drive and refuses unless a file
under the configured account's db_storage is among them and no other account's db_storage is. Unverified
against a live WeChat; it fails closed on any unclear answer.
"""
import os
import subprocess

from ..core.errors import BridgeError

LSOF = "/usr/sbin/lsof"
LSOF_TIMEOUT = 10


def open_paths(pid: int, *, runner=subprocess.run) -> list[str]:
    """Paths the process has open, from `lsof -Fn`; raises refused_account_unverified on any failure."""
    if type(pid) is not int or pid <= 0:
        raise BridgeError("refused_account_unverified")
    try:
        result = runner([LSOF, "-a", "-n", "-P", "-w", "-p", str(pid), "-Fn"], capture_output=True, timeout=LSOF_TIMEOUT,
                        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}, check=False)
    except (OSError, subprocess.SubprocessError):
        raise BridgeError("refused_account_unverified") from None
    if result.returncode != 0 or not isinstance(result.stdout, bytes):
        raise BridgeError("refused_account_unverified")
    paths = [os.fsdecode(line[1:]) for line in result.stdout.split(b"\n") if line.startswith(b"n/")]
    if not paths:
        raise BridgeError("refused_account_unverified")
    return paths


def check_account(config, pid: int, *, runner=subprocess.run) -> None:
    """Raise refused_wrong_account unless the process holds the configured account's db_storage, and no other."""
    ours = str(config.account_root / "db_storage") + "/"
    accounts = str(config.account_root.parent) + "/"
    held_ours = held_other = False
    for path in open_paths(pid, runner=runner):
        if path.startswith(ours):
            held_ours = True
        elif path.startswith(accounts) and "/db_storage/" in path[len(accounts):]:
            held_other = True
    if not held_ours or held_other:
        raise BridgeError("refused_wrong_account")
