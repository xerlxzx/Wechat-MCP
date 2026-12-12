"""Small explicit local commands; diagnostics are redacted JSON.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import argparse
import json
import os
import sys
from pathlib import Path
import platform

from .core.config import DEFAULT_STATE, DEFAULT_LIBRARY, create_config, load_config
from .core.errors import BridgeError
from .core.limits import DEFAULT_RECORDS
from .core.next_action import for_error, for_state
from .source import release
from .source.discovery import discover


def doctor(state_dir: Path) -> dict:
    """Redacted environment summary: versions, library availability, whether config exists and any
    setup plan that still needs recovery (its plan ID only)."""
    from .setup.lock import active_plan
    pending, plan_id = active_plan(state_dir)
    result = {"python_version": platform.python_version(), "architecture": platform.machine(),
              "sqlcipher_available": DEFAULT_LIBRARY.is_file(),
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
    from .setup.prepare import setup_validated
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
    from .setup.lock import active_plan
    return active_plan(state_dir)


def with_setup_plan(result: dict, state_dir: Path, plan_id: str | None = None) -> dict:
    """Add setup_plan_id when next_action is run_setup_recover, so the person can run `setup recover`.

    The active marker names the plan; plan_id (the plan a setup command ran) is used when no marker does.
    """
    if result.get("next_action") == "run_setup_recover":
        from .setup.lock import active_plan
        result["setup_plan_id"] = active_plan(state_dir)[1] or plan_id
    return result


def record_schema_baseline(cfg) -> None:
    """After full key coverage on a listed build, open the source once so it records adapter-schemas.json.

    A fresh install that WeChat updates to an unlisted build before the bridge first opens it
    would otherwise have no baseline, and the provisional rule refuses it (no_baseline). The
    normal open path writes the record: it needs every required key (a partial open never
    records). An unlisted build records nothing here. Never raises; the record is optional.
    """
    try:
        from .source.release import SUPPORTED_RELEASES
        build, version = release.read_installed_release(release.INFO_PLIST)
        if not isinstance(build, str) or SUPPORTED_RELEASES.get(build) != version:
            return
        from .adapters.wechat_4_1 import open_adapter
        open_adapter(cfg, build=build).close()
    except Exception:
        pass


def keys_verified_action(cfg) -> str:
    """After verify-keys succeeds: the tools read live at once, so only the environment can still block."""
    try:
        return live_status_action(doctor(cfg.state_dir), key_error=None, source_error=None)
    except Exception:
        return "none"


def moments_key_block(inventory, coverage, state_dir: Path) -> dict:
    """The verify-keys Moments block from the key status of sns.db: available, error, reason and next_action.

    Only this block asks for a capture when sns.db has no working key after the master secret was tried.
    """
    from .adapters.moments import SNS_DB
    status = next((item.status for db, item in zip(inventory.databases, coverage.databases)
                   if db.relative_path == SNS_DB), None)
    if status == "verified":
        return {"available": True, "error": None, "reason": None, "next_action": "none"}
    if status == "busy":
        return {"available": False, "error": "source_busy", "reason": None, "next_action": for_error("source_busy")}
    if status is None:
        reason, action = "not_present", for_error("moments_unavailable", reason="not_present")
    elif status in ("missing_key", "replaced", "key_or_format_mismatch"):
        # Only a capture can add the key now.
        reason, action = ("key_missing" if status == "missing_key" else "unreadable"), error_action("partial_coverage", state_dir)
    elif status == "unsupported":
        reason, action = "unreadable", for_error("unsupported_cipher_version")
    else:
        reason, action = "unreadable", for_error("source_unreadable")
    return {"available": False, "error": "moments_unavailable", "reason": reason, "next_action": action}


def setup_outcome_action(status: str, recovery_status: str, state_dir: Path) -> str:
    """Action for a setup run: recovery trouble first, then the capture status, else run_verify_keys."""
    for code in (recovery_status, status):
        if code not in ("verified", "recovered", "not_needed"):
            return error_action(code, state_dir)
    return "run_verify_keys"


UNVALIDATED_BUILD_WARNING = (
    "WeChat build {build} is not validated for setup. Setup copies WeChat, signs only the copy and starts\n"
    "the copy under LLDB to capture database keys. The copy opens your real account data. The installed\n"
    "app is not changed. Continue only if you are at this Mac, WeChat is closed, and you want to test\n"
    "setup on this build.\n")


def confirm_unvalidated_build(build: str) -> None:
    """The person types the build number on a terminal; raises unvalidated_build_not_confirmed.

    The prompt goes to stderr so stdout stays one JSON result. There is no flag that skips it.
    """
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise BridgeError("unvalidated_build_not_confirmed")
    sys.stderr.write(UNVALIDATED_BUILD_WARNING.format(build=build) + f"Type {build} to continue: ")
    sys.stderr.flush()
    try:
        typed = sys.stdin.readline(64)
    except (OSError, KeyboardInterrupt, UnicodeDecodeError):
        raise BridgeError("unvalidated_build_not_confirmed") from None
    if typed.strip() != build:
        raise BridgeError("unvalidated_build_not_confirmed")


# The v0.2.0 archive commands; each prints command_removed with a one-line hint during v0.3.x.
REMOVED_COMMANDS = {
    "archive-refresh": "Removed in v0.3.0: the tools read WeChat's databases at call time. "
                       "Run `wechat-bridge archive-remove` to delete the old archive copy.",
    "archive-status": "Removed in v0.3.0: use the status tool or `wechat-bridge doctor`.",
    "archive-watch": "Removed in v0.3.0: the tools read WeChat's databases at call time, so nothing needs watching.",
    "search-index": "Removed in v0.3.0: search_messages reads WeChat's own text index.",
}


def build_parser() -> argparse.ArgumentParser:
    """Argument parser; every subcommand carries a one-line help text."""
    parser = argparse.ArgumentParser(prog="wechat-bridge", description="Local bridge to Mac WeChat history; read-only unless sending or the CDN download is turned on.")
    parser.add_argument("--state-dir", type=Path, default=Path(os.environ.get("WECHAT_BRIDGE_STATE_DIR", DEFAULT_STATE)),
                        help="private state directory (default: ~/Library/Application Support/WechatBridge)")
    subs = parser.add_subparsers(dest="command", required=True, metavar="command")
    subs.add_parser("doctor", help="check Python, SQLCipher, the WeChat build and configuration")
    subs.add_parser("discover", help="select the account and create config.json; reads no messages")
    subs.add_parser("inspect-schema", help="validate the required column mappings of the installed build")
    for name in REMOVED_COMMANDS:
        # Old flags still parse, so the command_removed result prints instead of a usage error.
        removed = subs.add_parser(name, help="removed in v0.3.0; prints command_removed")
        if name == "archive-watch":
            removed.add_argument("--debounce-seconds", type=float, help=argparse.SUPPRESS)
            removed.add_argument("--reconcile-seconds", type=float, help=argparse.SUPPRESS)
    subs.add_parser("archive-remove", help="delete the old v0.2.0 archive copy of your history (terminal, typed delete)")
    search = subs.add_parser("search", help="print matching message excerpts")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=DEFAULT_RECORDS)
    sql = subs.add_parser("sql", help="run one read-only SQL statement on a source database; prints raw rows")
    sql.add_argument("query")
    sql.add_argument("--database", help="relative database path, for example message/message_0.db")
    sql.add_argument("--conversation-id", help="run once per message shard of this chat; {msg} names its table")
    sql.add_argument("--raw", action="store_true", help="keep binary values (as hex) and WCDB_CT_ columns")
    serve = subs.add_parser("serve", help="run the MCP server over stdio")
    serve.add_argument("--no-watch", action="store_true", help=argparse.SUPPRESS)  # v0.2.0 flag; accepted and ignored
    serve.add_argument("--enable-send", action="store_true",
                       help="also register the text-only send_message tool once enable-send is on (drives the WeChat app; "
                            "see docs/mcp.md)")
    serve.add_argument("--enable-sql", action="store_true",
                       help="also register the read-only sql tool (raw rows of any source table; see docs/mcp.md)")
    prove = subs.add_parser("prove", help="run the source-acceptance proof (maintainer tool)")
    prove.add_argument("--selection", type=Path, required=True)
    verify = subs.add_parser("verify-keys", help="check saved keys against each database")
    verify.add_argument("--manifest", type=Path)
    reveal = subs.add_parser("reveal", help="open the conversation of a message in WeChat (helper must be on)")
    reveal.add_argument("message_id")
    subs.add_parser("enable-send", help="allow serve --enable-send to register send_message (terminal, typed phrase)")
    subs.add_parser("disable-send", help="stop send_message, also in a running server; needs no confirmation")
    subs.add_parser("enable-cdn-download", help="DANGER: turn on the untested CDN download (terminal, typed phrase)")
    subs.add_parser("disable-cdn-download", help="turn off the CDN download; needs no confirmation")
    cdn = subs.add_parser("cdn-download", help="DANGER: download one missing original from the CDN (untested)")
    cdn.add_argument("attachment_id")
    cdn.add_argument("--output", type=Path, help="existing folder for the new file (default: the state folder)")
    automation = subs.add_parser("ui-automation", help="turn the optional WeChat-opening helper on or off, or probe it")
    automation.add_argument("state", choices=("on", "off", "status", "probe"))
    automation.add_argument("--mode", choices=("background", "focus", "offspace"), default="background")
    automation.add_argument("--offspace", action="store_true", help="probe: read the off-Space window shapes")
    automation.add_argument("--chat", action="store_true", help="probe: count the message rows and controls of chat windows")
    fetch = subs.add_parser("fetch", help="download one missing original file through WeChat (helper on, offspace mode; untested)")
    fetch.add_argument("attachment_id")
    fetch.add_argument("--dry-run", action="store_true",
                       help="find the download control in an open chat window and press nothing")
    send = subs.add_parser("send-message", help="send one text message through WeChat; text on stdin; a person types the "
                                               "recipient name and confirms at the terminal")
    send.add_argument("--conversation-id", required=True)
    send.add_argument("--enable-send", action="store_true", help="required: the same switch as serve --enable-send")
    unblock = subs.add_parser("send-unblock", help="allow sends to a chat again after an unconfirmed send; a person confirms")
    unblock.add_argument("--conversation-id", required=True)
    setup = subs.add_parser("setup", help="one-time key capture and its recovery")
    setup_subs = setup.add_subparsers(dest="setup_command", required=True, metavar="step")
    setup_prepare = setup_subs.add_parser("prepare", help="write a one-hour setup plan; touches no app")
    setup_run = setup_subs.add_parser("run", help="capture and verify keys with the plan (needs consent)")
    setup_run.add_argument("--plan-id", required=True)
    for step in (setup_prepare, setup_run):
        step.add_argument("--allow-unvalidated-build", metavar="BUILD",
                          help="owner only: run setup once on this unvalidated WeChat 4.x build (see docs/setup.md)")
    setup_subs.add_parser("recover", help="restore WeChat after an interrupted plan").add_argument("--plan-id", required=True)
    return parser


EXIT_UNCONFIRMED = 3   # send-message: the press may or may not have sent; never resend


def read_message_text(stream) -> str:
    """At most MAX_TEXT_CHARACTERS of UTF-8 from stdin, trailing newlines removed; raises invalid_text."""
    from .send.sender import MAX_TEXT_CHARACTERS
    limit = MAX_TEXT_CHARACTERS * 4 + 2
    data = stream.read(limit + 1)
    if not isinstance(data, bytes) or len(data) > limit:
        raise BridgeError("invalid_text")
    try:
        return data.decode("utf-8").rstrip("\n")
    except UnicodeDecodeError:
        raise BridgeError("invalid_text") from None


def send_message_command(args, *, terminal=None, driver=None, stdin=None) -> dict:
    """send-message: the switch, a person at the terminal, then the same Sender the MCP tool uses.

    The person types the recipient name at the terminal; it is never an argument, so it stays out of the process list.
    """
    if not args.enable_send:
        raise BridgeError("send_disabled")
    from .send.terminal import Terminal
    with terminal or Terminal() as tty:
        text = read_message_text(stdin or sys.stdin.buffer)
        cfg = load_config(args.state_dir)
        if driver is None:
            from .send.macos import MacDriver
            driver = MacDriver(cfg)
            driver.prepare()   # build the helper before the person confirms and before the send lock
        recipient_name = tty.ask_recipient()
        from .send.sender import build_sender
        return build_sender(cfg, driver, confirm=tty.confirm_send).send(args.conversation_id, recipient_name, text)


def send_unblock_command(args, *, terminal=None, resolve=None) -> dict:
    """send-unblock: a person at the terminal lifts the block an unconfirmed send left on one conversation."""
    from .send.log import SendLog, send_directory, send_lock
    from .send.sender import CONVERSATION_ID
    from .send.terminal import Terminal
    if not CONVERSATION_ID.fullmatch(args.conversation_id):
        raise BridgeError("invalid_id")
    with terminal or Terminal() as tty:
        cfg = load_config(args.state_dir)
        log = SendLog(send_directory(cfg), b"")
        if args.conversation_id not in log.blocks():
            return {"status": "not_blocked", "conversation_id": args.conversation_id}
        try:
            if resolve is None:
                from .send.recipient import resolve_recipient as resolve
            name = resolve(cfg, args.conversation_id).display_name
        except BridgeError:
            name = None
        if not tty.confirm_unblock(args.conversation_id, name):
            raise BridgeError("send_cancelled")
        with send_lock(send_directory(cfg)):
            if not log.unblock(args.conversation_id):
                return {"status": "not_blocked", "conversation_id": args.conversation_id}
            log.unblocked(args.conversation_id)
        return {"status": "unblocked", "conversation_id": args.conversation_id}


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code: 0 ok, 2 blocked or error, 1 failed proof, 3 send unconfirmed,
    130 interrupted.

    Errors print a code and its next_action only; `serve` writes them to stderr so stdout stays
    protocol-only. Without a usable config.json, `serve` still starts and reports the blocking code.
    """
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            result = doctor(args.state_dir)
            result["next_action"] = doctor_action(result, args.state_dir)
        elif args.command == "serve":
            from .mcp.server import serve
            try:
                config = load_config(args.state_dir)
            except BridgeError:
                config = None  # Degraded: every tool reports the blocking code until setup completes.
            serve(config, state_dir=args.state_dir, enable_send=args.enable_send, enable_sql=args.enable_sql)
            return 0
        elif args.command == "send-message":
            result = send_message_command(args)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["state"] == "sent" else EXIT_UNCONFIRMED
        elif args.command == "send-unblock":
            result = send_unblock_command(args)
        elif args.command in REMOVED_COMMANDS:
            print(json.dumps({"error": "command_removed", "next_action": for_error("command_removed"),
                              "hint": REMOVED_COMMANDS[args.command]}))
            return 2
        elif args.command == "archive-remove":
            from .legacy_archive import remove_legacy_archive
            result = remove_legacy_archive(args.state_dir)
            if result["status"] == "partly_removed":
                print(json.dumps(result | {"next_action": "stop_and_report"}))
                return 2
        elif args.command == "search":
            from .core.budget import repeat_while_building
            from .search.live import LiveRepository
            repository = LiveRepository(load_config(args.state_dir))
            result = repeat_while_building(lambda: repository.search_messages(args.query, limit=args.limit))
        elif args.command == "sql":
            from .core.budget import repeat_while_building
            from .search.live import LiveRepository
            repository = LiveRepository(load_config(args.state_dir))
            result = repeat_while_building(lambda: repository.sql(args.query, database=args.database,
                                                                  conversation_id=args.conversation_id, raw=args.raw))
        elif args.command == "inspect-schema":
            from .adapters.wechat_4_1 import open_adapter
            adapter = open_adapter(load_config(args.state_dir))
            try:
                result = adapter.public_dict()
            finally:
                adapter.close()
        elif args.command == "prove":
            from .proof import load_selection, run_proof
            report = run_proof(load_config(args.state_dir), load_selection(args.selection))
            print(json.dumps(report.public_dict()))
            return {"passed": 0, "blocked": 2, "failed": 1}[report.status]
        elif args.command == "setup":
            from .setup.prepare import prepare_setup, load_setup
            cfg = load_config(args.state_dir)
            # The owner's override for one setup on an unvalidated build; passed on only when given.
            unvalidated = getattr(args, "allow_unvalidated_build", None)
            override = {} if unvalidated is None else {"unvalidated_build": unvalidated}
            if args.setup_command == "prepare":
                result = prepare_setup(cfg, discover(cfg), **override).public_dict()
                result["next_action"] = "ask_user_consent_for_setup"  # Never a command that runs capture.
            else:
                plan = load_setup(cfg, args.plan_id)
                if args.setup_command == "run":
                    from .setup.capture import run_capture
                    if unvalidated is not None:
                        if unvalidated != plan.unvalidated_build:
                            raise BridgeError("unvalidated_build_mismatch")
                        confirm_unvalidated_build(unvalidated)
                    outcome = run_capture(plan, **override)
                    if outcome.status == "verified":
                        record_schema_baseline(cfg)
                    result = {"status": outcome.status, "recovery_status": outcome.recovery_status,
                              "key_copies_removed": outcome.key_copies_removed}
                    result["next_action"] = setup_outcome_action(outcome.status, outcome.recovery_status, args.state_dir)
                else:
                    from .setup.recovery import recover_setup
                    outcome = recover_setup(plan)
                    result = {"status": outcome.status, "key_copies_removed": outcome.key_copies_removed}
                    result["next_action"] = (doctor_action(doctor(args.state_dir), args.state_dir)
                                             if outcome.status == "recovered"
                                             else setup_outcome_action(outcome.status, "recovered", args.state_dir))
                print(json.dumps(with_setup_plan(result, args.state_dir, plan.plan_id)))
                return 0 if result["status"] in ("verified", "recovered") and result.get("recovery_status", "recovered") == "recovered" else 2
        elif args.command == "ui-automation":
            from .ui_automation import confirm_ui_automation, probe, set_ui_automation, ui_automation_status
            cfg = load_config(args.state_dir)
            if args.state == "probe":
                result = {"probe": probe(cfg, offspace=args.offspace, chat=args.chat)}
            elif args.state == "status":
                result = {"ui_automation": ui_automation_status(cfg)}
            else:
                if args.state == "on":
                    confirm_ui_automation(args.mode)
                result = set_ui_automation(cfg, args.state == "on", args.mode)
        elif args.command in ("enable-send", "disable-send"):
            from .core.switches import disable_send, enable_send
            result = enable_send(args.state_dir) if args.command == "enable-send" else disable_send(args.state_dir)
        elif args.command in ("enable-cdn-download", "disable-cdn-download", "cdn-download"):
            from .attachments import cdn
            cfg = load_config(args.state_dir)
            if args.command == "enable-cdn-download":
                result = cdn.enable_cdn_download(cfg)
            elif args.command == "disable-cdn-download":
                result = cdn.disable_cdn_download(cfg)
            else:
                try:
                    from .core.budget import repeat_while_building
                    from .mcp.service import ToolService
                    service = ToolService(cfg)
                    # index_building comes only from the read, before any download starts.
                    result = repeat_while_building(
                        lambda: service.cdn_download(args.attachment_id, output_dir=args.output), own_budget=False)
                except BridgeError as error:
                    action = error_action(error.code, args.state_dir, args.command, reason=error.reason)
                    print(json.dumps(error.public_dict() | {"next_action": action, "warning": cdn.WARNING}))
                    return 2
        elif args.command == "reveal":
            from .ui_automation import reveal
            result = reveal(load_config(args.state_dir), args.message_id)
        elif args.command == "fetch":
            from .ax_fetch import fetch
            result = fetch(load_config(args.state_dir), args.attachment_id, dry_run=args.dry_run)
        elif args.command == "verify-keys":
            from .source.keys import (DERIVABLE_STATUSES, load_manifest, load_master_secrets,
                                      publish_verified_manifest, verify_keys, verify_with_master_secrets)
            cfg = load_config(args.state_dir)
            manifest_path = args.manifest or cfg.state_dir / "keys.json"
            if not manifest_path.exists():
                raise BridgeError("setup_required")
            manifest = load_manifest(manifest_path)
            inventory = discover(cfg)
            coverage = verify_keys(inventory, manifest, cfg)
            if any(status in DERIVABLE_STATUSES for status in coverage.statuses()):
                # A stored master secret derives keys for new salts; the MCP server never loads it.
                manifest, coverage = verify_with_master_secrets(inventory, manifest, coverage,
                                                                load_master_secrets(cfg), cfg)
            publish_verified_manifest(manifest, coverage, cfg)
            if coverage.ready:
                record_schema_baseline(cfg)
            result = coverage.public_dict()
            result["next_action"] = (keys_verified_action(cfg) if coverage.ready
                                     else error_action("partial_coverage", args.state_dir))
            from .adapters.wechat_4_1 import TEXT_INDEX_DB
            from .source.discovery import MESSAGE_SHARD
            if result["next_action"] == "none" and any(
                    (db.relative_path == TEXT_INDEX_DB or MESSAGE_SHARD.fullmatch(db.relative_path))
                    and item.status in ("missing_key", "key_or_format_mismatch")
                    for db, item in zip(inventory.databases, coverage.databases)):
                # The master secret could not add a key the tools need (the text index or a shard): only a capture can.
                result["next_action"] = error_action("partial_coverage", args.state_dir)
            # Moments are optional: sns.db never changes the top-level next_action, only its own block.
            result["moments"] = moments_key_block(inventory, coverage, args.state_dir)
            print(json.dumps(with_setup_plan(result, args.state_dir)))
            return 0 if coverage.ready else 2
        else:
            result = discover(create_config(args.state_dir)).public_dict()
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except BridgeError as error:
        try:
            action = error_action(error.code, args.state_dir, args.command, reason=error.reason)
        except Exception:
            action = for_error(error.code)
        try:
            output = with_setup_plan(error.public_dict() | {"next_action": action}, args.state_dir)
        except Exception:
            output = error.public_dict() | {"next_action": action}
        print(json.dumps(output), file=sys.stderr if args.command == 'serve' else sys.stdout)
        return 2
    except KeyboardInterrupt:
        output = {"error": "operation_cancelled", "next_action": for_error("operation_cancelled")}
        try:
            # An interrupted setup command can leave a plan that still needs recovery: name it.
            if setup_plan_pending(args.state_dir)[0]:
                output = with_setup_plan(output | {"next_action": "run_setup_recover"}, args.state_dir)
        except Exception:
            pass
        print(json.dumps(output), file=sys.stderr if args.command == 'serve' else sys.stdout)
        return 130
    except Exception:
        print(json.dumps({"error": "internal_error", "next_action": for_error("internal_error")}),
              file=sys.stderr if args.command == 'serve' else sys.stdout)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
