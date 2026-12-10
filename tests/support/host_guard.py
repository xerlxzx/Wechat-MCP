"""Fail any test that touches the host's WeChat app or account container.

An audit hook covers open, listdir, scandir, chdir and subprocess arguments;
os.stat, os.lstat and os.access raise no audit event, so they are wrapped. Each
hit raises HostAccessError and is also recorded, because the code under test
may catch the exception; the per-test check in conftest fails on any record.
"""
import os
import sys

from wechat_bridge.core.config import DEFAULT_ACCOUNTS

# Captured at import, before any fixture patches the module attributes.
GUARDED = tuple(os.path.abspath(os.fspath(p)).lower() for p in (
    "/Applications/WeChat.app", DEFAULT_ACCOUNTS.parents[2]))  # .../Containers/com.tencent.xinWeChat
PATH_EVENTS = frozenset({"open", "os.listdir", "os.scandir", "os.chdir"})
violations = []
_active = False
_hook_installed = False
_wrapped = {}


class HostAccessError(AssertionError):
    """A test reached a guarded host path."""


def guarded_root(path):
    """Return the guarded root that path falls under, or None; fds and non-paths are ignored."""
    if isinstance(path, int) or not isinstance(path, (str, bytes, os.PathLike)):
        return None
    try:
        text = os.path.abspath(os.fsdecode(path)).lower()
    except (TypeError, ValueError):
        return None
    for root in GUARDED:
        if text == root or text.startswith(root + "/"):
            return root
    return None


def check(event, path):
    if _active and (root := guarded_root(path)) is not None:
        violations.append((event, root))
        raise HostAccessError(f"{event} reached the host path {root}")


def _hook(event, args):
    if not _active:
        return
    if event in PATH_EVENTS and args:
        check(event, args[0])
    elif event == "subprocess.Popen" and len(args) > 1:
        argv = args[1]
        for value in ([argv] if isinstance(argv, (str, bytes, os.PathLike)) else argv or ()):
            check(event, value)


def _wrap(name):
    real = getattr(os, name)

    def guarded(path, *args, **kwargs):
        check(f"os.{name}", path)
        return real(path, *args, **kwargs)
    guarded.__wrapped__ = real
    return guarded



def install():
    """Turn the guard on; the audit hook is permanent, so it is added once and gated by a flag."""
    global _active, _hook_installed
    if not _hook_installed:
        sys.addaudithook(_hook)
        _hook_installed = True
    for name in ("stat", "lstat", "access"):
        _wrapped[name] = getattr(os, name)
        setattr(os, name, _wrap(name))
    _active = True


def uninstall():
    global _active
    _active = False
    for name, real in _wrapped.items():
        setattr(os, name, real)
    _wrapped.clear()
