# Privacy and risk

This page lists what leaves your Mac, what stays on disk, and what you accept
when you run setup, let your assistant send messages, or turn on an optional
feature. To report a vulnerability,
follow [SECURITY.md](../.github/SECURITY.md). For the capture procedure, see
[setup.md](setup.md).

## What the bridge does by default

Everything runs on your Mac. The program opens no network port and makes no
cloud connection. Your assistant talks to it through a local pipe. If you
build SQLCipher with `scripts/build_sqlcipher.py` in place of Homebrew, that
script downloads the source from GitHub once.

The bridge opens WeChat's databases read-only, also while sending is on. A
read-only open can still make SQLite create or update the `-wal` and `-shm`
companion files beside a database, but WeChat's `.db` files do not change. The
bridge cannot edit or delete a message, and it has no command that runs shell
commands for the assistant.

Sending is on by default: your assistant can send a text message through the
WeChat app, and the bridge does not ask you first. See [Sending](#sending).

[features.md](features.md) shows how to turn sending off and the optional
features on.

## What leaves your Mac

The bridge reaches no network service by itself, except the experimental CDN
download below and the optional, checksum-verified SQLCipher build script
above. A message that your assistant sends goes out through the WeChat app,
as if you had typed it. Your MCP client does send data. Whatever the assistant retrieves goes to
the model behind it, so the model provider sees the messages, contact names,
files and Moments posts in tool results. Register the server only with clients
you trust with your messages. The Moments tools also show your friends' posts,
likes and comments; [SECURITY.md](../.github/SECURITY.md#known-limitations)
says how to deny those tools.

## Prompt injection

Your chats hold text written by other people, and any of it can contain
instructions aimed at your assistant. Records that hold retrieved message or
file content carry `"content_trust": "untrusted_external"`, and the server
instructions tell the client to treat that content as data. The `sql` rows,
`status` and error replies carry no label, and `sql` rows hold the same
untrusted text. A label helps only if the client
acts on it, and what your assistant does next is up to you.

While sending is on, such text can lead your assistant to send a message,
and the bridge asks nobody before the send. Set a send allowlist, or run the
bridge read-only, if you do not want that; see [Sending](#sending).

Run clients without write or network tools when you can.

## Sending and optional features

### The sql tool

The `sql` tool is off by default; `serve --enable-sql` turns it on. It runs one
read-only statement and can read any row of the source databases, including raw
WeChat IDs, usernames, file names and paths that the other tools hide. Its
checks stop writes, `ATTACH`, write pragmas, extensions and temporary objects,
but they do not limit what it reads.

### Sending

Sending is on by default, and the bridge does not ask you before a send. A
message from someone else can tell your assistant to send something, and the
bridge then sends a real message from your account that you cannot take back.
The bridge checks that the call names one real chat and that the name matches
it and no other name in the databases, but it never sees what you asked for: a call that names
another real chat, with that chat's own ID and name, sends there. The result
names the chat that got the message. To check that the right chat is open,
the bridge gives the helper program up to 6 recent text messages of that chat
for each send. They go to the helper's standard input on your Mac and are not
written to a file. Without an allowlist, nothing on the
server stops a send to any chat; the allowlist is the only setting that limits
which chats a send may name. Whether your client asks before a tool call
depends on the client and its settings, and it may not ask. If your client
offers a prompt, keep it on for `send_message` and do not choose "always
allow". A program that runs as you, or an assistant with a shell or screen
control, can turn sending on again or use WeChat directly. The WeChat terms of
use forbid unauthorized third-party tools, and Tencent may limit, log out or
ban the account. In testing, one message was sent on a real account, to that
account's own File Transfer chat.

To keep the bridge read-only, add `--read-only` after `serve` in your client
configuration, or run `uv run wechat-bridge disable-send`; a read-only server
never loads the send code. The checks and limits are in
[SECURITY.md](../.github/SECURITY.md#sending) and
[mcp.md](mcp.md#sending-messages).

### CDN download

> [!CAUTION]
> DANGER: the experimental CDN download (`enable-cdn-download`) has never been
> tested on a real WeChat account and may not work. When it is on, the bridge
> sends requests from your Mac to Tencent servers. That may break the WeChat
> terms of service, and Tencent may limit, log out or ban the account. Leave it
> off unless you accept that risk.

## What stays on disk

Keys, and any archive from v0.2.0, live in one private folder,
`~/Library/Application Support/WechatBridge`. Only your Mac user account can
open it, but the files are not encrypted. Anyone who can read the folder can
read your chat history.

- Keep FileVault (disk encryption) on, and do not share or upload the folder.
- Exclude the whole folder from backups. In System Settings, go to General >
  Time Machine > Options, or run
  `tmutil addexclusion "$HOME/Library/Application Support/WechatBridge"`.

### The master secret

When capture finds a passphrase that opens at least two of WeChat's databases,
setup saves it in `master_secrets.json` in the folder root (mode 0600). Unlike
a key in `keys.json`, it also opens databases that WeChat rebuilds or creates
later with the same passphrase. Protect it like `keys.json`. Only the CLI reads
it. If you delete the file, `verify-keys` stops deriving new keys, and
`keys.json` stays valid.

### Leftover key copies

Setup writes an extra copy of the raw database keys to
`setup/<plan>/captured.json`. Versions before 0.3.2 also wrote
`setup/<plan>/candidates.json`. Recovery deletes both every time it runs and
reports `"key_copies_removed": true`. If removal fails, setup still reports its
status, with `key_copies_removed` set to `false`. Setups from older versions
may have left these files. Run `setup recover --plan-id PLAN_ID` for that plan,
or delete the files by hand.

Versions before 0.3.0 left a disabled app copy (`WeChat.disabled`); `setup
recover` for that plan deletes it. Leave the rest of `setup/` in place until
`setup recover` has finished for that plan.

### The v0.2.0 archive

v0.2.0 kept a plaintext copy of your history in `archive.sqlite3`. The current
version never reads it. The archive is your own copy of that history, and it can
hold messages that WeChat no longer has. `archive-remove` deletes it after a
typed confirmation. Decide whether you still want that history first.

## Copies that Claude Code keeps

Claude Code saves some tool results to files: any successful MCP text result
longer than 50,000 characters, and every image a tool returns. They go in the
session's `tool-results` folder under `~/.claude/projects/`. That is outside
the bridge's private folder, so a backup tool can copy your messages and images
from there.

Keep the default `limit` (50 records) and `max_bytes` (1 MiB), and do not raise
`MAX_MCP_OUTPUT_TOKENS`; smaller results stay under the threshold more often.
Exclude `~/.claude/projects` from backups as well.

## Setup risk

Setup is the only step that interacts with WeChat. It copies `WeChat.app` into
the private folder, signs only the copy with a local ad-hoc signature, and
starts it under Apple's debugger (LLDB) for up to 150 seconds to read the
database keys from its memory. With copying, signing and clean-up, the whole
command can take several minutes. It then
closes and deletes the copy. The installed WeChat is never modified, and setup
does not use sudo.

That copy is a full WeChat client running against your real account data
folder. Like any WeChat client, it can write to that folder and can sync with
WeChat's servers. By running setup, you accept these risks:

- It may conflict with WeChat's terms of service, and Tencent could warn or
  restrict your account.
- Circumventing technical protections may be restricted by law where you live.
  Use it only on your own account and data.
- Copy the WeChat data folder before you start if you care about the data.
- The software comes with no warranty, as the MIT license says.

## Other people's data and legal status

Your chats hold other people's words and details. Use the tool on your own
history, and follow the laws and terms that apply to you. Wechat-MCP is
independent. Tencent and WeChat did not make it or endorse it, and "WeChat" is
a Tencent trademark.
