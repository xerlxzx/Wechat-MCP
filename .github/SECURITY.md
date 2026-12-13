# Security policy for Wechat-MCP

Wechat-MCP handles private chat history and the encryption keys to the
databases that hold it. Report security issues through the private channel below.

## Reporting a vulnerability

**Do not open a public issue, pull request or discussion for a vulnerability.**

Report through GitHub private vulnerability reporting: open the repository's
**Security** tab and choose **Report a vulnerability**. No email address
accepts reports.

Include the affected version or commit, the macOS version and WeChat build, what
an attacker needs (a local user, malicious message content, a malicious MCP
client), reproduction steps that use **synthetic data**, and the impact you
observed.

**Never include real keys, message content, account identifiers, database
files, or unredacted diagnostics in a report.** If a report needs such
material, describe it. If you believe you exposed private data, treat the keys
and identity secret as compromised (see
[If private material leaks](#if-private-material-leaks)).

A volunteer maintains this project, with no bug bounty and no service-level
guarantee. The maintainer aims to respond within a reasonable time, plans a
fix or mitigation after triage, and credits reporters in the changelog unless
they ask otherwise.

> [!CAUTION]
> The experimental CDN download is untested and can put the account at risk.
> See [docs/privacy.md](../docs/privacy.md#cdn-download).

## Supported versions

Pre-1.0: fixes land on `main` and ship in the next release. Only the newest
release is supported; older versions get no backports.

## Scope

In scope:

- Anything that lets the bridge write to WeChat's databases or act on the
  account other than through `send_message` and `send-message`; a send of
  other text than the call gave, or to another chat than the one the
  conversation ID names; a send to a chat outside a valid allowlist; a send
  while sending is off (`disable-send`, `serve --read-only` or an unreadable
  switch file); a send that skips the `send-message` terminal question; a
  second press for one call; and any other way past the send checks in
  [docs/mcp.md](../docs/mcp.md#sending-messages)
- Leaks of keys, the identity secret, message content, identifiers or private
  paths into logs, errors, diagnostics, tracked files or the wheel
- A way to turn on the CDN download without the terminal phrase, or a way
  around its URL, DNS, redirect, size or file-write guards
- Escapes from the MCP surface: a write, `ATTACH`, extension load or temporary
  object through the `sql` tool, shell, path or network access,
  path traversal or symlink following in media resolution, bypass of size, count
  or time bounds, cursor forgery, or a cursor that reveals source table names
  or row numbers
- State-directory permission, atomicity or symlink-handling flaws
- Setup-lifecycle flaws that could terminate the wrong process, leave the
  installed app modified or unsigned, or leave a debugger attached
- Anything that lets the optional `reveal` helper type message text, set a
  value in WeChat, press more than the one control it checked, or close, move
  or raise a WeChat window
- Anything that lets `fetch` press a control other than the one download
  control it checked, press a message row, or press more than once per call
- Supply-chain issues in pinned dependencies or the SQLCipher build script

Out of scope:

- Weaknesses in WeChat itself, its encryption or its servers (report to the
  vendor)
- An attacker who already has your user account, full-disk access or root on the
  machine (they can read the files)
- Misbehavior of an MCP client or model that follows instructions embedded in
  messages. The bridge labels content as untrusted, and clients decide what to
  do with it. With sending on, such a model can send messages, and nobody is
  asked first. That is the documented design, with the limits in
  [Sending](#sending); a send that the checks should have refused is in scope
- Unsupported WeChat builds, platforms or accounts
- Findings that require committing real data to the repository

## Threat model summary

Assets: the per-database keys (`keys.json`), the master secret
(`master_secrets.json`), the identity secret (`identity.json`), the v0.2.0
archive (`archive.sqlite3`) if it is still there, decoded media caches, and
setup and proof evidence. When sending is on, the send log and the compiled
send helper are assets too. All of them sit in the private folder.
The read tools read WeChat's databases at call time and keep their caches of
message data in memory only; the schema of each database (table names and
definitions, no message data) is saved in `adapter-schemas.json`. While the
server runs, it keeps the verified keys in memory and
its read-only database connections open. A read call writes no message data to
disk. A read-only open of a WeChat database can make SQLite create or update its
`-wal` and `-shm` companion files, but WeChat's `.db` files never change.

Trust boundaries and assumptions:

- **The local user owns the account.** The tool assumes the person running it
  owns the WeChat account and the Mac. State files carry owner-only modes
  (0700/0600) and sit unencrypted on disk, so FileVault and backup hygiene
  matter.
- **Source data is untrusted input.** Database rows, protobuf and XML fields and
  media files come from other people. Parsers are bounded, pinned to the
  tested build's schema, and fail closed. An unlisted build runs only when its
  interpreted schema matches a recorded one. The bridge never executes or
  interprets message text as instructions.
- **The MCP client is semi-trusted.** The bridge only reads, except for
  sending and the experimental CDN download (`enable-cdn-download`). Sending
  is on by default and asks nobody; `serve --read-only` or `disable-send`
  turns it off. The `sql` tool is off unless the server starts
  with `serve --enable-sql`. It needs no terminal switch, because the `sql` CLI
  command reads the same rows. It can read any row of the source
  databases, with raw WeChat IDs, paths and media fields. It runs each statement
  in a separate process with a 5 second deadline and a 256 MiB memory limit.
  The server exposes typed tools over stdio, with bounded replies and opaque
  authenticated cursors. Every tool except `download_from_cdn` and
  `send_message` is annotated read-only. `send_message` is listed unless
  sending is off at server start; `download_from_cdn` and `sql` are listed
  only when turned on at server start. The UI automation helper (`reveal`, `fetch`)
  is a CLI feature with its own terminal switch (`ui-automation on`), and no MCP tool
  turns it on. The server has no shell, network-listener or arbitrary-path
  capability. No tool can turn on sending again after `disable-send`, turn on
  the CDN download, change the allowlist or lift a send block.
  The client and its model see whatever the client retrieves.
- **Setup is a privileged, explicit step.** Key capture runs an ad-hoc-signed
  copy of the app under LLDB. The copy keeps the original app's entitlements
  and no others, and setup checks this before it starts the copy. Recovery
  deletes the copy after every capture. Setup never re-signs the installed
  bundle, needs no sudo or SIP change, and passes no key on a command line.
  See [docs/setup.md](../docs/setup.md).
- **No network egress at runtime by default.** The optional, checksum-verified
  SQLCipher source download in `scripts/build_sqlcipher.py` is one network
  access. The experimental CDN download is the other. It is off until the
  person types a phrase in a terminal. When on, it sends a GET request only to
  an `https` host under `cdn.weixin.qq.com`, pins the checked DNS answer,
  refuses private and local addresses, redirects, proxies and cookies, caps the
  size and time, and writes a new 0600 file only.

Known limits:

- Key verification proves a schema read, not full-page integrity.
- Source reads happen per database. No atomic account-wide snapshot exists, so
  one page can hold rows read a moment apart.
- The bridge cannot stop a trusted client from exfiltrating what it may read.

Details: [docs/architecture.md](../docs/architecture.md) and the invariants in
[CONTRIBUTING.md](CONTRIBUTING.md#invariants-you-must-not-break).

Review history: [docs/security-review.md](../docs/security-review.md) is a
security review of v0.1.1 and is historical. It predates the `sql` tool, live
reads, sending, the CDN download, UI automation and the master secret, and some
of its "verified safe" statements no longer describe the code. This file is the
current policy. Where this file cites a finding such as H-1 or H-5, only that
finding's description comes from the review.

## Sending

> **DANGER: a message from someone else can tell your assistant to send
> something.** The user-facing warning is in
> [docs/privacy.md](../docs/privacy.md#sending), and the steps to turn sending
> off are in [docs/features.md](../docs/features.md#sending).

Sending is on by default. `serve` registers `send_message` unless it runs with
`--read-only` or sending is off in the state folder. `disable-send` writes the
switch file with `"enabled": false`; a server that is already running then
refuses each send, and `serve` lists no send tool. A switch file that cannot
be read as the switch, a switch path that is not a regular file (a link, a
folder, a pipe), or a state folder that cannot be read, counts as off.
`enable-send` turns sending on again after a typed phrase in a terminal. A
read-only server never loads the send code. The switch is a 0600 file in the
private folder. A program that runs as the user can still write it or delete
it, and no file means sending is on, so it is not a boundary against such a
program.

No person is asked before a send of the `send_message` tool. The assistant
decides when to call it, and a call that passes the checks sends at once.
The `send-message` command is different: a person types the recipient name
and the word `send` at the controlling terminal.

The checks of every send, in the order of
[docs/mcp.md](../docs/mcp.md#order-of-the-checks):

- The text: at most 2000 characters, with no bidi control, tag character or
  other code point that can hide or reorder text. The list is under
  `invalid_text` in docs/mcp.md.
- The switch, read at every call, and the optional allowlist in
  `config.json`. No tool or command writes the allowlist, and a malformed one
  refuses every send.
- A live recipient check in the databases. The conversation ID must name one
  chat of the configured account, with a name and a kind. It refuses a name
  that any other contact or chat uses, or a look-alike of it, as its display
  name, remark or nickname in the databases. A chat that WeChat shows under a
  title the databases do not hold is not counted here; the message check of
  the window step covers it. A look-alike differs only by case, width, hidden
  characters, or characters that the Unicode confusables data (UTS #39) lists
  as looking the same, such as a Cyrillic or Greek letter or the digit 0 or 1
  for a Latin letter. `recipient_name` must equal the display name exactly. Names
  with invisible, blank or text-reordering characters are refused.
- When the call gives `context_message_id`, that message must be in the same
  chat.
- One send at a time, one every 3 seconds, 30 per hour, the same text to the
  same chat once in 10 minutes, and a block on a chat after an `unconfirmed`
  result.
- A check that the running WeChat holds the configured account's databases.
- The window: the helper opens the chat by name, and the window title and the
  group or direct label must match before the text is written and before
  Send is pressed. The open chat must also show a proof text: a recent text
  message that the databases hold for this conversation and for no other. A
  conversation without one is refused before the window is used.

After the lock wait, before the text is written and right before Send is
pressed, the bridge reads the recipient from the databases again and then
checks that the client still waits for the call,
that sending is still on, that the allowlist still holds the chat, and that
the chat still resolves to the same unique name and kind. A refusal at the
last check takes the text back out of the chat and leaves the chat unblocked.
The window steps use only the name, kind and text read for the call.

`send_message` is annotated `destructiveHint` and `openWorldHint`, so a
client can show its own permission prompt. That prompt depends on the client
and its settings, and no client prompt has been verified.

### Threat model for sending without a person

These are outside what the bridge can stop. They are the documented design,
not vulnerabilities:

- Prompt injection: messages, Moments posts, contact and group names and
  files come from other people. Text in them can tell the assistant to send
  something. The bridge never sees the user's words, and no person stands
  between such an instruction and a send. The tool description and the server
  instructions tell the assistant to send only what the user asked for; the
  bridge cannot enforce that.
- Another real chat: a call that gives another chat's valid ID with that
  chat's own display name passes every check, and the message goes there.
  `context_message_id` (optional) and the result, which names the chat,
  reduce this. With no allowlist (the default), nothing on the server limits
  which chat a call names. The allowlist is the only setting that limits
  which conversations a send may name. It does not check the window, which
  the helper matches by title, kind and a proof text, and a program that
  runs as the user can edit `config.json`.
- A process of the same macOS user: the switch is a 0600 file in the
  private folder. A program that runs as the user can delete it, and no file
  means sending is on. Such a program can also edit `config.json`, lift a
  block, change the bridge's own Python code, or fake a terminal for
  `send-message`.
- An assistant with a shell or screen control: an MCP client that also
  gives the assistant a shell or control of the screen on the same Mac lets
  it run `wechat-bridge` itself or work the WeChat window directly, without
  the bridge and its checks. Read-only mode does not stop that.
- The window match: the helper matches the WeChat window by display name,
  the group or direct label and a proof text. WeChat shows some chats under
  a title that the databases do not hold (a group with no stored name, a
  system chat), so a title and a kind can fit a second chat, and the count
  of holders of a name does not see it. The proof text tells the two apart.
  Its limits: a label that WeChat makes itself for a bubble that is no text
  message (a fixed word for an image, a line built from several stored texts
  for a link, a reply or a call) and that equals the text; the scroll to the
  end of the chat, which the helper does with the mouse wheel because WeChat
  gives no scroll position, and which has not run on a chat with unread
  messages; and a message that WeChat shows and the databases do not hold
  yet. See the known limits in
  [docs/mcp.md](../docs/mcp.md#known-limits).
- No allowlist by default: a missing `send_allowed_conversations` key means
  every chat can be reached. Within the rate limits, an assistant that
  follows injected text can send up to 30 messages of up to 2000 characters
  in an hour, to any chat.
- A late cancel: a client cancel that arrives after the last check does not
  stop the press. The message may be sent and the client gets no result.
  Only the 10-minute duplicate rule (same text, same chat) blocks a retry.

Read-only mode and the allowlist are the two controls a person has. To keep
an assistant from sending on its own, set an allowlist with the few chats you
accept (the key `send_allowed_conversations` in `config.json`; see
[docs/mcp.md](../docs/mcp.md#allowlist)), or run the bridge read-only.

The result of a send names the chat that got the message
(`conversation_id` and `recipient`, marked `content_trust:
"untrusted_external"`).

After an unconfirmed send, the chat stays blocked until a person runs
`send-unblock` at a terminal.

The helper runs with the Accessibility permission of the app that runs the
client. That permission controls the interface of every app, not only WeChat.
The bridge builds the helper with `/usr/bin/xcrun swiftc` into a private folder
at the first send and checks its digest before each run. A process that runs
as your user can still change the bridge's own Python code, so these checks do
not defend against such a process.

## Known limitations

- No message has been sent to a real WeChat account, and the account check
  has never run against one. Every send test uses synthetic databases and a
  stand-in for WeChat and the helper. Of the helper, only the steps that
  read the window and open a chat ran against a real WeChat; see
  [docs/compatibility.md](../docs/compatibility.md#test-status).
- No person is asked before a send of the `send_message` tool. Text in
  messages can steer an assistant into a send, and a call that names another
  real chat with its own ID and name sends there. Only an allowlist bounds
  the recipient.
- An assistant with a shell or screen control on the same Mac can work
  WeChat without the bridge.
- Any program that runs as the same macOS user can delete the switch file,
  and no file means sending is on.
- The helper finds the chat in the WeChat window by its display name. The
  bridge checks that the name is unique in the databases right before, and
  that the open chat shows a recent text message that only this conversation
  holds. A chat with no such message cannot be sent to. The check does not
  cover a message that WeChat shows and the databases do not hold yet.
- The helper finds the open chat by its title label in WeChat's Accessibility
  tree. If your WeChat build hides that label, the helper refuses every send.
- A send brings WeChat to the front and moves the mouse. Keys you type in
  another app at that moment can land in WeChat.
- A program that controls a pseudo-terminal can type the recipient name and
  the `send` or `unblock` answer for the terminal commands.
- The bridge refuses message text with zero-width and invisible characters,
  including the zero-width non-joiner, so some Persian or Indic spellings
  cannot be sent.
- Emoji newer than the Unicode version of the bundled Python are refused as
  unassigned.
- The typed confirmation for `archive-remove` stops MCP tools and agents that
  only use MCP tools. A program that controls a pseudo-terminal and runs as the
  same user can type `delete` for you.
- The typed terminal confirmation for `enable-cdn-download` and for
  `--allow-unvalidated-build` stops MCP tools and agents that only use MCP
  tools. It does not stop another program that runs as the same user. That
  program can fake a terminal or write `cdn-download.json` itself.
- The check that WeChat holds the configured account has not been tested
  against a running WeChat.
- **Older setups may leave key copies and a disabled app copy.** Details and
  the recovery step are in
  [docs/privacy.md](../docs/privacy.md#leftover-key-copies). This matches
  finding H-1 in the historical [v0.1.1 review](../docs/security-review.md); it
  is only partly resolved.
- **The master secret outlives database rebuilds.** It also opens databases
  that WeChat rebuilds or creates later, and only the CLI reads it. See
  [docs/privacy.md](../docs/privacy.md#the-master-secret).
- **State at rest is plaintext.** Keys, the identity secret and any v0.2.0
  archive are readable by any process that runs as your user. Backups and
  APFS snapshots keep their own copies. See
  [docs/privacy.md](../docs/privacy.md#what-stays-on-disk).
- **The CDN download is untested and risky.** The message XML is untrusted, so
  the URL in it is checked before any request. A file it downloads comes from
  the network; treat it as untrusted. See
  [docs/privacy.md](../docs/privacy.md#cdn-download).
- `ui-automation on` asks for a typed phrase in a terminal. While the helper
  is on, any program that runs as the user can run `reveal` and `fetch`
  without a prompt. Tool results do not name these commands. Before any step,
  both refuse a chat name that another contact or chat also has, or that
  holds a character that can hide or reorder text.
- `fetch` is untested on a real WeChat. Its download control labels
  (`Download`, `下载`) are not verified. Run `fetch --dry-run` and
  `ui-automation probe --chat` first on a new build.
- `fetch` marks the chat read in WeChat, because it opens the chat. It leaves
  the chat window open on the WeChat Space.
- `fetch` and the `offspace` path of `reveal` never raise or activate WeChat.
  WeChat or macOS can still bring WeChat to the front after a press. The
  result then reports `focus_changed` true, and the helper presses nothing
  more.
- `fetch` gives WeChat only the chat name. It stops before any press when
  another contact or chat has the same name, or a look-alike of it, as
  display name, remark or nickname, or when the name holds a character that
  can hide or reorder text.
- `fetch` matches the file row by file name. Two files with the same name in
  the loaded messages stop it, but a file with the same name and other content
  can be the one it finds. The live read afterwards checks size and digest
  against the message, so a wrong file is never reported as downloaded.
- **Retrieved content can try to steer your assistant.** Returned records carry
  `"content_trust": "untrusted_external"`, but a client must act on it for it
  to help, and `sql` rows, `status` and error replies carry no marker. See
  [docs/privacy.md](../docs/privacy.md#prompt-injection) (finding H-5).
- **The `sql` tool can read any row.** Its checks stop writes, `ATTACH`, write
  pragmas, extensions and temporary objects. They do not limit what it reads.
  See [docs/privacy.md](../docs/privacy.md#the-sql-tool). To deny the access,
  deny the `sql` tool in your MCP client.
- The Moments tools read `sns/sns.db` and show your friends' posts, likes and
  comments to the assistant. For a post they return its text, the venue name
  and city, the image and video count with width and height, and the names of
  the people who liked or commented. The venue name can point to a home or a
  small place. The tools never return media URLs, media keys, tokens, hashes,
  file sizes, coordinates or street addresses, and they fetch nothing from the
  network. The `sql` tool does not read `sns.db`. All of this text comes from
  other people and can hold instructions. With sending on, it is a source of
  prompt injection like any message. If you do not want an assistant to read
  Moments, deny `list_moments`, `get_moment` and `list_moment_notifications`
  in your MCP client.

## Your responsibilities as a user

- Run the tool on your own account and computer, where you have permission to.
- Keep the private folder out of backups and cloud sync, and treat
  `keys.json`, `master_secrets.json` and any v0.2.0 archive like the chat
  history itself. Never commit it or attach it to bug reports. Use FileVault
  and a screen lock. See
  [docs/privacy.md](../docs/privacy.md#what-stays-on-disk).
- The v0.2.0 archive is your own copy of your history. `archive-remove` deletes
  it after a typed confirmation, so decide whether you still want that history
  first.
- Register the MCP server with clients and models you trust with your
  messages, and review what a client does with retrieved content.
- Turn sending off (`serve --read-only` or `disable-send`) unless you need
  it. When it is on, set an allowlist with the chats you accept, keep your
  client's permission prompt on for `send_message` if it offers one, and
  check the chat that each send result names.
- Review diagnostic output before you share it. Diagnostics are redacted
  aggregates by design, and only `search` and MCP results carry personal
  content.
- Respect the privacy of the people in your chats and the law that applies to
  you.

## If private material leaks

1. Stop the server and any MCP clients.
2. Remove the leaked material from wherever it was published, and assume
   someone copied it.
3. WeChat's databases own the database keys, and this tool cannot rotate them.
   Treat the chat history in the affected account as exposed, and review your
   account-security options with WeChat.
4. If the identity secret leaked, delete `identity.json` to change derived
   IDs. This changes every stable ID and invalidates cursors. If a v0.2.0
   archive is still there, decide whether to run `wechat-bridge archive-remove`
   (see Your responsibilities as a user).
5. If the material reached a repository, a history rewrite does not undo the
   exposure. Rotate what you can and tell the maintainer through a private
   security advisory so the exposure is documented.
