# Turn features on and off

Sending is on by default, and the bridge asks nobody before a send. Three
things are off by default: the WeChat-opening helper, the `sql`
tool and the CDN download. A fifth item, WXGF decoding, is an install choice.
Read the risk for each feature first. [privacy.md](privacy.md) lists all risks.

Run every command as `uv run wechat-bridge <command>` from the project folder.
Commands that ask for a typed phrase work only in a terminal, so an assistant
cannot run them for you. All output is JSON.

| Feature | On | Off |
| --- | --- | --- |
| WeChat-opening helper | `ui-automation on` | `ui-automation off` |
| Sending | on by default; `enable-send` after `disable-send` | `disable-send`, or `serve --read-only` |
| `sql` tool | `serve --enable-sql` | remove the flag |
| CDN download | `enable-cdn-download` | `disable-cdn-download` |
| WXGF decoding | `uv sync --locked --extra heif` or `brew install ffmpeg` | uninstall it |

## WeChat-opening helper

It opens a chat in WeChat for the `reveal` and `fetch` commands. It only puts
the chat name into WeChat's search field, or presses that chat in the
recent-chat list.

Risk: while it is on, any program that runs as your user can run `reveal` and
`fetch` without a prompt. It needs Accessibility permission for the app that
runs it.

```sh
uv run wechat-bridge ui-automation on      # asks for a typed phrase
uv run wechat-bridge ui-automation status
uv run wechat-bridge ui-automation off     # needs no confirmation
```

Pass `--mode background` (the default), `focus` or `offspace`. On WeChat 4.2,
or with WeChat on another Space, use `--mode offspace`. `fetch` needs
`offspace`. Reference:
[mcp.md](mcp.md#opening-a-missing-file-in-wechat).

## Sending

Your assistant can send text messages through the WeChat app. The bridge
does not ask you before a send: when a call passes the checks, the message
goes out at once.

> **DANGER: a message from someone else can tell your assistant to send
> something, and nobody is asked before the send.** Messages go out from
> your account, recipients see them as written by you, and you cannot take
> them back. The bridge never sees what you asked for: if your assistant
> picks another real chat and gives that chat's own ID and name, the message
> goes there. Without an allowlist, your assistant can send to any chat. The
> WeChat terms of use forbid unauthorized third-party tools; Tencent may
> limit, log out or ban the account.

Before the first send:

1. Run `xcode-select --install`. The bridge builds a small helper with
   `/usr/bin/xcrun swiftc` at the first send, so that send takes longer.
2. Give Accessibility permission to the app that runs your assistant, in
   System Settings > Privacy & Security > Accessibility.
3. Recommended: in `config.json` in the private folder, add
   `"send_allowed_conversations": ["conversation_..."]` with the chats you
   accept. This list is the only setting that limits which chats a send may
   name. No command writes it. A malformed value refuses every send. To
   allow every chat, remove the key or set it to `[]`. Details:
   [Allowlist](mcp.md#allowlist).
4. Leave the Chats tab open in WeChat before a send.

To turn sending off, run `uv run wechat-bridge disable-send`. A running server
then refuses every send, and new servers list no send tool. To turn it on
again, run `uv run wechat-bridge enable-send` in a terminal, type the phrase
it shows, and start a new session. For one client only, add
`--read-only` after `serve` in its configuration.

The result of a send names the chat that got the message; your assistant
should tell you. After an `unconfirmed` result, check the chat in WeChat.
Sends to that chat stay blocked until you run
`uv run wechat-bridge send-unblock --conversation-id ID` and type `unblock`.

You can also send from a terminal after you type the chat's full display name
and `send`:

```sh
echo "text" | uv run wechat-bridge send-message --conversation-id ID
```

Sending was tested with synthetic data and a simulated WeChat window; no
message has been sent to a real WeChat account in testing. Reference, limits and refusal
codes: [mcp.md](mcp.md#sending-messages).

## The sql tool

The `sql` tool runs one read-only SQL statement on a source database.

Risk: it can read any row, including raw WeChat IDs, paths and media fields.

```sh
uv run wechat-bridge serve --enable-sql   # in your MCP client configuration
```

To turn it off, remove `--enable-sql` and start a new session. Reference:
[mcp.md](mcp.md#sql).

## CDN download

The download fetches one missing original image or file from Tencent's
servers.

> **DANGER:** this feature has never been tested on a real WeChat account and
> may not work. It sends requests from your Mac to Tencent servers. That may
> break the WeChat terms of use, and Tencent may limit, log out or ban the
> account. While it is on, the bridge does not ask before each download, and
> your client may not ask either, so an agent can start downloads on its own.
> Leave it off unless you accept that risk.

```sh
uv run wechat-bridge enable-cdn-download    # shows the risks, asks for a typed phrase
uv run wechat-bridge disable-cdn-download   # needs no confirmation
uv run wechat-bridge cdn-download ATTACHMENT_ID [--output FOLDER]
```

`cdn-download` writes a new file with mode 0600 and works only while the
option is on. Reference: [mcp.md](mcp.md#experimental-cdn-download).

## WXGF decoding

Most newer WeChat images use the WXGF format. Without a decoder, they come back
as raw files with a label. Install one of these:

- `uv sync --locked --extra heif` decodes inside the bridge and is the fastest.
  Its binary package is GPLv2; see
  [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
- `brew install ffmpeg` installs a separate program that the bridge runs.
