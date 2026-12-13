# First-time key setup

Setup captures WeChat's per-database SQLCipher keys once and saves them in the
private state directory. Every ordinary read afterwards uses the saved keys.

Supported environment: macOS on Apple silicon (arm64). The version rule:

- Setup runs only on WeChat 4.1.15 builds 270102 and 270135
  (`SETUP_VALIDATED_BUILDS` in `src/wechat_bridge/setup/prepare.py`).
  `setup prepare` and `setup run` refuse every other build with
  `setup_build_unvalidated`. The owner can test setup once on another 4.x
  build with an override (see
  [Testing setup on an unvalidated build](#testing-setup-on-an-unvalidated-build)).
  Agents never use it.
- WeChat 4.2.0 build 270348 works only with keys saved under 4.1.15 before
  the update.
- Any other 4.x build runs provisionally while its schema matches the schema
  recorded by the last successful open (see
  [Provisional builds](compatibility.md#provisional-builds)). Otherwise it is
  refused with `unsupported_build`.
- A new install on any build other than 270102 or 270135 must stop. It has no
  keys and no recorded schema, and setup refuses the build.

The number of required databases is four fixed databases plus one per message
shard, so it differs between accounts (see [compatibility.md](compatibility.md)).

## Rules for an AI agent running this procedure

1. Run `setup run` only after the person you are helping confirms, in their own
   words, that they understand it launches a temporary signed copy of WeChat
   and that they have quit WeChat.
2. Never quit, kill or relaunch WeChat yourself. Ask the person to quit it.
   Do not use `kill`, `pkill`, `killall` or `sudo`. Setup never needs any of them.
3. If the person cannot or will not quit WeChat, stop and report. Setup has no
   other path.
4. Do not run setup again while `verify-keys` passes (exit 0, `"ready": true`).
5. Never print, copy or commit `keys.json`, `master_secrets.json`,
   `identity.json` or capture logs.
6. Never delete or overwrite `keys.json` to retry setup.
7. Follow `next_action` in the output. `ask_user_consent_for_setup` means
   rule 1 applies: ask first. No `next_action` runs setup by itself. The words
   are listed in [mcp.md](mcp.md#next-action).
8. Claude Code: run `setup run` with a Bash timeout of 600000 ms. Do not start
   it again while it runs. A second `setup run` returns `setup_busy`.
9. Codex: the steps that need the network (`git clone`, `brew install`,
   `uv sync`) or write outside the workspace (the project folder, the state
   directory, Homebrew, `lldb` during setup) run only after the person
   approves them outside the sandbox. Request the approval; do not change the
   sandbox settings.

## When to run setup

| Situation | Action |
| --- | --- |
| `wechat-bridge verify-keys` exits 0 with `"ready": true` | Do not run setup. Go to [After setup](#after-setup). |
| `setup_required` (no `keys.json`) | Run setup, but only on WeChat 4.1.15 build 270102 or 270135. Setup refuses every other build. |
| `key_coverage_incomplete` or `verify-keys` exits 2 | Run `verify-keys` once more. If a required database still has no verified key (WeChat created a new message shard, for example), run setup on 4.1.15 build 270102 or 270135. On any other build, do not run setup. The tools return this code until a project update validates setup on that build. |
| `unsupported_build` | Do not run setup. The installed build is not supported yet. Setup cannot fix this. |
| WeChat 4.2.0 build 270348, or any build other than 4.1.15 build 270102 or 270135 | Do not run setup. Setup refuses it with `setup_build_unvalidated`, also when `setup_required` or `key_coverage_incomplete` appears. |

Run `doctor` first. It prints `setup_supported`: `true` when setup accepts the
installed build, `false` when it refuses it, and `null` when WeChat is not
installed. With `false` it adds `setup_support_note`. When no `keys.json`
exists and `setup_supported` is `false`, `doctor` gives `next_action`
`wait_for_project_update` before it asks for `discover`, so nobody does the
later steps for nothing. Saved keys keep the normal order, because the tools
can still read with them.

## Prerequisites

| Requirement | Check |
| --- | --- |
| Apple silicon Mac, macOS, not running as root | `uname -m` prints `arm64` |
| WeChat 4.1.15 build 270102 or 270135 at `/Applications/WeChat.app`, signed in on this Mac | `uv run wechat-bridge doctor` shows `wechat_version`, `wechat_build` and `"setup_supported": true` |
| Apple Command Line Tools (provide `/usr/bin/lldb` and a `/usr/bin/python3` that imports `lldb`) | `xcode-select -p` prints a path; install with `xcode-select --install` |
| SQLCipher native library (Homebrew `sqlcipher`, or built with `scripts/build_sqlcipher.py`) | `doctor` shows `"sqlcipher_available": true` |
| Project environment | `uv sync --locked` (installs Python 3.14 if missing; `requires-python` is `>=3.14,<3.15`) |
| A phone nearby | The temporary WeChat window may ask for login confirmation on the phone |

## Procedure

Run every command from the repository root.

1. Install and check the environment.

   ```sh
   uv sync --locked
   uv run wechat-bridge doctor
   ```

   `doctor` prints one JSON object with `python_version`, `architecture`,
   `sqlcipher_available`, `configured`, `setup_recovery_required`,
   `setup_plan_id`, `wechat_version`, `wechat_build` and `setup_supported`
   (plus `setup_support_note` when it is `false`). Continue only when
   `sqlcipher_available` is `true`, `setup_supported` is `true`,
   `wechat_version` is `4.1.15` and `wechat_build` is `270102` or `270135`. On `4.2.0` build
   `270348`, do not run setup: that build works only with keys saved before
   the update. `setup prepare` and `setup run` refuse every build except
   4.1.15 builds 270102 and 270135 with `setup_build_unvalidated`, before
   they copy or launch anything.

2. Discover the account and create the configuration.

   ```sh
   uv run wechat-bridge discover
   ```

   This is the command that writes `config.json` (and `inventory.json`) in the
   state directory. Every later command fails with `invalid_private_state`
   until it has run. It prints counts only: `database_count`, `required_count`,
   `wal_count`, `replaced_count` and `issues`. If `issues` contains
   `required_source_missing`, WeChat has not created its databases for this
   account yet. Stop and report.
   `account_selection_required` means more than one account directory exists,
   and `source_not_found` means none does. Stop and report both.

3. Check whether setup is needed.

   ```sh
   uv run wechat-bridge verify-keys
   ```

   With no `keys.json` it prints
   `{"error": "setup_required", "next_action": "ask_user_consent_for_setup"}`
   and exits 2. On a build that setup refuses, `next_action` is
   `wait_for_project_update`: stop and report.
   If it prints `"ready": true` and exits 0, stop here and go to
   [After setup](#after-setup).

4. Prepare a plan. This changes nothing on the Mac apart from writing the
   plan under `<state-dir>/setup/<plan-id>/`.

   ```sh
   uv run wechat-bridge setup prepare
   ```

   It prints one JSON object. Save its `plan_id`; the plan expires after one
   hour (`expires_at` is a Unix timestamp):

   ```json
   {"plan_id": "<uuid>", "status": "prepared", "expires_at": 1760000000.0,
    "requires_normal_client_exit": true, "may_require_phone_confirmation": true,
    "modifies_installed_application": false, "capture_timeout_seconds": 150,
    "restore_original": true, "unvalidated_build": null}
   ```

   `restore_original` is `true` when WeChat was running during
   `setup prepare`. Setup then reopens the original app when it finishes.
   `unvalidated_build` is `null` unless the maintainer used the override.

5. Stop and get confirmation. Tell the person what happens next (see
   [What `setup run` does](#what-setup-run-does)), and ask them to quit WeChat
   (Cmd+Q, or WeChat menu, Quit). Tell them the risks in
   [Setup risk](privacy.md#setup-risk): the copy is a
   full WeChat client on their real account data, it may conflict with
   WeChat's terms of service, Tencent could restrict the account, getting
   around technical protections may be restricted by law, and they should copy
   the WeChat data folder first if they care about it. Also tell them that setup saves a master
   secret in `master_secrets.json` (mode 0600). The secret also opens
   databases that WeChat creates later. Deleting that file stops this, and
   `keys.json` keeps working. Do not continue until they confirm.

6. Confirm WeChat is closed.

   ```sh
   pgrep -x WeChat; echo "exit=$?"
   ```

   `exit=1` with no PID printed means closed. If a PID prints, WeChat is
   still running (check the menu bar and the Dock for a hidden window). Ask the
   person to quit it again. If they cannot, stop and report. Do not kill the
   process. `setup run` repeats this check and refuses to start with
   `client_exit_required` while any `WeChat` process exists.

7. Run the capture.

   ```sh
   uv run wechat-bridge setup run --plan-id <plan_id>
   ```

   Capture runs for up to 150 seconds. With copying, signing and clean-up the
   whole command can take several minutes. A WeChat window opens; if it asks for
   confirmation, tell the person to confirm on their phone or press Enter
   Weixin. It prints
   `{"status": ..., "recovery_status": ..., "key_copies_removed": ...}` and
   exits 0 only for `verified` with `recovered`.

8. Verify the result.

   ```sh
   uv run wechat-bridge verify-keys
   ```

   It prints one JSON object and exits 0 only when `ready` is `true`:

   ```json
   {"ready": true, "discovered_count": 12, "required_count": 5,
    "verified_count": 12, "verification_scope": "schema_read",
    "full_page_integrity_checked": false,
    "databases": [{"database_id": "<id>", "required": true, "status": "verified"}],
    "issues": []}
   ```

   `ready` depends on required databases only. Each `status` is `verified`,
   `missing_key`, `replaced`, `key_or_format_mismatch`, `unsupported` or
   `unreadable`. The counts above are an example; yours differ.

   When `ready` is `true` on a listed build, `verify-keys` (and a `verified`
   `setup run`) also records the schema baseline (`adapter-schemas.json`). If
   WeChat then updates to an unlisted build before the first tool call, the
   provisional check compares against this record instead of refusing with
   `no_baseline`. A partial key set or an unlisted build records nothing.

## What `setup run` does

1. Verifies the plan is unexpired, the installed signature is unchanged, the
   database identities still match, and WeChat is not running.
2. Copies `/Applications/WeChat.app` into the plan directory as
   `WeChat-trial.app` and signs that copy ad hoc. The new signature keeps the
   entitlements of the copied app. Without them macOS denies the copy access
   to the WeChat container, and the copy exits at launch. Setup reads the
   copy's entitlements before and after signing and stops with
   `setup_entitlements_mismatch` if they differ. The hardened runtime flags
   are not kept, so LLDB can start the copy.
3. Launches only the copy, under Apple LLDB. Capture runs for up to 150 seconds, and the
   step has a ceiling of 240 seconds that also covers the passphrase report. The copy
   uses the same account data as the original; it is not an isolated sandbox.
4. Accepts captured material only when it authenticates a page of a selected
   database, then verifies each candidate with the native read-only SQLCipher
   reader. It publishes only verified keys and merges them into any existing
   `keys.json`.
5. Stores the master secret when the helper found one (see
   [Master secret](#master-secret)).
6. Closes the copy it started, renames it to `WeChat.disabled`, deletes it,
   verifies the installed signature, and reopens the original app if
   `restore_original` was `true`. Recovery deletes the copy after every
   outcome, because the copy can run under a debugger and opens the account
   data. It never deletes a copy that may still be running.
7. Deletes the key copies (see
   [Key copies and cleanup](#key-copies-and-cleanup)).

Setup never re-signs the installed bundle, changes SIP, uses sudo, stores an
administrator password, sends messages or drives the UI. Candidate keys, the
journal, the process identity and capture logs stay under the private state
directory with mode 0600.

The plan's concrete commands are:

- `codesign --verify --deep --strict /Applications/WeChat.app`, then
  `codesign -dvvv` for the signature fingerprint.
- `ditto /Applications/WeChat.app <plan-directory>/WeChat-trial.app`.
- `codesign -d --entitlements - --xml <plan-directory>/WeChat-trial.app` to
  read the copy's entitlements.
- `codesign --force --deep --sign - --preserve-metadata=entitlements <plan-directory>/WeChat-trial.app`,
  then signature verification of the copy and a second read of its
  entitlements.
- `/usr/bin/python3 <checkout>/src/wechat_bridge/setup/lldb_capture.py --exe <copy>/Contents/MacOS/WeChat --out <plan-directory>/captured.json --owned <plan-directory>/owned.json --timeout 150`,
  with `<account>/db_storage` on stdin. The helper gets a minimal
  environment: `HOME`, `USER`, `LOGNAME`, `TMPDIR`, `LANG`, `LC_*`,
  `__CF_USER_TEXT_ENCODING` and `DEVELOPER_DIR` from the caller, a fixed
  `PATH`, and `PYTHONPATH` from `/usr/bin/lldb -P`.

The helper prints only capture counts and status. No key and no account path
appears in command arguments.

The helper's last `capture_finished` event also reports these fields, for
diagnosis only:

- `matched_salt_calls_256000` and `matched_salt_calls_2`: matched PBKDF calls
  by round count.
- `passphrase_candidates`: one entry for each distinct 256000-round input,
  with its call count and `databases_verified`, the number of databases it
  opens. `fp` names an entry. It is 16 hex characters of an HMAC under a
  random key that lives only for that run, so it cannot be reversed or
  compared across runs. A passphrase that several databases share shows as
  one entry with `databases_verified` above 1.
- `passphrase_candidates_error`: `true` when that report failed.
- `master_secrets_handed_over`: how many inputs the helper gave to setup.

No secret or key appears in the log.

### Master secret

SQLCipher can derive each database key from a passphrase and the database's
own salt (PBKDF2-SHA512, 256000 rounds). If WeChat uses one passphrase for
several databases, one input opens all of them. When one input opens at least
two databases, the helper adds it to `captured.json` (mode 0600, like the raw
keys). The helper skips this step when the `setup run` that started it has
ended. This project has not yet confirmed the handover with a real capture.

Setup takes the input out of that file before anything else. It checks that
the input opens at least two real databases, and saves it in
`master_secrets.json` beside `keys.json`. The file has mode 0600, is written
atomically and holds one secret for each account. A secret that opens only one
database is dropped. Setup always saves a confirmed secret.

No command prints, logs, exports or returns the secret. Only the CLI reads it.
The MCP server never reads it.

`verify-keys` uses the secret when a database has no working key: a new shard,
a new database, or a database that WeChat rebuilt with a new salt. It derives
the key from the secret and that database's salt, and saves the key only if
it opens the database. It never removes a key from `keys.json`. After WeChat
rebuilds a database, run `verify-keys` once so `serve` can read it again. If
WeChat changes the passphrase, derivation fails, the database stays
unverified, and a new capture is needed. Captures made by older versions
saved only the derived keys and no secret.

The secret also opens databases that WeChat creates later. Protect
`master_secrets.json` like `keys.json`, and keep the state directory out of
backups. To stop key derivation, delete `master_secrets.json`. `keys.json`
and every saved key stay as they are. If `verify-keys` reports
`invalid_master_secrets`, the file failed validation: delete it, then run
`verify-keys` again. The next setup run saves a new secret.

### Key copies and cleanup

Capture writes `<plan-directory>/captured.json` (raw keys). A helper that
stops while it writes can leave `<plan-directory>/captured.new`. Versions
before 0.3.2 also wrote `<plan-directory>/candidates.json`; recovery still
deletes it. Ordinary reads use only
`keys.json` in the state root. Every verified key is already there, and an
unverified candidate opens nothing.

Recovery runs at the end of every `setup run` and on each `setup recover`.
First it takes any master secret out of `captured.json`, also when the journal
cannot be read. A `setup run` that was killed can leave a secret behind, and
the next `setup recover` removes it. Then recovery deletes the three key
copies, whatever the capture status. It does this also when the plan stays
unrecovered or a recovery step fails.

Both commands print `key_copies_removed`. It is `true` only if all three key
copies are gone afterward. It is `false` when a file is a symlink, is not a
regular file or belongs to another user, or when deletion failed. A deletion
failure does not fail or roll back setup. A repeat `setup recover` is safe and
tries again.

Recovery also deletes the app copy (`WeChat-trial.app` or `WeChat.disabled`).
Setup removes nothing else. `keys.json`, `master_secrets.json`,
`identity.json` and the other plan files stay in place. Exclude the state
directory from backups. Setups that older versions ran may still have key
copies. Run `setup recover` for that plan to delete them. The
[historical v0.1.1 security review](security-review.md) lists this as finding H-1.

## Failure codes and actions

Codes print as `{"error": "<code>", "next_action": "<action>"}` (exit 2) when
a check fails before capture starts. Once `setup run` has started copying, a
failure appears as a `status` value instead, and recovery then runs
automatically. Both forms exit 2.

| Code | Where | Action |
| --- | --- | --- |
| `invalid_private_state` | any command | `config.json` is missing or unreadable. Run `discover` (step 2). |
| `inventory_missing`, `invalid_inventory` | any command that reads the source | `inventory.json` is missing while `keys.json`, `master_secrets.json` or `identity.json` exists, or it is damaged. The bridge never makes a new one, because new IDs would leave every saved key unused. Stop and report. Do not delete `keys.json`. |
| `setup_prerequisites_missing` | `setup prepare` | The Mac is not arm64 or is running as root. Stop and report. |
| `setup_build_unvalidated` | `setup prepare`, `setup run` | The installed WeChat is not 4.1.15 build 270102 or 270135. Setup capture is not validated on this build, so nothing was copied or launched. Existing keys stay. Do not retry and do not downgrade. Wait for a project update. |
| `source_version_unavailable` | `setup prepare`, `setup run` | Setup could not read the build from `/Applications/WeChat.app/Contents/Info.plist`. Check that WeChat is installed there, then run `doctor`. If it repeats, stop and report. |
| `setup_command_failed` | `setup prepare` (error), `setup run` (status) | An Apple tool failed: `/usr/bin/lldb`, `/usr/bin/python3` with `lldb`, or `codesign` on the installed app. Most often the Command Line Tools are missing. Run `xcode-select --install`, then retry from step 4. |
| `unvalidated_build_mismatch` | `setup prepare`, `setup run` | The `--allow-unvalidated-build` value is not the installed build, the installed version is not 4.x.y, or `setup run` did not repeat the value that `setup prepare` used. Nothing was copied. Check `doctor`, then prepare again with the right value. |
| `unvalidated_build_not_confirmed` | `setup run` | The override needs the build number typed on a terminal. It was not typed, was wrong, or no terminal was attached. Nothing was copied. Only the owner can run this step. |
| `invalid_setup_plan` | `setup run`, `setup recover` | The plan id is malformed, missing, or for another app path. Use the exact `plan_id` that `setup prepare` printed, or run `setup prepare` again. |
| `setup_plan_stale` | `setup run` | The plan expired (one hour), WeChat updated, or the databases changed. Run `setup prepare` again (step 4). |
| `client_exit_required` | `setup run` (error or status) | WeChat is running. Ask the person to quit it, repeat step 6, rerun `setup run`. |
| `process_inspection_unknown` | `setup run` | The process check failed. Retry. If it repeats, stop and report. |
| `setup_busy` | `setup run`, `setup recover` | Another setup or recovery process holds the lock. Wait for it to finish. |
| `setup_recovery_required` | `setup run` | An earlier plan is unrecovered. Run `setup recover --plan-id <setup_plan_id>` first; the output names the plan in `setup_plan_id`. |
| `setup_copy_exists`, `invalid_setup_copy` | `setup run` (status) | The plan directory already holds a copy. Run `setup recover` for that plan, then `setup prepare` again. |
| `status: setup_copy_failed` | `setup run` | `ditto` could not copy the app, most often because the disk is full. Recovery deleted any partial copy. Free disk space, then prepare and run again. |
| `status: setup_sign_failed` | `setup run` | `codesign` could not sign or verify the copy. Recovery deleted the copy, and the installed app is unchanged. Stop and report. Do not retry. |
| `status: setup_entitlements_mismatch` | `setup run` | The copy's entitlements changed when it was signed, or `codesign` could not read them. Capture did not start. Recovery deleted the copy. Stop and report. Do not retry. |
| `unsupported_build` | Every tool, `search`, `inspect-schema` | See [When to run setup](#when-to-run-setup). Do not retry setup. |
| `status: partial_coverage` | `setup run` | Some required databases lack a verified key. Existing keys stay. Run `verify-keys`, then `setup prepare` and `setup run` once more. If it repeats, stop and report. |
| `status: capture_timeout` | `setup run` | 150 s passed with no keys. Ask the person to confirm any login prompt in the WeChat window. Prepare and run again. |
| `status: capture_process_ended` | `setup run` | The copy exited or crashed before it yielded keys. Prepare and run again once. If it repeats, stop and report. |
| `status: debug_launch_failed` | `setup run` | LLDB could not start the signed copy. Existing keys stay. Prepare and run again once. If it repeats, stop and report. |
| `status: capture_launch_target_invalid` | `setup run` | LLDB could not load the copy's executable. Existing keys stay. Prepare and run again once. If it repeats, stop and report. |
| `status: capture_breakpoint_failed` | `setup run` | LLDB could not set the key breakpoint in the copy. Existing keys stay. Stop and report. Do not retry. |
| `status: capture_arch_unsupported` | `setup run` | The copy did not run as arm64. Capture supports arm64 only. Stop and report. Do not retry. |
| `status: capture_owned_identity_unavailable` | `setup run` | The helper could not confirm, within about three seconds of launch, that the launched process is the copy. It reads the process list in the C locale, so the system language does not matter. Existing keys stay. Prepare and run again once. If it repeats, stop and report. |
| `status: capture_resume_failed` | `setup run` | LLDB could not resume the copy after a breakpoint. Existing keys stay. Prepare and run again once. If it repeats, stop and report. |
| `status: capture_source_symlink` | `setup run` | A path under `db_storage` is a symbolic link. Capture refuses it. Stop and report. Do not retry. |
| `status: capture_no_encrypted_pages` | `setup run` | `db_storage` holds no encrypted database to check keys against. Run `discover` and check the account. Stop and report. |
| `status: capture_output_exists` | `setup run` | The plan directory already holds a capture file. Run `setup recover` for that plan, then `setup prepare` again. |
| `status: capture_failed` | `setup run` | Capture failed for an unknown reason. Existing keys stay. Stop and report. Do not retry in a loop. |
| `status: source_changed` | `setup run` | The databases changed during capture (WeChat wrote data). Prepare and run again. |
| `recovery_status: manual_restore_required` | `setup run`, `setup recover` | The temporary client could not be proved owned or did not exit. Ask the person to quit the temporary WeChat window normally, then run `setup recover`. |
| `recovery_status: copy_cleanup_failed` | `setup run`, `setup recover` | Recovery could not delete the app copy in the plan directory. WeChat was reopened if `restore_original` was `true`. The plan stays open. Run `setup recover --plan-id <id>` again. If it repeats, delete `setup/<plan-id>/WeChat.disabled` by hand. |
| `recovery_status: original_signature_changed` | `setup run`, `setup recover` | The installed app changed during setup. The installed client is not launched automatically. Ask the person to open WeChat themselves. Stop and report; do not retry setup. |

## Recovery

After an interruption, or any `recovery_status` other than `recovered`, run:

```sh
uv run wechat-bridge setup recover --plan-id <same-plan-id>
```

It prints `{"status": "recovered"}` and exits 0 on success. Recovery is
idempotent. It compares an owned process's start identity and executable before
it terminates anything, and it never kills a process by name. A
process-inspection error or timeout does not count as proof of exit.

An unrecovered plan blocks new plans (`setup_recovery_required`). The
`setup/active.json` file in the state directory names the plan that owns setup.
While that file exists, `doctor`, `verify-keys` and the MCP `status` tool give
`next_action` `run_setup_recover`. `doctor` (and `environment` in `status`)
shows `"setup_recovery_required": true` and the plan in `setup_plan_id`. An
error or `verify-keys` result with `run_setup_recover` also carries
`setup_plan_id`. After `setup run` or `setup recover` it names that plan when
no marker remains. It is `null` when `active.json` cannot be read; the plan
directory under `setup/` then has the id.

`setup run` also recovers when it is stopped by a signal: a closed terminal
(SIGHUP), a stopped parent process or tool call (SIGTERM), or Ctrl-C (SIGINT). The first
such signal ends the capture with `status` `cancelled`, and recovery then runs
to its end. Later signals do not stop recovery. Only a forced kill (SIGKILL)
or a power loss skips recovery; the next `doctor` then shows the plan to
recover. `uv run` passes SIGTERM and SIGHUP on to the bridge, so this also
holds when setup runs through `uv run`.

Run `setup recover` before you upgrade the bridge while a plan is active. Plans
from versions before 0.3.2 can store the process start time in the system
language; after the upgrade, recovery cannot match it and reports
`manual_restore_required`. Quit the extra WeChat window, then run
`setup recover` again.

Versions before 0.3.0 kept the disabled copy (`WeChat.disabled`) after
recovery. Run `setup recover --plan-id <plan-id>` for such a plan to delete it.

## Testing setup on an unvalidated build

This section is for the project owner. It validates setup on a new WeChat 4.x
build, for example after an automatic update. An agent never runs these
steps, and no `next_action` points to them.

The override does not add the build to `SETUP_VALIDATED_BUILDS`. After a
successful test, the build is added there in a separate change, with the
evidence in [compatibility.md](compatibility.md).

1. Run `uv run wechat-bridge doctor` and note `wechat_version` and
   `wechat_build`. The version must be 4.x.y.
2. Prepare a plan with the build number.

   ```sh
   uv run wechat-bridge setup prepare --allow-unvalidated-build <build>
   ```

   The printed plan shows `"unvalidated_build": "<build>"`.
3. Quit WeChat, and confirm with `pgrep -x WeChat` (step 6 of the procedure).
4. Run the plan in a terminal window, with the same build number.

   ```sh
   uv run wechat-bridge setup run --plan-id <plan_id> --allow-unvalidated-build <build>
   ```

   The command prints a warning and asks you to type the build number. Type
   it and press Return. Any other answer stops with
   `unvalidated_build_not_confirmed`, and nothing is copied. Without a
   terminal (for example when an agent runs the command) it always stops.
5. Run `uv run wechat-bridge verify-keys` and record the result.

If `setup run` fails, record the `status` code and the `recovery_status`.
Recovery runs and deletes the copy in every case, as in a normal run.

## After setup

1. No import step is needed. The tools read WeChat's databases at each call.
   To check from the terminal, run a search for a word you know is in your
   chats:

   ```sh
   uv run wechat-bridge search "hello" --limit 1
   ```

   It prints matching messages as JSON and exits 0. If it prints
   `unsupported_build` with a `reason`, see
   [Provisional builds](compatibility.md#provisional-builds). If it prints
   `"search_source": "message_scan"`, search cannot read WeChat's text index
   and scanned the message tables instead; `text_index_status` says why (see
   [troubleshooting.md](troubleshooting.md)).

2. Register the MCP server with your client. Use the exact commands in
   [install.md](install.md#connect).

3. Start a new client session so it loads the tool, then call the
   `wechat_bridge` `status` tool. Success: the result is not an error and
   shows `"ready_for_local_queries": true`. It also shows `adapter_version`
   (ending in `+provisional` for a provisional build). A result with `isError`
   set carries the blocking code and its `next_action`. Do not report the
   connection as working until that call succeeds.

Do not run setup again while `verify-keys` passes. A WeChat update that keeps
the same schema does not need it, even with a new build number (see
[Provisional builds](compatibility.md#provisional-builds)). A build that reports
`unsupported_build` needs a project update first.
