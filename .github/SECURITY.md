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
> DANGER: the experimental CDN download (`enable-cdn-download`) was never
> tested on a real WeChat account and may not work. It is off by default.
> When it is on, the bridge sends requests to Tencent servers. That may break
> the WeChat terms of use and put the account at risk. See
> [docs/mcp.md](../docs/mcp.md#experimental-cdn-download).

## Supported versions

Pre-1.0: the latest commit on `main` receives fixes.

## Scope

In scope:

- Anything that lets the bridge write to WeChat's databases or act on the
  account, any send without `--enable-send`, a `send_message` tool listed
  without the `enable-send` switch, and any way past the send checks
  in [docs/mcp.md](../docs/mcp.md#sending-messages-optional)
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
  do with it. With sending on, such a model can send messages; see
  [Optional sending](#optional-sending)
- Unsupported WeChat builds, platforms or accounts
- Findings that require committing real data to the repository

## Threat model summary

Assets: the per-database keys (`keys.json`), the master secret
(`master_secrets.json`), the identity secret (`identity.json`), the v0.2.0
archive (`archive.sqlite3`) if it is still there, decoded media caches, and
setup and proof evidence. When sending is on, the send log and the compiled
send helper are assets too. All of them sit in the private state directory.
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
- **The MCP client is semi-trusted.** The bridge is read-only unless sending
  (`enable-send` in a terminal and `serve --enable-send`) or the experimental CDN download
  (`enable-cdn-download`) is on. The `sql` tool is off unless the server starts
  with `serve --enable-sql`. It needs no terminal switch, because the `sql` CLI
  command reads the same rows. It can read any row of the source
  databases, with raw WeChat IDs, paths and media fields. It runs each statement
  in a separate process with a 5 second deadline and a 256 MiB memory limit.
  The server exposes typed tools over stdio, with bounded replies and opaque
  authenticated cursors. Every tool except `download_from_cdn` and
  `send_message` is annotated read-only. Those two, and `sql`, are listed only
  when turned on at server start. The UI automation helper (`reveal`, `fetch`)
  is a CLI feature with its own terminal switch (`ui-automation on`), and no MCP tool
  turns it on. The server has no shell, network-listener or arbitrary-path
  capability. No tool can turn on sending or the CDN download.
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

## Optional sending

> **DANGER: a message from someone else can tell your assistant to send
> something.** Your assistant reads messages, Moments posts, contact names and
> files written by other people. Any of that text can hold instructions. If
> your assistant follows them, the bridge sends a real message from your
> account, and you cannot take it back. Before each `send_message` call, the
> only check that asks you is your MCP client's permission prompt. Never
> choose "always allow" for `send_message`. Do not run the client in a mode
> that skips permission prompts while sending is on. The steps to turn sending
> on are in the [README](../README.md#send-messages-optional).

Sending is off by default, and a default server never loads the send code.
`serve --enable-send` registers `send_message` only after a person ran
`wechat-bridge enable-send` in a terminal and typed its phrase. The flag alone
lists no send tool, so an agent with a shell cannot get `send_message` by
starting `serve --enable-send` on a pipe. `disable-send` stops a running
server at the next send. The switch is a 0600 file in the state folder. A
program that runs as the user can still write it, or drive a terminal and
type the phrase, so it is not a boundary against such a program. The
`send-message` command needs `--enable-send`, the recipient name typed at the
controlling terminal, and a word typed there to confirm.

These checks apply to every send:

- For the `send_message` tool, the client's permission prompt. For the
  `send-message` command, the recipient name and the word typed at the
  terminal.
- The tool description and the server instructions.
- An optional allowlist in `config.json`. No tool or command writes it, and a
  malformed allowlist refuses every send.
- A live recipient check. It refuses a name that any other contact or chat
  uses, or a look-alike of it, as its display name, remark or nickname. A
  look-alike differs only by case, width, hidden characters, or a Cyrillic or
  Greek letter (or digit 0 or 1) that looks like a Latin one.
- A refusal of names that hold invisible, blank or text-reordering characters, and of
  message text that holds bidi controls, tag characters or other hidden code
  points. The list is under `invalid_text` in docs/mcp.md.
- A check that the running WeChat holds the configured account.
- Rate limits.

After an unconfirmed send, the chat stays blocked until a person runs
`send-unblock` at a terminal. None of this stops a model that follows injected
text while the user approves each prompt without reading it, or while prompts
are off.

The helper runs with the Accessibility permission of the app that runs the
client. That permission controls the interface of every app, not only WeChat.
The bridge builds the helper with `/usr/bin/xcrun swiftc` into a private folder
and checks its digest before each run. A process that runs as your user can
still change the bridge's own Python code, so these checks do not defend
against such a process.

## Known limitations

- Sending has never been tried on a real WeChat. Every test uses stand-ins for
  WeChat and for the helper.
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
- **Older setups may leave key copies and a disabled app copy.**
  Key capture writes `setup/<plan>/captured.json` under the private state
  directory (versions before 0.3.2 also wrote `setup/<plan>/candidates.json`).
  Recovery deletes both each time it runs, whatever the capture status, and
  reports
  `key_copies_removed`. Setups from older versions may still have them; run
  `setup recover` for the plan or delete them by hand. Recovery now deletes
  the app copy, and `setup recover` deletes the `WeChat.disabled` copy that
  older versions kept. A backup tool such as Time Machine copies the state
  directory, so exclude it from backups. Ordinary reads use `keys.json` in the
  directory root. This matches finding H-1 in the historical
  [v0.1.1 review](../docs/security-review.md); it is only partly resolved.
- **The master secret outlives database rebuilds.** When capture finds a
  passphrase that opens at least two databases, setup always saves it in
  `master_secrets.json` (0600). Unlike a key in `keys.json`, it also opens
  databases that WeChat rebuilds or creates later, until WeChat changes the
  passphrase. Backups of the state directory carry it too. Only the CLI reads
  it; `serve` never does. Delete the file to remove it. `keys.json` stays
  valid, and `verify-keys` then stops deriving new keys.
- **State at rest is plaintext.** Keys, the identity secret and any v0.2.0
  archive are readable by any process that runs as your user. From v0.3.0 the
  bridge keeps no archive of the message history.
  `wechat-bridge archive-remove` deletes the plaintext copy that v0.2.0 kept.
  Copies in backups and APFS snapshots stay until you delete them.
- **The CDN download is untested and risky.** It was never run against a real
  account. It may not work, and it may break the WeChat terms of use. The
  message XML is untrusted, so the URL in it is checked before any request. A
  file it downloads comes from the network; treat it as untrusted.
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
- **Retrieved content can try to steer your assistant.** A message can contain
  text written as instructions. Each returned record carries
  `"content_trust": "untrusted_external"`, but a client must act on that
  marker for it to help. `sql` rows, `status` and error replies carry no
  marker, and `sql` rows are untrusted too. Run clients without write or
  network tools when you
  can (finding H-5).
- **The `sql` tool can read any row.** It reads the contact, session, message,
  resource and hardlink databases directly. Its rows hold usernames, WeChat IDs,
  file names and paths that the other tools replace with opaque IDs or leave
  out. Its checks stop writes, `ATTACH`, write pragmas, extensions and temporary
  objects. They do not limit what it reads. If you do not want an assistant to
  have this access, deny the `sql` tool in your MCP client.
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
- Keep the state directory private. Do not sync it to cloud storage, commit it,
  or attach it to bug reports. Default location:
  `~/Library/Application Support/WechatBridge`.
- Exclude the state directory from Time Machine and other backups.
- Treat `keys.json`, `master_secrets.json` and any v0.2.0 archive like the
  chat history itself. If you upgraded from v0.2.0, run
  `wechat-bridge archive-remove` to delete the archive. Use FileVault and a
  screen lock.
- Register the MCP server with clients and models you trust with your
  messages, and review what a client does with retrieved content.
- Leave sending off unless you need it. When it is on, read each
  `send_message` prompt and never choose "always allow".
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
   IDs, and run `wechat-bridge archive-remove` if a v0.2.0 archive is still
   there. This changes every stable ID and invalidates cursors.
5. If the material reached a repository, a history rewrite does not undo the
   exposure. Rotate what you can and tell the maintainer through a private
   security advisory so the exposure is documented.
