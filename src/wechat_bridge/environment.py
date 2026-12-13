"""The environment report and the next-action helpers that the CLI and the MCP tools share.

Moved out of cli.py so that mcp/ does not import the CLI. Imports core, source and setup only.
"""
import platform
from pathlib import Path

from .core.config import DEFAULT_LIBRARY, load_config
from .core.errors import BridgeError
from .core.next_action import for_error, for_state
from .setup.lock import active_plan
from .setup.prepare import setup_validated
from .source import release


def configured_library(state_dir: Path) -> Path:
    """The SQLCipher library the bridge opens: the one config.json names, else the default."""
    if (state_dir / "config.json").is_file():
        try:
            return load_config(state_dir).sqlcipher_library
        except BridgeError:
            pass
    return DEFAULT_LIBRARY


def doctor(state_dir: Path) -> dict:
    """Redacted environment summary: versions, library availability, whether config exists and any
    setup plan that still needs recovery (its plan ID only)."""
    pending, plan_id = active_plan(state_dir)
    result = {"python_version": platform.python_version(), "architecture": platform.machine(),
              "sqlcipher_available": configured_library(state_dir).is_file(),
              "configured": (state_dir / "config.json").is_file(),
              "setup_recovery_required": pending, "setup_plan_id": plan_id}
    try:
        # Read at call time so the module attribute stays the one place that names the path.
        build, version = release.read_installed_release(release.INFO_PLIST)
    except BridgeError:
        # source_version_unavailable: missing, unreadable or malformed reads as WeChat missing.
        result["wechat_version"] = None
    else:
        result["wechat_version"] = version
        result["wechat_build"] = build
    # Known before any install or capture work: whether `setup run` accepts this build.
    result["setup_supported"] = setup_allowed(result)
    if result["setup_supported"] is False:
        result["setup_support_note"] = SETUP_UNSUPPORTED_NOTE
    return result


# A fixed sentence for the person. It names no command: testing setup on a new build is a manual step.
SETUP_UNSUPPORTED_NOTE = ("Key capture (setup) is not validated on this WeChat build. Saved keys keep working. "
                          "A first setup waits for a project update; docs/setup.md describes how to test a new build.")


def setup_allowed(environment: dict) -> bool | None:
    """Whether the installed WeChat build is validated for key capture; None when WeChat is missing."""
    build = environment.get("wechat_build")
    if not isinstance(build, str):
        return None
    return setup_validated(build, environment.get("wechat_version"))


def _requirements_met(environment: dict) -> bool:
    return bool(environment.get("sqlcipher_available")) and environment.get("wechat_version") is not None


def saved_key_error(state_dir: Path) -> str | None:
    """setup_required when keys.json does not exist; a stat only, the file is never opened."""
    return None if (state_dir / "keys.json").is_file() else "setup_required"


def doctor_action(environment: dict, state_dir: Path) -> str:
    """Next step from the environment alone; with nothing missing it is run_verify_keys."""
    action = for_state(requirements_met=_requirements_met(environment), configured=environment["configured"],
                       key_error=saved_key_error(state_dir), setup_allowed=setup_allowed(environment),
                       setup_active=bool(environment.get("setup_recovery_required")))
    return "run_verify_keys" if action == "none" else action


def live_status_action(environment: dict, *, key_error: str | None, source_error: str | None) -> str:
    """Next step for the status tool: requirements, keys, then the source open."""
    return for_state(requirements_met=_requirements_met(environment), configured=True, key_error=key_error,
                     setup_allowed=setup_allowed(environment), source_error=source_error,
                     setup_active=bool(environment.get("setup_recovery_required")))


def error_action(code: str, state_dir: Path, command: str | None = None, reason: str | None = None) -> str:
    """Action for an error code and its reason; setup is never suggested on a build that setup refuses,
    nor while an earlier plan waits for recovery."""
    action = for_error(code, reason=reason)
    if action == "ask_user_consent_for_setup":
        environment = doctor(state_dir)
        if environment.get("setup_recovery_required"):
            return "run_setup_recover"
        action = for_error(code, reason=reason, setup_allowed=setup_allowed(environment))
    if command == "discover" and action == "run_discover":
        return "stop_and_report"  # discover itself could not create or read config.json.
    return action


def setup_plan_pending(state_dir: Path) -> tuple[bool, str | None]:
    """(True, plan ID or None) while a setup plan waits for recovery; never raises."""
    return active_plan(state_dir)
