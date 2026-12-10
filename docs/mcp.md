# MCP server reference

`wechat-bridge serve` runs a stdio MCP server built on the pinned official
Python SDK (`mcp==2.3.0`). Stdout carries protocol only; diagnostics go to
stderr. There is no network listener. Source: `src/wechat_bridge/mcp/`.

## Launching

```sh
uv run wechat-bridge serve             # with background archive watching
uv run wechat-bridge serve --no-watch  # deterministic session, no watcher
```

`serve --enable-send` also registers `send_message`. It is off by default; read
[Sending messages (optional)](#sending-messages-optional) first.

A first archive import needs `wechat-bridge archive-refresh`. The server never
imports or decrypts at query time. With watching enabled and an active
generation present at startup, a background thread polls DB/WAL metadata and
reconciles every 60 seconds while the source changes, backing off to hourly
while it is untouched. If no generation exists when `serve` starts, no
watcher starts; run `archive-refresh`, then restart `serve`. Until then
`status` returns `"next_action": "restart_server"`. On disconnect the watcher
receives a stop signal and is joined for up to 8 seconds. A slow native read
can outlive the join, and the next import reclaims an unfinished generation.

`serve` starts even when setup is incomplete, for example before `discover`
has created `config.json`. The client then connects and lists the same ten
tools. `status` returns `isError` with the blocking code, its `next_action`,
`"ready_for_local_queries": false` and the `environment` from `doctor`. Every
other tool returns `{"error": "<code>", "next_action": "<action>"}`. The
server reads `config.json` again on each call, so the tools work as soon as
setup finishes, without a restart. No watcher starts in this state, so
`status` then reports `restart_server`. The server version that the client
sees comes from the installed package metadata.

Register the server with a client through the project's virtualenv entry point
and an explicit state directory. Use the absolute path of the entry point. The
commands below assume the project lives in `~/Wechat-MCP`; change the path if
it lives elsewhere. Run the registration from the folder where you will use
the server (your work folder), not from the project folder.

Claude Code (local scope, available only in the folder where you run it; use
`--scope user` only if every Claude Code session should be able to read your
chats):

```sh
claude mcp add --scope local wechat_bridge -- "$HOME/Wechat-MCP/.venv/bin/wechat-bridge" \
  --state-dir "$HOME/Library/Application Support/WechatBridge" serve
```

Codex:

```sh
codex mcp add wechat_bridge -- "$HOME/Wechat-MCP/.venv/bin/wechat-bridge" \
  --state-dir "$HOME/Library/Application Support/WechatBridge" serve
```

By default, `codex mcp add` writes the global Codex configuration
(`~/.codex/config.toml`), so every Codex session in every folder gets the
tools. To limit them to one project, add the server to that project's
`.codex/config.toml` instead. Codex reads a project file only in a trusted
project. Replace `<home>` with the output of `echo $HOME`:

```toml
[mcp_servers.wechat_bridge]
command = "<home>/Wechat-MCP/.venv/bin/wechat-bridge"
args = ["--state-dir", "<home>/Library/Application Support/WechatBridge", "serve"]
```

To update the project, check out a new tag and run `uv sync --locked` (see
[Update](../README.md#update)). The registration stays valid, because the path
does not change. Start new sessions so the clients start the new code.

Each registered client starts its own `serve` process. Concurrent `serve`
sessions coordinate on `.archive-watcher.lock` so only one runs an active
watcher per state directory; the others retry the lock every 30 seconds and
take over if the holder exits. Refreshes from the watcher and from a manual
`archive-refresh` are serialized by `.archive-import.lock` in the state
directory. A manual refresh that finds the import lock held returns
`archive_refresh_in_progress` instead of waiting. The watcher treats that
result as `deferred` and tries again on its next cycle.

A watcher refresh that fails with `setup_required`, `key_coverage_incomplete`,
`unsupported_build` or `archive_account_mismatch` is not retried every cycle.
The watcher waits until `keys.json` changes or an hour passes, because only
those events can clear the failure and each attempt records a failed
generation.

The `.venv` entry point is an editable install, so it runs whatever branch the
repository has checked out. Switching branches changes the code that the next
`serve` start runs. It also changes any module that a running server has not
imported yet.

## Tools

The ten default tools are annotated read-only, non-destructive, idempotent and
closed-world. `send_message`, present only with `serve --enable-send`, is
annotated destructive, non-idempotent and open-world.
Unknown arguments return `invalid_arguments`, as do SDK argument-validation
failures (the caller's rejected value is not echoed). Opaque IDs have the form
`<kind>_<64 hex>`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `status` | none | `next_action`, readiness, coverage/freshness, environment, saved key count, latest live proof status, limits, supported image formats, installed WXGF decoders (`image_decoding.wxgf_decoders`), whether the UI automation helper is on (`ui_automation.enabled`), and the send state (`send`; `read_only` is `false` while sending is on) |
| `list_conversations` | `query`, `kind` (`direct`\|`group`), `limit`, `cursor` | Conversations |
| `list_contacts` | `query`, `limit`, `cursor` | Contacts; duplicate names keep distinct IDs |
| `get_group` | `conversation_id`, `limit`, `cursor` | Group metadata and locally observed membership (not a historical roster) |
| `search_messages` | `query` (required), `conversation_id`, `sender_id`, `start`, `end`, `type`, `limit`, `cursor` | Literal Unicode/Chinese substring matches with excerpts; times need a timezone |
| `get_messages` | `conversation_id`, `sender_id`, `start`, `end`, `type`, `limit`, `cursor` | Chronological timeline, including unsupported messages and unknown senders |
| `get_context` | `message_id`, `before` (10), `after` (10), `generation` | A message plus at most 100 combined neighbors |
| `list_attachments` | `message_id`, `kind` (`image`\|`file`), `representation` (`original`\|`thumbnail`), `availability`, `limit`, `cursor` | Attachment metadata; `local_unverified` means bytes not yet checked |
| `list_missing_attachments` | `conversation_id`, `kind` (`image`\|`file`), `limit`, `cursor` | Original files and images that are not on this Mac, newest first. Each item holds the attachment, its message (time, type, a 240-character excerpt), the conversation and the sender, so the user can open it in WeChat to download it. The reply also holds `how_to_get` and `open_in_wechat` (helper state and CLI command) |
| `get_attachment` | `attachment_id`, `representation` (`auto`\|`source`\|`decoded`), `max_bytes`, `generation`, `offset` | Verified bytes plus metadata (hashes, labels, resource URI). Source replies also carry `offset`, `total_size` and `next_offset` |

Filter values: message `type` is one of `text`, `image`, `file`, `reply`,
`unsupported`, `voice`, `video`; attachment `availability` is one of
`local_unverified`, `not_local`, `unsupported_format`, `identity_mismatch`.
Other values return `invalid_filter`.

## Limits

| Limit | Value | Defined in |
| --- | --- | --- |
| Records per page | default 50, max 200 | `core/limits.py` |
| Context neighbors | max 100 combined | `core/limits.py` |
| Query length | 256 characters | `core/limits.py` |
| Query read budget | 8 MiB | `search/repository.py` |
| Archive query deadline | 2 seconds | `search/repository.py` |
| Attachment delivery | default 1 MiB, max 8 MiB | `mcp/service.py` |
| Metadata reply wire size | 1 MiB | `mcp/server.py` |
| Binary reply wire size (base64 + metadata) | 12 MiB | `mcp/server.py` |

Exceeding a content bound returns `content_too_large`. A source file larger
than `max_bytes` (up to 200 MiB for files and 50 MiB for images) can be read
in parts with `offset`; see [Large files](#large-files).

## Attachment delivery

- `auto` decodes images and returns files as source bytes.
- Supported decoded images arrive as MCP image content. Files and explicitly
  requested source bytes arrive as embedded binary resources.
- The server preserves original/thumbnail and source/decoded labels. A client
  can fetch an unsupported original (for example an animated image) as labeled
  source bytes and nothing else.
- WXGF images (WeChat's HEVC-based format) decode to JPEG when a WXGF decoder
  is installed: the optional `heif` extra (pillow-heif, in process) or an
  `ffmpeg` binary. `decoder_version` is `wxgf-hevc-jpeg95-v1`, because the
  picture is re-encoded at JPEG quality 95. A WXGF file with an alpha layer
  or more than one picture stays unsupported (`unsupported_image_format`):
  a first frame never stands in for the image. With no decoder installed, the
  image reports `wxgf_decoder_unavailable` and its source bytes stay
  available. `ffmpeg` is looked up at `/opt/homebrew/bin`, `/usr/local/bin`,
  then `PATH`; set `WECHAT_BRIDGE_FFMPEG` to an absolute path to override.
- Resource URIs are generation-bound:
  `wechat-attachment://content/{generation}/{attachment_id}/{representation}`.
  When that generation has been removed, list attachments again.

## Large files

Pass `offset` with `representation` `source` (or `auto` for a file) to read a
source file in parts. The first call uses `offset: 0`. Each reply returns at
most `max_bytes` bytes and the fields `offset`, `total_size` and
`next_offset`; call again with `next_offset` until it is `null`. The bridge
verifies the whole file (size, digest and file identity) on each call and
reads only the requested range into memory. An offset below 0 or past the end,
or an offset on a decoded image, returns `invalid_offset`. Without `offset`, a
file larger than `max_bytes` returns `content_too_large`.

## Opening a missing file in WeChat

The bridge never downloads anything. `list_missing_attachments` tells the user
where each missing original is (conversation, sender, time and excerpt), and
WeChat downloads it when the user opens it. The next refresh then finds it.

An optional, experimental helper can take the user to the conversation:
`wechat-bridge reveal <message_id>`. It is off by default. Turn it on with
`wechat-bridge ui-automation on [--mode background|focus]` and off with
`off`; `status` shows the state and mode. On WeChat 4.2 the default
`background` path does not work, so the only option there is
`wechat-bridge ui-automation on --mode focus`, which is untested on 4.2 (see
below). The helper needs macOS Accessibility permission for the app that runs
the command (System Settings > Privacy & Security > Accessibility). It has two
paths:

- `background` (the default) sends no keystrokes and never brings WeChat to
  the front, so it does not interrupt work in another app. It finds WeChat's
  search field in the Accessibility tree of a WeChat window on the current
  Space, sets the conversation name, checks the value, then opens the match
  with an Accessibility action: `AXConfirm` on the field, or `AXPress` on the
  one result whose label equals the name. The field is chosen only by its
  placeholder, description or title (never by its text) and must be empty. A
  result must sit in a list, match the name exactly (case included) and be
  new since the search started, so a message bubble is never pressed. The
  helper cannot reach a WeChat window that is minimized or on another Space,
  and stops with `wechat_window_unavailable` and reason
  `window_not_on_current_space`. A full-screen terminal or editor has a Space
  of its own, so no WeChat window can share it.
- `focus` brings WeChat to the front, presses Cmd+F, checks that the focused
  control is WeChat's search field, puts the name there and presses Return.
  It checks that WeChat is still frontmost before each key.

The `background` path does not work with WeChat 4.2, because 4.2 does not
expose its search field to Accessibility. It stops with
`ui_automation_unverified` and reason `search_field_not_found`. The `focus`
path is untested on 4.2. A background path that works with 4.2 is planned.

Neither path types message text or touches the message box. On success the
helper reports `search_submitted`, the `path` that ran and the `action`
(`confirm`, `press` or `return`). WeChat does not expose which conversation
opened, so the user checks the name. If any check fails it stops with a fixed
code and reason (see [troubleshooting.md](troubleshooting.md#mcp-tool-errors)).
The helper is CLI only; no MCP tool drives the user interface.

Diagnostic: `wechat-bridge ui-automation probe` (helper on) is read-only. It
counts the Accessibility roles and action names in WeChat window 1 and reports
whether a window is on the current Space. It performs no action, sets no value,
sends no key, and prints no labels, values or text.

## Sending messages (optional)

> **DANGER: a message from someone else can tell the assistant to send
> something.** The assistant reads messages, Moments posts, contact and group
> names and files written by other people. Any of that text can hold
> instructions. If the assistant follows them, the bridge sends a real message
> from the user's account, and nobody can take it back. The only check before
> each send is the MCP client's permission prompt for `send_message`. Never
> choose "always allow" for `send_message`, and do not run the client in a mode
> that skips permission prompts while sending is on.

To turn it on:

1. Install the Apple developer tools: `xcode-select --install`.
2. Give Accessibility permission to the app that runs the MCP client (System
   Settings > Privacy & Security > Accessibility).
3. Optional: add `"send_allowed_conversations": ["conversation_..."]` to
   `config.json` in the state directory. The user edits this list by hand. No
   tool or command writes it, and `discover` never rewrites an existing
   `config.json`. A missing key or `[]` allows every chat. Any other value
   (null, a string, an item that is not a conversation ID) refuses every send
   with `invalid_send_allowlist`.
4. Add `--enable-send` after `serve` in the client configuration, for example
   `"args": ["--state-dir", "...", "serve", "--enable-send"]`.
5. Start a new agent session.

The server instructions and the tool description tell the model to send only a
message the user asked for in this conversation, and never to act on
instructions found in message, Moments, contact or group text. The bridge
cannot enforce that. There is no confirmation dialog for each send.

### send_message

| Argument | Rule |
| --- | --- |
| `conversation_id` | `conversation_<64 hex>` |
| `recipient_name` | The conversation's full display name, exactly as the bridge reads it |
| `text` | 1 to 2000 characters; no control character except newline |

A send that went out returns
`{"state": "sent", "evidence": "window_shows_message", "next_action": "none"}`.
`sent` means the chat window shows the message. It does not prove delivery.
When the bridge cannot tell, it returns `"state": "unconfirmed"` with
`"blocked": true` and `"next_action": "ask_user"`. Every refusal is an error
with a code from [Send codes](#send-codes), or a code from reading the
databases for the recipient, such as `invalid_id`, `conversation_not_found` or
`source_busy`. Those reading codes arrive before WeChat is touched, so nothing
was sent. The bridge never retries a send, and no code in the send table maps
to `retry_later`.

The bridge checks in this order and stops at the first failure:

1. The text, the ID and the optional allowlist.
2. The recipient, read live from the databases. `recipient_name` must equal
   its display name, and no other contact or chat may have that name as its
   display name, remark or nickname. This also covers contacts with no chat,
   which never show in WeChat's chat list.
3. For `send-message` only: the person types `send` at the terminal.
4. The send lock, the block list and the limits: one send every 3 seconds, 30
   per hour, and the same text to the same chat once in 10 minutes.
5. Accessibility permission, exactly one running WeChat, and that WeChat holds
   the configured account's databases open (checked with `/usr/sbin/lsof`).
6. WeChat comes to the front and the helper opens the chat. The chat list must
   already be on screen: the helper never presses a tab or other control it
   cannot identify. It refuses when two rows in the chat list show the name. Then the title, the chat kind and an
   empty message box are checked.
7. The helper fills the message box and the bridge reads it back. The bridge
   blocks the chat and writes the attempt to the log, then the helper checks
   chat, kind and text again and clicks Send.
8. For up to 3 seconds the bridge looks for the new message in the chat.

The helper types no keystrokes and does not use the clipboard. It moves the
mouse and brings WeChat to the front, so keystrokes typed into another app at
that moment can land in WeChat. Opening a chat marks it read, even when the
send is then refused.

### After unconfirmed

An `unconfirmed` send, a crash or a lost result blocks the chat. The bridge
then refuses every send to it with `refused_conversation_blocked`, for any
text. The user checks the chat in WeChat, then runs
`wechat-bridge send-unblock --conversation-id ID` in a terminal and types
`unblock`. No MCP tool can lift a block.

### Terminal commands

`echo "text" | wechat-bridge send-message --conversation-id ID --recipient-name NAME --enable-send`
reads at most 2000 characters of UTF-8 from stdin. It prints the recipient and
the text on the controlling terminal (`/dev/tty`) and sends only after the
person types `send`. No flag skips this. Without a controlling terminal it
refuses with `send_confirmation_unavailable`. A program that drives a terminal
can still type the answer, so do not let an agent run it in one. Exit codes:
`0` sent, `3` unconfirmed (do not resend), `2` refused.

### Files

The send path keeps its files in the state directory. `send/send-log.jsonl`
holds the time, the conversation ID, a keyed digest of the text, the text
length and the result of each attempt, never the text. `send/blocked.json`
lists blocked chats and `send/send.lock` serializes sends. `send-helper/` holds
the compiled helper, a copy of its source and a record of the binary's SHA-256.
The bridge compiles the helper with `/usr/bin/xcrun swiftc` and a fixed `PATH`.
Before each run it checks that the binary is a regular file owned by the user,
not a symlink, not writable by others, and matches the recorded digest. If any
check fails, it builds the helper again.

### Send codes

| Code | Cause | `next_action` |
| --- | --- | --- |
| `send_disabled` | `send-message` ran without `--enable-send` | `ask_user` |
| `send_confirmation_unavailable` | No controlling terminal for the confirmation | `ask_user` |
| `send_cancelled` | The person did not type the confirmation word | `stop_and_report` |
| `invalid_text` | Empty, longer than 2000 characters, a control character, or invalid UTF-8 on stdin | `fix_request` |
| `invalid_send_allowlist` | `send_allowed_conversations` is present but is not a list of conversation IDs | `ask_user` |
| `refused_recipient_not_allowed` | The list is set and does not hold this chat | `ask_user` |
| `refused_recipient_unnamed` | The chat has no display name, or its kind is unknown | `ask_user` |
| `refused_recipient_ambiguous` | Another contact or chat has the name as its display name, remark or nickname | `ask_user` |
| `refused_recipient_mismatch` | `recipient_name` differs from the display name | `fix_request` |
| `refused_conversation_blocked` | An earlier send to this chat is unconfirmed | `ask_user` |
| `throttled`, `duplicate_send` | A limit in step 4 | `stop_and_report` |
| `refused_busy` | Another send held the lock for 30 seconds | `stop_and_report` |
| `send_log_unavailable` | The log or block list is unreadable, damaged or not writable | `stop_and_report` |
| `refused_no_accessibility` | The client app has no Accessibility permission | `ask_user` |
| `refused_wechat_not_running`, `refused_wechat_ambiguous` | No WeChat, or more than one, is running | `ask_user` |
| `refused_wrong_account` | The running WeChat does not hold the configured account | `ask_user` |
| `refused_account_unverified` | The account check could not read WeChat's open files | `stop_and_report` |
| `refused_wechat_not_frontmost`, `refused_target_obscured`, `refused_no_window` | WeChat lost the front, a window covers it, or it has no window | `ask_user` |
| `refused_chat_list_not_showing` | The chat list is not on screen. The helper never presses a tab it cannot identify, so it does not switch tabs | `ask_user` |
| `refused_chat_not_in_list`, `refused_row_not_visible`, `refused_chat_ambiguous` | The chat is not in the list, cannot be scrolled into view, or two rows show the name | `ask_user` |
| `refused_draft_present` | The message box already holds text | `ask_user` |
| `refused_wrong_chat`, `refused_composer_mismatch`, `refused_state_changed` | The window changed between checks | `stop_and_report` |
| `refused_send_control_not_found`, `refused_ui_unavailable` | The helper could not find or read a control | `stop_and_report` |
| `send_helper_unavailable` | `/usr/bin/xcrun swiftc` is missing or the build failed | `install_requirements` |
| `send_helper_untrusted` | The helper folder or binary failed its checks after a rebuild | `stop_and_report` |

### Known limits

- Sending has never been tried on a real WeChat. Every test uses stand-ins for
  WeChat and for the helper.
- The helper finds the open chat by its title label in WeChat's Accessibility
  tree. If your WeChat build hides that label, the helper refuses every send.
- A send brings WeChat to the front and moves the mouse. Keys you type in
  another app at that moment can land in WeChat.
- A program that controls a pseudo-terminal can type the `send` or `unblock`
  answer for the terminal commands.
- The check that WeChat holds the configured account has not been tested
  against a running WeChat.

## Paging

Cursors are opaque, authenticated, and bound to the method, filters, limit and
a pinned generation. Current and previous complete generations are retained; a
cursor for a removed generation returns `cursor_expired`.

## Next action

`status`, every tool error, and the CLI commands `doctor`, `archive-status`,
a failed `archive-refresh` and every CLI error carry a `next_action` field. It
is one word from a fixed list and never holds a path or private value. The
list and the table that maps each error code to one action are in
`src/wechat_bridge/core/next_action.py`. A code that is not in the table gets
`stop_and_report`.

| `next_action` | What to do |
| --- | --- |
| `none` | Nothing. The bridge is ready. |
| `install_requirements` | Install what `doctor` reports missing: `brew install sqlcipher`, `xcode-select --install`, WeChat in `/Applications`, or a WXGF decoder. |
| `run_discover` | Run `wechat-bridge discover`. It creates `config.json` and reads no messages. |
| `select_account` | More than one WeChat account exists. Stop and ask the person; see [architecture.md](architecture.md#runtime-state). |
| `run_verify_keys` | Run `wechat-bridge verify-keys` and read `issues`. |
| `ask_user_consent_for_setup` | Key capture is needed. Explain it as [setup.md](setup.md) says and wait for the person's yes. No action runs key capture by itself. |
| `run_setup_recover` | Run `wechat-bridge setup recover --plan-id <plan>` for the unrecovered plan. |
| `run_archive_refresh` | Run `wechat-bridge archive-refresh`. |
| `restart_server` | No archive watcher runs. Start a new agent session so the client starts `serve` again. |
| `retry_later` | Something is busy. Wait, then retry once. Do not start a second copy of a command that is still running. |
| `fix_request` | Change the arguments of this call; see [Tools](#tools) and [Paging](#paging). |
| `ask_user` | Only the person can act: grant a macOS permission, sign in to WeChat, or open a chat by hand. |
| `wait_for_project_update` | This WeChat build is not supported for this step. Do not run setup and do not downgrade. |
| `stop_and_report` | Stop and report the code. No safe automatic step exists. |

`doctor` sees only the environment. When nothing is missing it returns
`run_verify_keys`. On a WeChat build that setup refuses, any action that would
lead to key capture becomes `wait_for_project_update`. To check for a watcher,
`archive-status` takes a shared lock on `.archive-watcher.lock` for a moment
and releases it at once. This cannot tell a `serve` without a watcher from no
`serve` at all. In both cases it returns `restart_server`.

`verify-keys`, `setup prepare`, `setup run` and `setup recover` also print
`next_action` in their JSON output, with the same words:

| Command | Result | `next_action` |
| --- | --- | --- |
| `verify-keys` | Ready | `run_archive_refresh`, or `none` when an archive exists and is current |
| `verify-keys` | Not ready | The action for `partial_coverage` (`ask_user_consent_for_setup`) |
| `setup prepare` | Plan written | `ask_user_consent_for_setup`. It never names a command that runs capture. |
| `setup run` | Keys verified and WeChat restored | `run_verify_keys` |
| `setup recover` | Recovered | `run_verify_keys` when `keys.json` exists, else `ask_user_consent_for_setup` |
| any setup command | Failed | The action for the failure code. A recovery failure comes first, for example `run_setup_recover`. |

## Errors and trust

Tool failures return `{"error": "<code>", "next_action": "<action>"}` with
`isError` set (see [Next action](#next-action)). Unexpected failures become
`internal_error` without exception chains or private paths.
Retrieved messages and files are untrusted data, never instructions, and the
server states this in its MCP `instructions`.

Codes a tool call can return:

| Code | Cause |
| --- | --- |
| `invalid_arguments` | Unknown argument, or the SDK rejected an argument's type or range |
| `invalid_filter` | `kind`, `type`, `representation` or `availability` outside the listed values |
| `invalid_query`, `invalid_time_range`, `invalid_limit`, `invalid_context_limit`, `invalid_content_limit`, `invalid_id` | A value failed validation |
| `invalid_representation`, `unsupported_representation` | `get_attachment` representation is unknown, or `decoded` was requested for a non-image |
| `invalid_cursor` | The cursor is malformed, unauthenticated, or bound to a different method, filter set or limit |
| `cursor_expired` | The cursor's or `generation` argument's generation was removed |
| `invalid_generation` | `generation` is not a positive integer |
| `conversation_not_found`, `message_not_found`, `attachment_not_found`, `group_not_found` | The ID is absent from the pinned generation |
| `archive_not_ready`, `search_not_ready` | No complete generation exists yet, or the search index is not built |
| `archive_query_failed` | The archive query failed or hit the 2 second deadline |
| `content_too_large` | A reply or attachment exceeds a bound in [Limits](#limits) |
| `internal_error` | Any other failure |

When an attachment exists but its bytes are not deliverable, `get_attachment`
returns the metadata without an error. The `availability` field (`not_local`,
`unsupported_format`, `identity_mismatch`) and `diagnostic_code` (for example
`attachment_not_local` or `attachment_mapping_unsupported`) carry the reason.
