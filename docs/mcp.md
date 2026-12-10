# MCP server reference

`wechat-bridge serve` runs a stdio MCP server built on the pinned official
Python SDK (`mcp==2.3.0`). Stdout carries protocol only; diagnostics go to
stderr. There is no network listener. Source: `src/wechat_bridge/mcp/`.

## Launching

```sh
uv run wechat-bridge serve             # with background archive watching
uv run wechat-bridge serve --no-watch  # deterministic session, no watcher
```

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

All tools are annotated read-only, non-destructive, idempotent and closed-world.
Unknown arguments return `invalid_arguments`, as do SDK argument-validation
failures (the caller's rejected value is not echoed). Opaque IDs have the form
`<kind>_<64 hex>`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `status` | none | `next_action`, readiness, coverage/freshness, environment, saved key count, latest live proof status, limits, supported image formats, installed WXGF decoders (`image_decoding.wxgf_decoders`), and whether the UI automation helper is on (`ui_automation.enabled`) |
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
`wechat-bridge ui-automation on [--mode background|focus|offspace]` and off
with `off`; `status` shows the state and mode. On WeChat 4.2 use
`wechat-bridge ui-automation on --mode offspace`; the default `background`
path does not work there. The helper needs macOS Accessibility permission for
the app that runs the command (System Settings > Privacy & Security >
Accessibility). It has three paths:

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
- `offspace` sends no keystrokes, sets no value and never brings WeChat to the
  front. It works when WeChat is on another Space, when your terminal is full
  screen, and with WeChat 4.2. It is described in the next section.

The `background` path does not work with WeChat 4.2, because 4.2 does not
expose its search field to Accessibility. It stops with
`ui_automation_unverified` and reason `search_field_not_found`. The `focus`
path is untested on 4.2.

No path types message text or touches the message box. On success the
`background` and `focus` paths report `search_submitted`, the `path` that ran
and the `action` (`confirm`, `press` or `return`). WeChat does not expose
which conversation opened, so the user checks the name. If any check fails the
helper stops with a fixed code and reason (see
[troubleshooting.md](troubleshooting.md#mcp-tool-errors)). The helper is CLI
only; no MCP tool drives the user interface.

### The offspace path

The `offspace` path opens the chat from WeChat's recent-chat list, the list of
chats at the side of the main window. The steps:

1. It checks that macOS still has the private Accessibility function that the
   path uses, and that the app running the command has Accessibility
   permission.
2. It finds the one running WeChat process by its bundle ID. It never targets
   a WeChat helper process.
3. It finds WeChat's standard windows by a bounded scan of Accessibility
   element IDs. This works for a window on another Space, where the public
   Accessibility API shows no window.
4. It finds the one window that holds the recent-chat list: exactly one list
   with pressable rows that is a column at the side of the window. The
   message list of a chat window is as wide as its window, so it never
   qualifies.
5. It reads the name label of each row and looks for the one row whose label
   is the conversation name. When a row is one text with the preview and the
   time, the text must start with the name and a line break or tab. A space
   does not count, so `Alice` never matches `Alice Smith`. Case counts. The
   helper stops with reason `row_ambiguous` when two rows match, or when
   another row starts with the name and goes on. It does not guess.
6. It presses that row once with `AXPress`. It never presses again.
7. It waits up to 3 seconds for one more chat window whose header is the
   conversation name. A group chat header can show the member count after the
   name, as in `Name (12)`. If the chat already had its own window, that
   window counts. If WeChat does not answer the press in time, the helper
   still waits for the window, and stops with `press_not_confirmed` when none
   shows the name.

On success it reports `status` `conversation_opened`, `confirmed` true,
`path` `offspace`, `action` `press`, `new_window` (false when the chat already
had a window) and `focus_changed`. `focus_changed` is true when the front app
was different after the press. The helper reports that change and does nothing
more.

WeChat opens the chat in its own chat window on the Space where WeChat is. The
app you work in stays in front, and your Space does not change. Each reveal can
leave one more chat window open in WeChat. The bridge never closes, moves or
raises a WeChat window, also not the one that a reveal opened. Close the chat
windows in WeChat when you are done.

Limits:

- Only chats in the recent-chat list can open, about the top 15 to 30. The
  helper does not scroll the list. For an older chat it stops with
  `ui_automation_unverified` and reason `chat_not_in_recent_list`. Open that
  chat by hand.
- Keep the Chats tab selected in the WeChat main window. The helper reads the
  list in the main window as it is. On another tab it can press a row of that
  tab's list, and then stops with `open_not_confirmed`.
- Row texts and window headers are compared in memory only. They never appear
  in a result, an error or a log.
- The path uses `_AXUIElementCreateWithRemoteToken`, a private macOS function.
  Apple can remove or change it in any macOS update. The helper then stops
  with `ui_automation_unavailable` and reason `private_api_missing`, and the
  other paths still work.

Diagnostic: `wechat-bridge ui-automation probe` (helper on) is read-only. It
counts the Accessibility roles and action names in WeChat window 1 and reports
whether a window is on the current Space. It performs no action, sets no value,
sends no key, and prints no labels, values or text.
`wechat-bridge ui-automation probe --offspace` does the same for every
standard WeChat window that the `offspace` path finds, on any Space. For each
window it also counts the lists, the pressable rows, the rows with a line break
and whether the window holds the recent-chat list. It also counts which
space, line break and control characters the row texts hold, as code points
such as `U+000A`. It prints no text.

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
