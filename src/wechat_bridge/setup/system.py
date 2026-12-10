"""macOS subprocess boundary. No UI automation, original re-signing or sudo.

The entitlement-preserving re-sign in sign_copy: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import shutil
import signal
import stat
import subprocess
import time
from xml.parsers.expat import ExpatError

from ..core.config import read_private_json, reject_symlinks
from ..core.errors import BridgeError
from .lldb_capture import EXIT_CODES

# Only these fixed codes leave the helper; any other exit status is capture_failed.
CAPTURE_EXIT_STATUS = {3: "capture_timeout", 4: "capture_process_ended",
                       **{exit_code: code for code, exit_code in EXIT_CODES.items()}}
# The trial copy's fixed name, and the name it gets once disabled; recovery deletes both.
COPY_NAME = "WeChat-trial.app"
DISABLED_NAME = "WeChat.disabled"
# codesign prints the entitlements of one executable; a larger answer is refused, never parsed.
ENTITLEMENTS_LIMIT = 1 << 20


def command(args, *, timeout=30, env=None):
    """Run a fixed argument list without a shell; any failure raises setup_command_failed."""
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise BridgeError("setup_command_failed") from None
    if result.returncode:
        raise BridgeError("setup_command_failed")
    return result.stdout, result.stderr


def process_identity(pid):
    """Return pid, start time and executable, or None if the process is gone.

    The start time guards against PID reuse. Raises process_inspection_unknown.
    """
    try:
        result = subprocess.run(["/bin/ps", "-p", str(int(pid)), "-o", "lstart=", "-o", "comm="],
                                capture_output=True, text=True, timeout=5)
        if result.returncode or not result.stdout.strip():
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                return None
            except (PermissionError, OSError):
                pass
            raise BridgeError("process_inspection_unknown")
        # lstart is exactly five whitespace-delimited date fields; comm may include spaces.
        values = result.stdout.strip().split(None, 5)
        if len(values) != 6: raise BridgeError("process_inspection_unknown")
        return {"pid": int(pid), "started": " ".join(values[:5]), "executable": values[5]}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise BridgeError("process_inspection_unknown") from None


def check_trial_copy(path, app):
    """Refuse any path but a trial copy outside /Applications; raises invalid_setup_copy.

    Only string checks and an lstat of the copy itself, so the installed app is
    never opened here.
    """
    path = Path(path)
    if (path.name != COPY_NAME or path == Path(app) or not path.is_absolute()
            or Path("/Applications") in path.parents):
        raise BridgeError("invalid_setup_copy")
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode): raise BridgeError("invalid_setup_copy")
        reject_symlinks(path, "invalid_setup_copy")
    except OSError:
        raise BridgeError("invalid_setup_copy") from None


def entitlements(path):
    """The entitlements dictionary of a bundle's main executable; empty when it has none.

    Raises setup_entitlements_mismatch when codesign fails or prints anything
    other than an XML property-list dictionary.
    """
    try:
        out, _ = command(["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(path)])
        if len(out) > ENTITLEMENTS_LIMIT: raise ValueError
        if not out.strip(): return {}
        value = plistlib.loads(out, fmt=plistlib.FMT_XML)
    except (BridgeError, ValueError, ExpatError):
        raise BridgeError("setup_entitlements_mismatch") from None
    if not isinstance(value, dict): raise BridgeError("setup_entitlements_mismatch")
    return value


# Variables the LLDB helper keeps from the caller. The helper's environment is
# also the trial WeChat's environment, because LLDB passes it on at launch.
HELPER_ENVIRONMENT = ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "__CF_USER_TEXT_ENCODING", "DEVELOPER_DIR")


def helper_environment(lldb_python):
    """A minimal environment for the LLDB helper: no caller PYTHON* or DYLD_* variables."""
    env = {name: os.environ[name] for name in HELPER_ENVIRONMENT if name in os.environ}
    env.update({name: value for name, value in os.environ.items() if name.startswith("LC_")})
    env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", PYTHONPATH=lldb_python)
    return env


class SystemBackend:
    """Subprocess operations for setup on macOS; only the signed copy is ever modified."""
    app = Path("/Applications/WeChat.app")

    def preflight(self):
        """Report LLDB and platform readiness (arm64 macOS, not root)."""
        self.lldb_python = command(["/usr/bin/lldb", "-P"])[0].decode().strip()
        command(["/usr/bin/python3", "-c", "import lldb"], env=helper_environment(self.lldb_python))
        return {"lldb_ready": True, "platform_ready": platform.system() == "Darwin"
                and platform.machine() == "arm64" and os.geteuid() != 0}

    def signature(self, app):
        """Verify the bundle's signature and return a digest of its codesign details."""
        command(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)])
        out, err = command(["/usr/bin/codesign", "-dvvv", str(app)])
        return hashlib.sha256(out + err).hexdigest()

    def is_running(self, app):
        """True if any WeChat process runs; an unclear answer raises process_inspection_unknown."""
        try:
            result = subprocess.run(["/usr/bin/pgrep", "-x", "WeChat"], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            raise BridgeError("process_inspection_unknown") from None
        # Any running WeChat client blocks launch; two copies share account data.
        if result.returncode == 1: return False
        if result.returncode == 0 and result.stdout.strip(): return True
        raise BridgeError("process_inspection_unknown")

    def copy_bundle(self, app, dest):
        """Copy the bundle to a new path; raises setup_copy_exists or setup_copy_failed."""
        if dest.exists(): raise BridgeError("setup_copy_exists")
        reject_symlinks(dest, "unsafe_state_path")
        try:
            command(["/usr/bin/ditto", str(app), str(dest)], timeout=180)
        except BridgeError:
            raise BridgeError("setup_copy_failed") from None

    def sign_copy(self, path):
        """Ad-hoc sign the trial copy only, keeping the entitlements its copied signature carries.

        Without its entitlements the copy cannot open the WeChat container and
        exits at launch. Hardened-runtime flags are not kept, so LLDB can start
        it. Raises invalid_setup_copy (not the trial copy), setup_sign_failed or
        setup_entitlements_mismatch (the copy's entitlements changed or could
        not be read).
        """
        check_trial_copy(path, self.app)
        before = entitlements(path)
        try:
            command(["/usr/bin/codesign", "--force", "--deep", "--sign", "-",
                     "--preserve-metadata=entitlements", str(path)], timeout=120)
            command(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(path)], timeout=60)
        except BridgeError:
            raise BridgeError("setup_sign_failed") from None
        if entitlements(path) != before:
            raise BridgeError("setup_entitlements_mismatch")

    def capture(self, plan):
        """Run the LLDB helper against the copy with a 240 s ceiling (150 s capture, then the passphrase report).

        Raises capture_timeout, capture_process_ended, a cause code from
        CAPTURE_EXIT_STATUS, or capture_failed for any other exit status.
        """
        self.preflight()
        helper = Path(__file__).with_name("lldb_capture.py")
        env = helper_environment(self.lldb_python)
        # The account path goes on stdin so it never shows in the process list.
        db_root = str(plan.config.account_root / "db_storage")
        args = ["/usr/bin/python3", str(helper), "--exe", str(plan.copy_path / "Contents/MacOS/WeChat"),
                "--out", str(plan.directory / "captured.json"), "--owned", str(plan.directory / "owned.json"),
                "--timeout", "150"]
        fd = os.open(plan.directory / "capture.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as log:
            child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=log, stderr=log, env=env,
                                     start_new_session=True)
            try:
                try:
                    with child.stdin:
                        child.stdin.write(db_root.encode() + b"\n")
                except BrokenPipeError:
                    pass  # The helper already ended; its exit status says why.
                code = child.wait(timeout=240)
            except (KeyboardInterrupt, subprocess.TimeoutExpired) as error:
                child.send_signal(signal.SIGINT)
                try: child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait(timeout=5)
                if isinstance(error, KeyboardInterrupt): raise
                raise BridgeError("capture_timeout") from None
        if code != 0:
            raise BridgeError(CAPTURE_EXIT_STATUS.get(code, "capture_failed"))

    def stop_owned(self, plan):
        """Gracefully stop only the process this plan started; False means not confirmed stopped."""
        try:
            return self._stop_owned(plan)
        except (BridgeError, OSError):
            return False

    def _stop_owned(self, plan):
        owned_path = plan.directory / "owned.json"
        if not owned_path.exists():
            # Never disable/reopen while an unidentified temporary process may exist.
            return not self.is_running(plan.copy_path)
        # Signal only a process whose pid, start time and executable match what this plan recorded.
        owned = read_private_json(owned_path)
        expected_exe = str(plan.copy_path / "Contents/MacOS/WeChat")
        if owned.get("executable") != expected_exe: return False
        current = process_identity(owned["pid"])
        if current is None: return True
        if current != owned: return False
        os.kill(owned["pid"], signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = process_identity(owned["pid"])
            if current is None: return True
            if current != owned: return False
            time.sleep(0.1)
        return False

    def disable_copy(self, plan):
        """Rename the trial copy so it cannot launch."""
        if plan.copy_path.exists():
            reject_symlinks(plan.copy_path, "unsafe_state_path")
            # A disabled copy left by an earlier failed delete would block the rename.
            if not self._remove(plan, (DISABLED_NAME,)): return
            plan.copy_path.rename(plan.directory / DISABLED_NAME)

    def remove_copy(self, plan):
        """Delete the trial copy and its disabled form; True when neither remains.

        Call only after stop_owned confirmed the copy is not running. Never
        raises: a False answer keeps the plan unrecovered, so recover retries.
        Only real directories owned by this user, inside the plan directory,
        are deleted, and the delete does not follow symlinks.
        """
        return self._remove(plan, (COPY_NAME, DISABLED_NAME))

    def _remove(self, plan, names):
        try:
            reject_symlinks(plan.directory, "unsafe_state_path")
            for name in names:
                path = plan.directory / name
                try:
                    info = os.lstat(path)
                except FileNotFoundError:
                    continue
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    return False
                shutil.rmtree(path)
            return not any(os.path.lexists(plan.directory / name) for name in names)
        except (BridgeError, OSError):
            return False

    def launch_original(self, app):
        """Start the installed app detached, restoring the pre-setup state."""
        # Exact executable avoids LaunchServices selecting the signed copy.
        subprocess.Popen([str(app / "Contents/MacOS/WeChat")], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
