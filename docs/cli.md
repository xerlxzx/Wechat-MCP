# Command-line reference

```sh
uv run wechat-bridge [--state-dir PATH] <command>
```

Every command prints JSON. The exceptions are `serve`, which speaks the MCP
protocol on stdout, and the typed prompts of the terminal-only commands, which
go to the terminal.

## Requirements

Python `>=3.14,<3.15`, uv, and native SQLCipher 4. The bridge uses Homebrew
`sqlcipher` (`/opt/homebrew/opt/sqlcipher`) when it is installed. Otherwise
`uv run python scripts/build_sqlcipher.py` builds a checksum-verified 4.19.0
into `~/.local/share/wechat-bridge/sqlcipher-4.19.0`; it downloads the source
from GitHub once. Install SQLCipher before `discover`, which saves the library
path in `config.json`.

## Global option

| Option | Default | Meaning |
| --- | --- | --- |
| `--state-dir PATH` | `$WECHAT_BRIDGE_STATE_DIR`, else `~/Library/Application Support/WechatBridge` | The private folder. It must live outside the repository. |

## Commands that run without config.json

`doctor`, `discover` and `serve` work before a `config.json` exists. `discover`
creates it. Without a usable config, `serve` still starts, and every tool
reports the blocking code until setup finishes. `enable-send`, `disable-send`,
`archive-remove` and the four removed commands also read no config. Every other
command needs `config.json` and fails without it.

## Commands

| Command | Help string and purpose |
| --- | --- |
| `doctor` | Check Python, SQLCipher, the WeChat build and configuration. |
| `discover` | Select the account and create `config.json`. Reads no messages. |
| `inspect-schema` | Validate the required column mappings of the installed build. |
| `setup prepare` | Write a one-hour setup plan. Touches no app. |
| `setup run --plan-id ID` | Capture and verify keys with the plan. Needs consent. |
| `setup recover --plan-id ID` | Restore WeChat after an interrupted plan. |
| `verify-keys [--manifest PATH]` | Check saved keys against each database. Derives keys for new or rebuilt databases from the saved master secret. |
| `search QUERY [--limit N]` | Print matching message excerpts. |
| `sql QUERY [--database PATH] [--conversation-id ID] [--raw]` | Run one read-only SQL statement on a source database and print raw rows. `--conversation-id` runs it once per message shard of that chat, and `{msg}` names its table. `--raw` keeps binary values (as hex) and `WCDB_CT_` columns. |
| `serve [--read-only] [--enable-sql]` | Run the MCP server over stdio. It registers `send_message` unless sending is off; a send asks nobody. `--read-only` leaves `send_message` out and never loads the send code. `--enable-sql` registers `sql`. `--enable-send` (0.3.x) and `--no-watch` (v0.2.0) are accepted and ignored. |
| `enable-send` | Turn sending on again after `disable-send`. Terminal only, with a typed phrase. A server that started while sending was off needs a restart to list `send_message`. |
| `disable-send` | Turn sending off (read-only mode) until `enable-send`: `serve` lists no `send_message`, a running server refuses each send, and `send-message` refuses. Needs no confirmation. |
| `send-message --conversation-id ID` | Send one text message from stdin through WeChat. You type the recipient name and confirm at the terminal. Refuses with `send_disabled` while sending is off. `--enable-send` (0.3.x) is accepted and ignored. |
| `send-unblock --conversation-id ID` | Allow sends to a chat again after an unconfirmed send. You confirm at the terminal. |
| `ui-automation on\|off\|status\|probe` | Turn the optional WeChat-opening helper on or off, or probe it. `on` needs a typed phrase in a terminal. |
| `reveal MESSAGE_ID` | Open the conversation of a message in WeChat. The helper must be on. |
| `fetch ATTACHMENT_ID [--dry-run]` | Download one missing original file through WeChat. Needs the helper on in `offspace` mode. Untested. `--dry-run` finds the download control in an open chat window and presses nothing. |
| `enable-cdn-download` | DANGER: turn on the untested CDN download. Terminal only, with a typed phrase. |
| `disable-cdn-download` | Turn off the CDN download. Needs no confirmation. |
| `cdn-download ATTACHMENT_ID [--output FOLDER]` | DANGER: download one missing original from the CDN. Untested. `--output` names an existing folder (default: the private folder). |
| `archive-remove` | Delete the old v0.2.0 archive copy of your history. Terminal only, after a typed `delete`. |
| `prove --selection PATH` | Run the source-acceptance proof. Maintainer tool. |

### Options of ui-automation

| Option | Meaning |
| --- | --- |
| `--mode background\|focus\|offspace` | Helper mode. Default `background`. |
| `--offspace` | `probe` only: read the off-Space window shapes. |
| `--chat` | `probe` only: count the message rows and controls of chat windows. Prints no text. |

### Option of setup prepare and setup run

`--allow-unvalidated-build BUILD` runs setup once on an unvalidated WeChat 4.x
build. Maintainer only; agents never use it. Only `setup run` asks for the
typed build number at a terminal. See
[setup.md](setup.md).

## Removed commands

`archive-refresh`, `archive-status`, `archive-watch` and `search-index` were
removed in v0.3.0. Each prints a `command_removed` error with a hint and exits
`2`. The old flags of `archive-watch` still parse, so the hint shows instead of
a usage error. The hint for `archive-refresh` points to `archive-remove`. The
hint for `archive-status` points to the `status` tool or `doctor`.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | OK |
| `1` | `prove`: the proof failed |
| `2` | Blocked, not ready, or any error |
| `3` | `send-message`: the outcome is unknown. Do not resend. |
| `130` | Interrupted |

## Index builds

If an index build does not finish within one call, `search`, `sql`, `reveal`,
`fetch` and `cdn-download` repeat their reads in the same process, for at most
30 calls or about 60 seconds. If the build is still running after that, the
command prints `index_building` and exits `2`. A new run starts the build
again.

For the MCP tools, see [mcp.md](mcp.md). For error codes and the safe next
step, see [troubleshooting.md](troubleshooting.md).
