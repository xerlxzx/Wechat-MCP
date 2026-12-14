# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims
to follow [Semantic Versioning](https://semver.org/) once it reaches 1.0.

## [Unreleased]

## [0.4.0] - 2026-12-14

Sending is on by default in this release, and the bridge asks nobody before
a send: when the assistant calls `send_message` and the recipient checks
pass, the message goes out. `serve --read-only` and `disable-send` keep the
bridge read-only. Reads are faster on large accounts, and message and
attachment IDs change once. `main` and the `v0.4.x` tags are the stable
channel. 0.3.2 stays available as the legacy release on the `legacy/v0.3.2`
branch and gets no further changes.

Sending was tested with synthetic databases and a simulated WeChat window.
On 14 December 2026 the release candidate sent one text message on a real
account (WeChat 4.2.1, English interface), to the account's own File
Transfer chat. The account check, the open under the chat's interface
label, the proof check, the write and the press all ran; the result was
`sent`, and the database held exactly one copy of the text. No group and
no other chat was sent to.

### Upgrading from 0.3.2

- `serve` lists `send_message` unless the server runs in read-only mode. An
  existing client configuration that runs `serve` gets the send tool after
  the upgrade with no further step, and the assistant can send without
  asking anyone. For the old behaviour, run `wechat-bridge disable-send`
  once, or add `--read-only` after `serve`.
- Switch files written by 0.3.x keep their meaning: after `disable-send` the
  bridge stays read-only, and after `enable-send` sending stays on.
- `serve --enable-send` and `send-message --enable-send` are accepted and
  ignored, so a client configuration from 0.3.2 still starts.
- `status.read_only` is `false` by default, and `status.send` has other
  fields. A script that reads `status.send.serve_flag` or
  `status.send.turned_on` must read `status.send.enabled` and
  `status.send.reason`.
- Every message and attachment ID changes once. Read the IDs again after
  the upgrade.
- `get_messages`, `search_messages`, `recent_messages`, `get_context`,
  `list_attachments` and `list_missing_attachments` return a compact shape
  by default (breaking): conversation and sender IDs move to the page's
  `ids` table under short aliases, and some fields are left out. Pass
  `detail: "full"` for the 0.3 shape.
- `list_moments` returns 20 posts per page by default instead of 50, and a
  `list_moments` cursor from 0.3 that was made without `limit` returns
  `invalid_cursor` (breaking).
- `list_attachments` lists the newest message first, then attachment ID, and
  messages with the same time can come in another order than in 0.3.2.
- To keep the behaviour of 0.3.2, pin the install to `v0.3.2`.

### Added

- `serve --read-only` starts a server without `send_message`; it does not
  load the send code.
- `send_message` takes an optional `context_message_id`: the full ID of the
  message that the send answers. The send is refused with the new code
  `refused_context_mismatch` (`fix_request`) unless that message is in the
  same conversation. An unknown message returns `message_not_found`, a
  message ID from 0.3 or an ID of a length no message ID has `invalid_id`,
  and a malformed ID `invalid_arguments`.
- The result of a send (`sent` and `unconfirmed`) also holds
  `conversation_id`, `recipient` (`display_name` and `kind`) and
  `content_trust: "untrusted_external"`, so the assistant can tell the user
  which chat got the message.
- The count of look-alike names uses the Unicode confusables data (UTS #39,
  version 18.0.0), with a small table of Cyrillic and Greek letters on top, in
  place of that table alone, so look-alikes from Armenian, Cherokee and the
  other listed scripts make a recipient ambiguous too, and so does `rn` for
  `m`. Greek nu and upsilon also count as `v` and `u`, as in the standard.
  Every pair that 0.3.2 counted still counts. The data ships in the package
  under the Unicode License V3 (see `THIRD_PARTY_NOTICES.md`), and the bridge
  checks the file against its SHA-256 when it reads it.
- After the wait for the send lock, again before the text is written into the
  chat and again right before Send is pressed, the bridge reads the recipient
  from the databases and then checks that the client still waits for the call,
  that sending is still on, that the allowlist still holds the chat and that
  the chat still resolves to the same unique name and kind. A cancelled call
  returns `send_cancelled`, a chat with a new name or kind
  `refused_state_changed`, and a chat whose name is now shared, missing or
  gone `refused_recipient_ambiguous`, `refused_recipient_unnamed` or
  `conversation_not_found`. A refusal right before the press takes the text
  back out of the chat and leaves no block.
- A send needs proof of the open chat. Before the helper writes the text,
  and again before it presses Send, the chat in the WeChat window must show
  a proof text: a recent text message that the databases hold for the named
  conversation and for no other. WeChat shows some chats under a title that
  the databases do not hold, such as a group with no stored name, so a title
  and a kind could fit a second chat, and the count of look-alike names did
  not see it. 0.3.2 has this weakness. Two new codes:
  `refused_recipient_unverifiable` (`ask_user`) when the conversation has no
  proof text, in which case the window is not used, and
  `refused_chat_unverified` (`stop_and_report`) when the open chat shows
  none. A chat with no message, or one whose newest 12 messages are
  all pictures, files, texts under 4 characters or texts that other chats
  hold too, cannot be sent to until it gets a text message of its own.
  Notices and pats do not count toward the 12. The steps that open the
  chat, write the text and press Send each scroll the chat to its newest
  message with the mouse wheel first. One scroll took 1.1 to 1.3 seconds in
  runs on WeChat 4.2.1, so a send takes about 3.5 seconds longer (an
  estimate; no send was timed). A row of another chat that the bridge
  cannot read (over 1 MiB, an unknown compression, markup that the XML
  parser refuses) stops every proof text while it is recent, so no send
  goes out; the call returns that row's code (for example `malformed_xml`)
  with `stop_and_report`.
- A chat that WeChat lists under another name than its display name (a
  remark, a nickname, or "File Transfer" for `文件传输助手` in English) is
  opened under that name, when no other contact or conversation holds it or
  a look-alike of it. Before, such a send stopped with
  `refused_chat_not_in_list`. The proof text still decides which chat is
  open. `recipient_name` may also be one of these names; before, it had to
  be the display name.
- The helper notes on its error output that it starts the press. A run
  that ends with no reply before that note (a crash, or the time limit,
  for example during the scroll) is a refusal: the text is taken back out
  and the chat is not blocked. After the note, such a run is still
  `unconfirmed` and blocks the chat. The rule and its limits are in
  [docs/mcp.md](../docs/mcp.md#order-of-the-checks).

### Changed

- Sending is on by default (breaking). No switch file means on;
  `disable-send` turns it off for `serve` and for `wechat-bridge
  send-message`, also in a server that is already running; `enable-send` (a
  typed phrase in a terminal) turns it on again, and a server that started
  without the tool needs a restart. A switch file or state folder that
  cannot be read, or a switch path that is not a regular file (a link, a
  folder, a pipe), counts as off (`switch_unreadable`). Any program that runs as the same user can
  delete the switch file, and no file means on.
- No person is asked before a send of the `send_message` tool. The bridge
  checks that the ID names one chat, that the name matches it exactly and no
  other contact or chat has a look-alike of it, and that the WeChat window
  shows that chat. It never sees the user's words: a call that names another
  real chat with that chat's own ID and display name sends there. The
  allowlist (`send_allowed_conversations` in `config.json`) is the only
  setting that limits which chats a send may name, and no allowlist exists by
  default: within the rate limits, an assistant that follows injected text can
  send up to 30 messages of up to 2000 characters in an hour to any chat. A
  client cancel that arrives after the last check does not stop the press. The
  text rules, the limit values (3 seconds, 30 per hour, 10 minutes), the
  duplicate rule, the `unconfirmed` block and the window checks are the same
  as in 0.3.2.
- Every refusal after the chat was opened in the WeChat window counts toward
  the 3-second interval and the hourly limit, whatever its code, and so does
  a call that an interrupt or an unexpected error ends after that point. In
  0.3.2 only codes that start with `refused_` counted.
- `wechat-bridge send-message` needs no flag. It keeps its question at the
  terminal and refuses with `send_disabled` after `disable-send`.
- `status.read_only` is `false` and `read_only_exceptions` is `["send"]`
  while `send_message` is listed. `status.send` is `{"enabled", "reason"}`
  plus the allowlist and blocked counts while sending is on; `reason` is one
  of `default`, `turned_on`, `turned_off`, `read_only_flag`,
  `switch_unreadable` or `restart_needed`. The fields `serve_flag` and
  `turned_on` are gone.
- The help text of `send_disabled` names `wechat-bridge enable-send` and a
  start without `--read-only`. `refused_recipient_mismatch` says to take the
  ID and the name from one result and to ask the user when more than one
  chat fits. `send_cancelled` means that the client cancelled the call or
  disconnected before the press (and, for the terminal commands, that the
  person did not type the word).
- The helper program for the WeChat window is compiled at the first send
  instead of at server start, so a server that only reads never runs the
  compiler. Without the Apple Command Line Tools the first send returns
  `send_helper_unavailable`. `send-message` builds the helper before it asks.
- Message and attachment IDs are self-locating: a lookup by ID reads one row
  and no ID index is built. Every message and attachment ID changes once. An
  ID from 0.3 returns `invalid_id` with the reason `id_from_older_version`,
  and a 0.3 cursor that holds such an ID returns `cursor_expired`. Read the
  IDs again after the upgrade.
- `list_attachments` lists the newest message first, then attachment ID. A
  later page reads only the message tables near its place. Messages with the
  same time can come in another order in `get_messages`, `recent_messages`,
  `list_missing_attachments` and search results, because the order of equal
  times follows the new IDs. On a synthetic account with many chats the
  first page took about 0.8 s of CPU time instead of 1.9 s in 0.3.2, a lookup
  by attachment ID in a new process 0.2 s instead of 1.8 s, and 41 pages 1.5 s
  instead of 7.4 s. On a synthetic chat of 1 million messages the first page
  took 0.4 s instead of 4.6 s.
- On a large account, any page of `list_attachments` without `message_id`
  or of `list_missing_attachments` can return `index_building` while it reads
  message tables that the server has not kept yet: in a new process, with a
  cursor from another process, or after WeChat adds, removes or changes an
  attachment row of a table, or changes or deletes its newest message. Repeat
  the same call: each
  call keeps the tables it read and goes on from there. Other new messages
  leave the kept tables as they are. A call that runs out of time after it
  read every table it needed returns `call_timeout`. When a database changes
  between pages in a way its file size and time do not show, the call returns
  `source_changed`, which the server retries. After a write to a database,
  the server compares a checksum of the attachment rows of each kept table,
  so a new, deleted or changed attachment row below the newest message also
  makes that table be read again; the other tables stay kept. This check
  costs time on a large table: on a synthetic table of 1 million rows, a page
  after a write to its database took about 0.32 s of CPU time instead of
  0.09 s in 0.3.2, and on 3 million rows about 0.9 s instead of 0.09 s.
- Known limit: a `list_attachments` or `list_missing_attachments` page that
  must read one message table of more than about 12 million rows can return
  `query_timeout` on every call. `get_messages` on such a chat already fails
  at about the same size. The size is an estimate from tables of 1 and 3
  million rows.
- Known limit: a message or attachment ID names its database by 4 bytes of a
  hash. When two message databases of one account share these 4 bytes (about
  1 chance in 4 billion for each pair of databases), a row of one and the row
  of the other with the same table and row ID get the same ID, and a lookup
  by that ID returns the row of the first database. Both rows belong to the
  same chat. The bridge does not detect this case.
- Known limit: in a chat of about 20,000 messages or more, a write that
  changes only the time of an older attachment message and leaves its
  `sort_seq` as it was is not seen until a page reads that chat again. In
  every WeChat 4.x message row checked, `sort_seq` is derived from the time,
  and a change of both values is seen. A smaller chat is checked with the
  time itself. A checksum read that fails makes that chat be read again; it
  does not fail the call.
- Later pages of `list_attachments`, `list_missing_attachments`,
  `get_messages`, `get_context`, `recent_messages` and the message-scan
  search no longer sort a message table again for every page while its
  database has no new commit. The server keeps the sorted keys that it read
  (at most 200,000, about 4 MB) and checks SQLite's data version before it
  uses them. A page sorts a table again only when it passes the end of the
  kept keys: the first read of a table keeps 200 keys, and each later read
  2,000 (200 when the last read took more than half of the statement time
  limit). With 50 messages per page, an oldest-first `get_messages` walk
  sorts on page 1, on page 4 and then on one page in 40. After a commit to
  that database, the next page sorts the tables it needs again, as before. On
  a synthetic chat of 1 million messages, 46 pages of `get_messages` took
  about 1.0 s of CPU time instead of 12.1 s in 0.3.2.
- `get_messages`, `search_messages`, `recent_messages` and `get_context` return
  a compact shape by default: conversation and sender IDs are written once per
  page in the page's `ids` table, under an alias made from the ID (`c` or
  `u` and its first 8 hex characters, such as `c3e26f7a1`). An ID has the
  same alias on every page, except a page where two IDs share those
  characters; there both aliases get longer. The
  per-item `source` block is left out. `conversation_names` maps each
  conversation alias to its display name, and the page carries
  `content_trust: "untrusted_external"` because those names are external
  text. `detail: "full"` returns the 0.3 shape. Pass full IDs to tools, never
  aliases. On the synthetic account a default page of 50 messages is about
  17.5 KB instead of 42.0 KB in 0.3.2.
- `list_attachments` and `list_missing_attachments` return a compact page by
  default too. Attachment and message IDs stay whole; null fields and the
  fields that `availability` summarizes (`mapping_provenance`,
  `declared_local`, `verification_status`) are left out; missing items name
  their conversation and sender by alias. `detail: "full"` returns the
  previous shape. On the synthetic account a default page of 50 attachments
  is about 19.4 KB instead of 24.8 KB in 0.3.2.
- Every tool error also carries a fixed `message`, and a `fix_command` when a
  terminal command fixes the state. The text of an error reply is about 40 to 160
  bytes larger than in 0.3.2.
- Every tool argument has a description in the input schema. The schemas no
  longer carry the `title` that the SDK made from each argument name. A rule
  that links two arguments (for example `before` + `after` at most 100) is
  stated at each of them. Measured as the size of the `tools/list` reply and
  of the server instructions over stdio: a default server (15 tools, with
  `send_message`) sends about 17.3 KB and 1.5 KB, a `serve --read-only`
  server (14 tools) about 15.4 KB and 0.8 KB, and 0.3.2 sent 12.3 KB and
  0.5 KB. About 0.7 KB of the difference is the `detail` argument.
- Message and attachment IDs are longer than in 0.3 (74 to 92 and 76 to 126
  hex characters instead of 64), so with `detail: "full"` a page of 50
  attachments is about 6% larger than in 0.3.2.
- `list_moments` returns 20 posts per page by default instead of 50, and
  `status.limits` reports it as `moments_default_records`. A `list_moments`
  cursor from 0.3 that was made without `limit` returns `invalid_cursor`.
- The server keeps one live source open for the whole process instead of
  opening it again for every call. Before each call it checks the database
  files, the saved keys, the private state, the installed build and the schema
  version of every open connection. A difference opens a fresh source, so a new
  chat, shard or replaced database still shows on the next call; the fresh
  source keeps the connections of files that did not change. A source that
  found a database busy or unreadable is not kept, so the next call checks the
  keys again; while a database stays unreadable, each call opens a fresh
  source, as 0.3.0 did. On a synthetic account with many chats a repeated
  call took 2 to 4 ms of CPU time instead of 50 to 100 ms in 0.3.2.
- The in-memory schema cache keys on the schema version, not on the size and
  time of the `-wal` file, so a new message no longer causes a schema
  inspection.
- While the server runs, the verified keys stay in memory and the read-only
  connections stay open, also while the server is idle. When WeChat quits
  during that time, SQLite keeps its `-wal` file instead of deleting it; the
  next connection that opens the database reads it (standard SQLite
  behaviour, not yet tested with a real WeChat quit and restart). A database
  file that WeChat deletes or replaces keeps its disk space until the next
  call. On the synthetic accounts a server that is idle after one call used
  the same memory as 0.3.2, within 1 MB.
- A search keeps its place in WeChat's text index also when its filters (for
  example one conversation) drop the newest rows, so after a new message it
  reads only the rows added since. On a synthetic account with many chats,
  with the other changes of this release, a search in one chat after a new
  message took about 31 ms instead of 307 ms in 0.3.2. When WeChat
  deletes the newest index row (for example a recalled message), a new row can
  take its rowid; the search then sees that the row at its place changed and
  reads the index again, where 0.3.0 could miss the new row.
- A new message no longer rebuilds the conversation list. The list is built
  again only when a chat is added, removed or moved in WeChat's session table,
  or when the contacts change; unread counts and times are read on each call
  as before. The `observed_at` in each conversation's `sources` is the time
  of that build, so it can be older than the call. On a synthetic account
  with many chats, with the other changes of this release,
  `list_conversations` after a new message took about 96 ms instead of 228 ms
  in 0.3.2.
- A new process reuses the schemas saved in `adapter-schemas.json` while the
  database file and its schema version are unchanged, instead of inspecting
  every database again. Each entry of that file now also holds the database's
  salt, device, inode and schema version, and a SHA-256 of its table names and
  definitions, which is read and compared before an entry is used (a schema
  version can repeat after a lost `-wal` file); earlier versions still read
  the file. On a synthetic account with many chats, with the other changes
  of this release, the first `list_conversations` call of a new process took
  about 0.2 s instead of 0.8 s in 0.3.2. The first start after the upgrade, or after an
  earlier version wrote the file, inspects once and saves the new entries; if
  that write fails (for example on a full disk), the call fails with
  `state_write_failed`, as 0.3.0 did after a schema change.
- Search lets SQL drop the text index rows that cannot match before Python
  reads them. SQL keeps a row only when it holds a literal form of one query
  character: that character or a code point whose normalized form contains
  it. On a synthetic chat of 1 million messages the first search of a
  process took 4.3 s in one call instead of 8.9 s in two calls in 0.3.2; on a
  synthetic account with many chats, 1.2 s instead of 2.6 s. Results are the
  same.
  The table of these forms costs about 0.15 s and 8 MB to build once per
  process. A search with fewer than 20,000 index rows to read does not build
  it; while the table does not exist, such a search reads as in 0.3.0.
  A row longer than 16 KiB divided by the number of literal forms skips this
  check and goes to Python as before, so the check scans at most about 16 KiB
  of each row, however many forms the query has (most Latin letters have 40
  to 125). When SQL does this check, an index row that is not valid UTF-8
  stops a search only when it holds such a form or is longer than that limit;
  a search without the check stops on such a row, as in 0.3.0.
- A new process opens each database once: the connection that checks a
  database's key also reads its schema and serves the reads. Before, every
  database was opened again after its key check, so SQLite read each schema
  twice. An oldest-first page of messages reads each message table once
  instead of twice. The lists of message tables and shards are built once for
  each source instead of on every call, contact and conversation records are
  copied without a JSON round trip. Results are the same. On a synthetic
  account with many chats, with the other changes of this release, an
  oldest-first page of a large chat in a warm process took about 16 ms of CPU
  time instead of 132 ms in 0.3.2, and the peak memory of the server after
  one page of messages was about 9 MB lower (123 MB instead of 131 MB).

- A read returns each row from SQLite as one JSON value instead of one call
  for each cell. Values, types, order and limits are the same; a row over the
  size limit, invalid text or a statement error is read again cell by cell.
  The `sql` tool keeps the cell path.
- `wechat-bridge send-message` and `wechat-bridge reveal` close their
  database connections after each read of the recipient, before the
  Accessibility steps run. `send_message` reads the recipient through the
  server's live source, outside the read tools' call budget and retries.
- The source distribution lists its content explicitly, and both packages
  exclude key, identity, database and `.env` file names, also in a checkout
  where the build does not read `.gitignore`. `scripts/check_sdist.py` builds
  the source distribution and the wheel and fails when one of them holds a
  file that git does not track.
- The README is a short overview: requirements, risks, a privacy summary and
  links. The install, connect, command and feature details moved to
  `docs/install.md`, `docs/cli.md`, `docs/features.md` and `docs/privacy.md`.
  `docs/install.md` is the one install guide, with a shorter agent prompt and
  one section that states what a key capture does.
- The documentation describes sending without a person: what the recipient
  checks do and do not do, the allowlist as the only setting that limits
  which chats a send may name, prompt injection, and read-only mode. It
  states that the bridge does not ask before a CDN download, and that no
  client permission prompt is verified.
- `docs/compatibility.md` has a test status section. 0.4.0 is verified on
  synthetic data, and sending with the account check ran once on a real
  account (see the start of this section). The CDN download, the offspace
  fetch and the helper that opens WeChat have never run on a real account.
- Known limits of setup, unchanged from 0.3.2, with their workarounds in
  `docs/troubleshooting.md`: `discover` stops when more than one account
  folder exists, and no option selects one; `doctor` does not check the
  Apple developer tools that `setup prepare` and the first send need.

### Fixed

- A `config.json` that names a SQLCipher library file that no longer exists
  does not stop reading: the bridge uses the default library when the saved
  one is gone and the default one exists. It switches to the default
  location without a question. Before, each key capture on such an install ended with
  `partial_coverage`.
- `doctor` reports `sqlcipher_available` for the library that the bridge
  will open, not for the default path. `setup prepare` refuses with
  `sqlcipher_unavailable` before any key capture when that library does not
  load.
- The send helper finds the Send button when the WeChat interface is in
  English. Before, it looked for the Chinese title of the button only, so
  with an English interface every send was refused with
  `refused_ui_unavailable`.
- The send helper works in the WeChat window that has the chat list. Before,
  it took the first window that WeChat listed, which can be a chat that is
  open in a window of its own.
- Two names that differ only in the case of the letter i, such as `Mia` and
  `MIA`, now count as look-alikes, so a send to one of them is refused as
  ambiguous. Before, a capital I was read as a small l and never met a
  small i. Small i and small l stay two letters: `Mei` and `Mel` do not
  block each other.
- `list_attachments` and `list_missing_attachments` no longer leave out an
  attachment that is stored below a chat's newest message, or a message that
  changes into an attachment in place, after an earlier page of the same
  process.
- An image without a valid time no longer makes attachment lists fail.
- Paging through `list_attachments` no longer lists some attachments twice.
  On a synthetic test account, one walk in 0.3.2 listed 136 of about 36,000
  attachments twice.

## [0.3.2] - 2026-12-12

This release hardens the bridge. It closes a `sql` denial of service, puts
the `sql` tool and sending behind explicit switches, makes setup safe to
interrupt, and makes several silent gaps visible. It is still experimental.

### Upgrading from 0.3.1

- The `sql` MCP tool is off by default. Start the server with
  `serve --enable-sql` to list it. The `sql` CLI command is unchanged.
- `serve --enable-send` lists `send_message` only after
  `wechat-bridge enable-send` has been run once in a terminal. Existing
  setups that send must run it once.
- `ui-automation on` now asks for a typed phrase in a terminal.

### Added

- `wechat-bridge enable-send` and `disable-send`. The switch is a private
  0600 file in the state folder. Every send checks it again, so
  `disable-send` also stops a running server (`send_disabled`). The switch is
  not a boundary against another program that runs as the same user.
- `doctor` reports `setup_supported` and `setup_support_note` for the
  installed WeChat build, and `setup_recovery_required` with
  `setup_plan_id` while a setup plan waits for recovery.
- Tool results carry `provisional: true` when they are read through a WeChat
  build that is not on the supported list.
- `get_attachment` takes `expected_sha256`. A paged read whose bytes no longer
  match returns `source_changed`.
- Search pages carry `unmapped_message_tables: true` when a message table has
  no known conversation, and the diagnostic `search_candidate_ambiguous` when
  two candidates from different shards share an ID.
- `status` reports `sql.enabled`, and `status.send` reports `serve_flag` and
  `turned_on`.
- The CDN download result has a `quarantine` field.
- A macOS test workflow for GitHub Actions.
- New error codes: `inventory_missing`, `invalid_inventory`,
  `send_enable_requires_terminal`, `send_enable_cancelled`,
  `ui_automation_enable_requires_terminal`, `ui_automation_enable_cancelled`.
- `download_from_cdn` can return `attachment_already_local` and
  `unsupported_representation`, and `reveal` can return `ui_element_ambiguous`
  with the reason `chat_name_unsafe` or `chat_name_ambiguous`.

### Changed

- The `sql` MCP tool is off by default (`serve --enable-sql`).
- Each `sql` statement runs in a child process that is stopped at the 5 s
  deadline, with a 256 MiB SQLite memory limit. The keys reach the child over
  a pipe only.
- `list_missing_attachments` no longer names commands that drive WeChat; it
  points to the docs instead.
- `next_action` in `doctor` and `status`: `run_setup_recover` now comes before
  every other action, and `wait_for_project_update` can come before
  `run_discover`.
- A successful `verify-keys` or `setup run` on a listed build records the
  schema baseline, so an automatic WeChat update before the first tool call is
  checked against it instead of being refused with `no_baseline`.
- The development dependencies include `pytest-xdist` (MIT), so the full
  suite can run on all CPU cores with `uv run pytest -q -n auto`. On an
  8-core Mac this cut a full run from about 110 to about 35 seconds.

### Fixed

- Setup works when the Mac uses a Chinese or another non-English language.
  The process identity check reads `ps` in the C locale and waits briefly for
  the launched copy.
- SIGTERM, SIGHUP or SIGINT during `setup run` (for example a closed
  terminal) now runs recovery, which removes the key copies and the re-signed
  app copy. `doctor`, `verify-keys`, `status`, tool errors and interrupted
  commands name the plan to recover (`run_setup_recover`, `setup_plan_id`).
- A missing or damaged `inventory.json` is refused while `keys.json`,
  `master_secrets.json` or `identity.json` exists. Before, the bridge created
  a new account ID, and every ID changed.
- Setup no longer writes `candidates.json`, an extra copy of the captured
  keys. Recovery still deletes an old one.
- `send_message` returns `sent` only when exactly one new bubble with the text
  is last in the chat, after the earlier last bubble. Any other change gives
  `unconfirmed`.
- Look-alike recipient names (Cyrillic or Greek letters, blank characters,
  private-use and unassigned characters) are refused or counted as ambiguous.
- Refusals after WeChat is brought to the front are logged and count toward
  the hourly send limit.
- `reveal` refuses an unsafe or shared chat name, as `fetch` does.
- Ranked search no longer misses a message written at a reused text index
  row.
- The `voice` and `video` type filters now match.
- The CDN download starts only when the original is really missing, writes
  through a synced temporary file, marks each file with
  `com.apple.quarantine`, works on volumes without hard links (exFAT), and
  removes stale temporary files. A thumbnail ID no longer downloads the
  original.

### Security

- One `sql` call can no longer run past its 5 s limit or use unbounded memory
  (it could before, and it blocked every other tool meanwhile).
- `send_message` needs a switch that only a terminal can turn on, in addition
  to the server flag.

## [0.3.1] - 2026-12-12

This release makes the live reader work with WeChat 4.2.1. It is still
experimental. If you need the archive-based behaviour, install `v0.2.1`.

### Changed

- The `status` tool has a new field, `ignored_new_tables`: for each database,
  the number of new tables that the schema check ignored. It is `{}` when no
  table was ignored or the source cannot be opened.
- `scripts/build_sqlcipher.py` keeps its download and build files in `.build/`
  in the repository.

### Removed

- The point-in-time architecture and test coverage reviews of v0.1.1.

### Fixed

- WeChat 4.2.1 (build 270604) is no longer refused with `unsupported_build`
  and `new_table`. On a build that is not on the supported list, a new table
  in `session/session.db` that the bridge never reads is now ignored. 4.2.1
  added such a table without moving any data the bridge reads. A new table in
  any other database, a session table whose name contains `msg` or
  `message` or starts with `SessionTable`, and any change to a table the bridge reads are still
  refused. The ignored table stays out of `adapter-schemas.json`, so versions
  without this rule still refuse it. See `docs/compatibility.md`.

### Security

- `opentelemetry-api` is raised from 1.45.1 to 1.45.2 for
  [GHSA-mf5v-w3w3-f6cg](https://github.com/advisories/GHSA-mf5v-w3w3-f6cg)
  (quadratic-time `traceparent` parsing). The package comes in through the
  `mcp` SDK.

### Documentation

- The README fallback for the archive-based behaviour now points to `v0.2.1`,
  which reads WeChat 4.2.1. `v0.2.0` refuses that build.

## [0.3.0] - 2026-12-11

This release is experimental. It changes how the bridge reads WeChat: the
tools now read WeChat's databases at each call, and the archive is gone. It
passes the synthetic test suite but has not yet run against a real WeChat
account. If you need the 0.2.0 behaviour, install `v0.2.0`.

Several features are adapted from the
[fork](https://github.com/ethanyzhang/Wechat-MCP) of
[@ethanyzhang](https://github.com/ethanyzhang) at commit `8f7cf42`, under the
MIT license. [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) lists the
adapted files.

### Upgrading from 0.2.0

- Message, contact, conversation and attachment IDs do not change.
- A `next_cursor` from 0.2.0 returns `cursor_expired`. Start that listing
  again without a cursor.
- The server no longer reads the archive (`archive.sqlite3`) that 0.2.0 wrote
  in the state directory. `status` shows `legacy_archive_present: true` while
  the file is there, and never sets `next_action` for it.
- Removing the archive is optional. Close every agent session that still runs
  a 0.2.0 server, then run `wechat-bridge archive-remove` in a terminal. The
  archive can hold messages that WeChat no longer has, for example from
  deleted chats. After removal those messages are gone, so keep the archive
  if you want that history.
- A client registration that passes `serve --no-watch` keeps working. The
  flag is accepted and ignored.
- Start new agent sessions after the update, so the clients run the new
  server.

### Added

- Live reading (adapted from @ethanyzhang's fork, MIT). Every tool reads
  WeChat's databases read-only with the saved keys at the time of the call. A
  new message shows on the next call, with no import step. One tool call has
  a 10 second budget (`call_timeout`). The server retries `source_busy` and
  `source_changed` at most 2 times inside that budget. Message and attachment
  IDs are found through in-memory indexes, and the server rebuilds an index
  once before it returns `message_not_found` or `attachment_not_found`.
- Partial pages. A scan that comes near the end of the call budget returns a
  page with `scan_incomplete: true` and a `next_cursor`. Such a page can hold
  fewer items than `limit`, or none. Keep calling while `next_cursor` is not
  null.
- Error code `index_building`. A call that runs out of budget while an index
  build or a ranked search scan made progress returns `index_building` and
  keeps that progress for the next call.
- Shard skipping for the MCP tools. When a message shard has no verified key,
  the tools read the other shards, and every reply holds
  `"key_coverage_incomplete": true`. A lookup that misses then returns
  `key_coverage_incomplete` in place of `message_not_found` or
  `attachment_not_found`, because the record can be in the skipped shard.
  `status` reports `unreadable_shard_count` and `next_action`
  `run_verify_keys`. A core database without a key, or no readable shard,
  still blocks every tool. The CLI stays strict: `search` and `sql` fail with
  `key_coverage_incomplete` when any shard has no key.
- `search_source` on each `search_messages` page: `text_index` when the
  candidates came from WeChat's text index, `message_scan` when the search
  read the message tables. When the text index cannot be read, the search
  scans the message tables, newest first, and the page holds
  `text_index_status` with the reason (`not_present`, `key_missing`,
  `unreadable` or `unsupported_schema`) and `diagnostic_codes`
  `["text_index_unavailable"]`. A ranked search keeps its candidates in
  memory across calls, for 4 searches and at most 100,000 candidates. A
  search with more candidates scans the message tables, with the diagnostic
  code `search_candidate_limit`.
- MCP tool `send_message` and CLI commands `send-message` and `send-unblock`
  (adapted from @ethanyzhang's fork, MIT). Sending is off by default. Only
  `serve --enable-send` registers the tool. It sends one text message through
  the WeChat app with a Swift Accessibility helper that the bridge compiles
  with `/usr/bin/xcrun swiftc` and checks before each run. Sending has never
  been tried on a real WeChat. Read the DANGER note in `docs/mcp.md` first.
  `recipient_name` must equal the chat's display name code point for code
  point. A name that another contact or chat also uses, after case, space and
  invisible characters are ignored, is refused. An optional
  `send_allowed_conversations` list in `config.json`, which only the person
  edits, limits the chats. An `unconfirmed` send blocks the chat until a
  person runs `send-unblock` in a terminal. `send-message` asks the person at
  the terminal to type the recipient name and `send`; the name is never a
  command-line argument. It exits `3` when the outcome of the send is
  unknown; do not resend then. `status` shows `send`.
- Master secret (adapted from @ethanyzhang's fork, MIT). When one captured
  input opens at least two databases, `setup run` saves it in
  `master_secrets.json` (mode 0600). `verify-keys` derives keys for new or
  rebuilt databases from it and never removes a saved key. Delete the file to
  stop key derivation; `keys.json` keeps working. The MCP server never reads
  the file. The handover has not been confirmed with a real capture yet.
- MCP tool and CLI command `sql` (adapted from @ethanyzhang's fork, MIT). It
  runs one read-only statement on one source database, or on each message
  shard of one chat with `{msg}` for its table. Rows hold raw source values:
  WeChat IDs, paths and media fields are not hidden. By default binary values
  and `WCDB_CT_*` columns are left out; `raw: true` keeps them. One call reads
  at most 200 rows, 8 MiB and 5 seconds. `sns/sns.db` and
  `message/message_fts.db` are not targets. An integer beyond 2^53 - 1
  returns as `{"integer": "<digits>"}`.
- MCP tools `list_moments`, `get_moment` and `list_moment_notifications`
  (adapted from @ethanyzhang's fork, MIT). They read `sns/sns.db` at call
  time. They never return media URLs, media keys, tokens, hashes, file sizes,
  coordinates or the street address. A missing, keyless or unreadable
  `sns.db` fails only these three tools, with `moments_unavailable` and a
  `reason`. `status` holds `moments_status` and a `moments` object, and
  `verify-keys` prints a `moments` object.
- `list_conversations` items hold `unread_count` and `last_timestamp`, read
  from WeChat's session database at each call. New arguments `unread_only`
  and `sort` (`name` or `recent`). The default `name` order is the display
  name without regard to case, then the conversation ID. A build without the
  needed column gives `session_activity_unavailable` for `unread_only` and
  `sort: "recent"` (adapted from @ethanyzhang's fork, MIT).
- MCP tool `recent_messages` (`start`, `end`, `type`, `sender_id`, `order`,
  `limit`, `cursor`): the messages of every conversation in a time window,
  newest first by default. One call walks at most 20,000 message keys
  (adapted from @ethanyzhang's fork, MIT).
- `sender_display_name` and `conversation_display_name` on the message items
  of `get_messages`, `search_messages`, `get_context` and `recent_messages`
  (adapted from @ethanyzhang's fork, MIT).
- System notices and pats as text (adapted from @ethanyzhang's fork, MIT). A
  system notice (`source_type` `10000`) has `type` `system`, `sender_id`
  `null` and one readable line of text. A pat has the new `type` `pat`, the
  `sender_id` of the member who sent it and the pat line as text. A notice or
  pat that the bridge cannot read stays `unsupported` with one of the codes
  listed below. `system` and `pat` are new `type` filter values.
- Experimental CDN download, off by default and never tested on a real
  account. Only the person turns it on, with `enable-cdn-download` in a
  terminal and a typed phrase. `disable-cdn-download` turns it off. The CLI
  command `cdn-download ATTACHMENT_ID [--output FOLDER]` and the MCP tool
  `download_from_cdn` fetch one missing original from the Tencent CDN into a
  new 0600 file. `serve` registers `download_from_cdn` only when the option
  was on when the server started. `status` shows `cdn_download`. Read the
  DANGER note in `docs/mcp.md` first.
- Off-Space reveal: `ui-automation on --mode offspace`. `reveal` then presses
  the chat's row in WeChat's recent-chat list through Accessibility. It works
  with WeChat 4.2 and with WeChat on another Space, and it never brings WeChat
  to the front. It uses a private macOS function. Each reveal can leave one
  more chat window open in WeChat. `ui-automation probe --offspace` is a
  read-only diagnostic for this path.
- CLI command `fetch ATTACHMENT_ID [--dry-run]`. It asks WeChat to download
  one missing original file: it opens the chat through the offspace path and
  presses the file's download control once, then confirms the file through a
  live read. It needs the helper on in `offspace` mode. Files only, CLI only,
  and untested on a real WeChat. `ui-automation probe --chat` is its
  read-only diagnostic.
- CLI command `archive-remove`. It deletes the archive files of 0.2.0 and
  earlier after the person types `delete` in a terminal, and refuses while a
  0.2.0 process holds an archive lock. Keys, IDs and settings stay.
- Each record and item that an MCP content tool returns now carries `"content_trust": "untrusted_external"`, so a client can keep message text, names and filenames apart from instructions. This adds a field to the MCP result shape and to the CLI output that uses the same records. `status` has no marker. Closes finding H-5 in part (issue #3).
- `status` fields `reading` (`live`), `wechat_version`, `key_coverage`,
  `source_error_reason`, `unreadable_shard_count`, `text_index_status`,
  `legacy_archive_present`, `legacy_archive_hint` (only while the archive file
  exists), `read_only_exceptions` and `limits.call_seconds`. `read_only` is
  `false` while `send_message` or `download_from_cdn` is registered.
- `setup prepare` and `setup run` option `--allow-unvalidated-build BUILD`,
  for the project owner only. It runs setup once on an unvalidated WeChat 4.x
  build, after the owner types the build number in a terminal. It does not
  add the build to `SETUP_VALIDATED_BUILDS`.
- Error codes:
  - Live reading: `call_timeout`, `index_building`, `command_removed`,
    `timeline_tie_limit`, `invalid_sort`, `invalid_order`, `start_required`,
    `session_activity_unavailable`.
  - `archive-remove`: `confirmation_required`, `archive_in_use`.
  - Moments: `moments_unavailable`, `moment_not_found`, `moments_feed_limit`.
  - Notices and pats: `unsupported_system_message`,
    `unsupported_system_type`, `unsupported_system_template`,
    `unsupported_system_variant`, `unsupported_system_prefix`,
    `unsupported_pat_variant`.
  - `sql`: `sql_target_required`, `sql_unknown_database`,
    `sql_target_not_allowed`, `sql_placeholder_missing`, `sql_invalid_query`,
    `sql_single_statement_required`, `sql_write_denied`,
    `sql_temp_object_denied`, `sql_attach_denied`, `sql_pragma_denied`,
    `sql_function_denied`, `sql_transaction_denied`, `sql_statement_failed`,
    `sql_duplicate_column`, `sql_text_encoding_invalid`, `sql_too_many_rows`,
    `sql_result_too_large`, `sql_timeout`.
  - Send: `send_disabled`, `send_confirmation_unavailable`, `send_cancelled`,
    `invalid_text`, `invalid_send_allowlist`,
    `refused_recipient_not_allowed`, `refused_recipient_unnamed`,
    `refused_recipient_ambiguous`, `refused_recipient_name_unsafe`,
    `refused_recipient_mismatch`, `refused_conversation_blocked`,
    `throttled`, `duplicate_send`, `refused_busy`, `send_log_unavailable`,
    `refused_no_accessibility`, `refused_wechat_not_running`,
    `refused_wechat_ambiguous`, `refused_wrong_account`,
    `refused_account_unverified`, `refused_wechat_not_frontmost`,
    `refused_target_obscured`, `refused_no_window`,
    `refused_chat_list_not_showing`, `refused_chat_not_in_list`,
    `refused_row_not_visible`, `refused_chat_ambiguous`,
    `refused_draft_present`, `refused_wrong_chat`,
    `refused_composer_mismatch`, `refused_state_changed`,
    `refused_send_control_not_found`, `refused_ui_unavailable`,
    `send_helper_unavailable`, `send_helper_untrusted`.
  - CDN download: `cdn_download_disabled`, `cdn_enable_requires_terminal`,
    `cdn_enable_cancelled`, `cdn_fields_missing`, `cdn_url_refused`,
    `cdn_request_failed`, `cdn_too_large`, `cdn_decrypt_failed`,
    `cdn_output_exists`, `cdn_output_refused`, `cdn_write_failed`.
  - `fetch`: `unsupported_kind`, `attachment_already_local`,
    `ui_element_not_found`, `ui_element_ambiguous`,
    `download_control_missing`, `download_in_progress`, `download_timeout`.
  - Setup: `invalid_master_secrets`, `setup_copy_failed`,
    `setup_sign_failed`, `setup_entitlements_mismatch`,
    `copy_cleanup_failed`, `unvalidated_build_mismatch`,
    `unvalidated_build_not_confirmed`.

### Changed

- New `next_action` word `call_again`: repeat the same call with the same
  arguments; each call continues the work. `index_building` maps to
  `call_again`.
- The CLI commands `search`, `sql`, `reveal`, `fetch` and `cdn-download`
  repeat a read in one process while an index builds, for at most 30 calls
  or about 60 seconds. After that limit the command prints `index_building`
  and exits 2, and a new run starts the build again. The CLI `search` prints
  one page.
- The MCP server has 15 tools by default, and every one of them only reads.
  `download_from_cdn` is added when the CDN option was on at server start,
  and `send_message` with `serve --enable-send`, for at most 17. The project
  is read-only unless sending or the CDN download is on.
- `search_messages` and the CLI `search` find candidates in WeChat's own text
  index (`message/message_fts.db`) and check each one against the decoded
  message.
- Cursors hold only a sort value and an opaque ID, with no generation, table
  name or row number.
- Each list and `get_context` reply holds `source` (`live`), `observed_at`
  and `scan_incomplete` beside `items` and `next_cursor`.
- Attachment resource URIs have the form
  `wechat-attachment://content/{attachment_id}/{representation}`. The 0.2.0
  form with a generation segment no longer resolves.
- Setup signs its app copy with `--preserve-metadata=entitlements`, so the
  copy keeps the entitlements of the installed app. Setup reads them before
  and after signing and stops with `setup_entitlements_mismatch` if they
  differ (adapted from @ethanyzhang's fork, MIT).
- `verify-keys` no longer returns `next_action` `run_archive_refresh`,
  because no import step follows.
- `list_missing_attachments` adds `fetch_command` to `open_in_wechat`.
- Contact names (nickname, remark and display name) are cut to 256
  characters when they are read.
- The adapter version is now `-v5`, for the notice and pat decoding.
- The LLDB lifecycle tests are opt-in. They carry the `lldb` marker and run
  only with `WECHAT_BRIDGE_LLDB_TESTS=1`. Run them when `setup/` changes and
  before each release.

### Removed

- The archive: the import, the archive watcher and the archive's own search
  index. `serve` no longer starts a watcher.
- CLI commands `archive-refresh`, `archive-status`, `archive-watch` and
  `search-index`. Each now prints `command_removed` with a one-line hint and
  exits 2.
- The `generation` argument of `get_context` and `get_attachment`. A call
  that passes it returns `invalid_arguments`.
- The reply fields `generation`, `snapshot_published_at`, `coverage` and
  `freshness`.
- The archive fields of `status`: `active_generation`, `published_at`,
  `counts`, `refresh_in_progress`, `last_refresh_error`,
  `last_refresh_reason`, `source_observations`, `stale` and
  `source_change_detected`.
- `next_action` words `run_archive_refresh` and `restart_server`.
- Error codes `archive_account_mismatch`, `archive_not_ready`,
  `archive_query_failed`, `archive_refresh_failed`,
  `archive_refresh_in_progress`, `archive_write_failed`, `invalid_batch`,
  `invalid_generation`, `invalid_record_kind`, `invalid_watch_interval`,
  `message_table_mapping_incomplete`, `search_not_ready`,
  `source_shard_missing`, `unsafe_archive_path` and
  `unsupported_archive_schema`.

### Security

- The bridge no longer writes a plaintext copy of the chat history.
  `archive-remove` deletes the copy that 0.2.0 wrote. Backups and APFS
  snapshots can still hold older copies.
- The LLDB capture helper and its `import lldb` check get a minimal
  environment, and the account's database folder reaches the helper on stdin
  in place of the command line, so `ps` does not show it. Both start
  `/usr/bin/python3` with `-s`, so the user's site-packages folder is not
  loaded. Closes finding H-3 (issue #4).
- System notice text is joined into one line, with control and format
  characters removed, so a member name cannot fake a second notice. A notice
  whose text can hold names or group names that members chose has
  `member_text: true`.

### Fixed

- Setup recovery now deletes the app copy (`WeChat-trial.app` or
  `WeChat.disabled`) after every outcome. Before, the disabled copy stayed.
  For a plan from an older version, run `setup recover --plan-id <plan-id>`
  to delete it.
- Setup recovery now deletes the key copies (`captured.json`,
  `candidates.json` and `captured.new`) after every result, also when the
  plan stays unrecovered. Before, they were deleted only after a verified
  capture and a completed recovery. `key_copies_removed` reports the outcome.

## [0.2.1] - 2026-12-11

### Changed

- On a WeChat build that is not on the supported list, a new table in the
  session database that the bridge never reads no longer stops refreshes.
  WeChat 4.2.1 added such a table, so 0.2.0 refused it with
  `unsupported_build` and `new_table`. The table stays out of
  `adapter-schemas.json`, so versions without this rule still refuse it, and
  `archive-status` and the `status` tool report it as `ignored_new_tables`, a
  count for each database. A new table in any other database, a session table
  whose name starts with `Msg` or `SessionTable`, and any change to a table
  the bridge reads are still refused.
  See `docs/compatibility.md`.

## [0.2.0] - 2026-12-10

### Added

- Provisional support for WeChat 4.2.0 build 270348. Its required tables and
  columns match 4.1.15, and text and image thumbnails written by 4.2.0 import
  and decode. Original images, ordinary files and setup on 4.2.0 are not yet
  validated. Each supported build is now bound to its exact version string,
  and a mixed version and build pair is refused with `unsupported_build`. See
  `docs/compatibility.md`.
- A WeChat 4.x build that is not on the supported list now runs
  provisionally when its interpreted schema matches the schema recorded by the
  last successful open, so an auto-update that keeps the schema no longer
  stops refreshes. Every other unlisted build is refused with
  `unsupported_build`. On this path, missing keys, a schema mismatch and a
  table name that the recorded schemas do not have also give
  `unsupported_build`; transient failures keep their own code. A provisional
  adapter version ends with `+provisional`.
- A provisional `unsupported_build` refusal carries a redacted `reason` (one
  fixed word, such as `no_baseline`, `schema_changed` or `new_table`) in error
  output, in the failed `archive-refresh` result and as `last_refresh_reason`
  in `archive-status` and the `status` tool.
- `archive-status` and the `status` tool show the `adapter_version` that built
  the active generation. Older generations show `null`.
- WXGF images (WeChat's HEVC-based image format) now decode to JPEG when a
  WXGF decoder is installed: the optional `heif` extra (`pillow-heif==1.9.0`,
  in process) or an `ffmpeg` binary. `decoder_version` is
  `wxgf-hevc-jpeg95-v1`. WXGF with an alpha layer or more than one picture
  stays `unsupported_image_format`. In a private test, all local still WXGF
  images decoded with each decoder.
- A WXGF image in a `.dat` file whose AES key has more than one XOR byte
  candidate is refused with `image_key_ambiguous` instead of guessed, because
  a wrong XOR byte can still decode to a damaged picture.
- MCP tool `list_missing_attachments` (`conversation_id`, `kind`, `limit`,
  `cursor`): original files and images that are not on this Mac, newest
  first, with conversation, sender, time and excerpt, plus `how_to_get` and
  `open_in_wechat`.
- `get_attachment` argument `offset`: reads a source file in parts. Source
  replies now carry `offset`, `total_size` and `next_offset`.
- `status` fields `image_decoding.wxgf_decoders` and `ui_automation.enabled`.
  `image_decoding.supported` lists `WXGF` when a decoder is installed;
  `image_decoding.unsupported` now names `WXGF_alpha` and `WXGF_animated`
  instead of `WXGF` and `HEVC`.
- CLI commands `reveal <message_id>` and `ui-automation on|off|status`: an
  optional, experimental macOS Accessibility helper, off by default, that opens
  a conversation in WeChat. `ui-automation on --mode background|focus` picks
  its path. The default `background` path sends no keystrokes and never brings
  WeChat forward. It sets the search field and opens the match through
  Accessibility actions, and it stops with `wechat_window_unavailable` (reason
  `window_not_on_current_space`) when no WeChat window is on the current
  Space. The `focus` path brings WeChat forward, presses Cmd+F, puts only the
  conversation name into WeChat's verified search field and presses Return.
  When a check fails, the helper stops with `ui_automation_unverified` and a
  fixed `reason` (`not_frontmost`, `search_field_not_found`,
  `search_field_not_verified`, `search_value_not_set`,
  `search_field_ambiguous`, `search_field_not_empty`, `result_ambiguous` or
  `no_ax_action`). `reveal` output names the `path` and `action`, and `status`
  shows `ui_automation.mode`. `ui-automation probe` is a read-only diagnostic
  that prints only counts of Accessibility roles and action names for WeChat
  window 1. Known limit: the `background` path does not work with WeChat 4.2,
  which does not expose its search field to Accessibility
  (`search_field_not_found`). The `focus` path is untested on 4.2. A
  background path for 4.2 is planned.
- Optional extra `heif` (`uv sync --locked --extra heif`). The pillow-heif
  binary wheels are GPLv2 because they bundle x265; the MIT core does not
  need them. See `THIRD_PARTY_NOTICES.md`.
- Error codes: `invalid_offset`, `wxgf_decoder_unavailable`,
  `wxgf_decode_failed`, `image_key_ambiguous`, `ui_automation_disabled`,
  `ui_automation_permission_missing`, `wechat_window_unavailable`,
  `ui_automation_unverified`, `ui_automation_timeout`,
  `ui_automation_unavailable`, `ui_automation_failed`,
  `conversation_name_unavailable`.
- A `next_action` field in `doctor`, `archive-status`, `verify-keys`,
  `setup prepare`, `setup run`, `setup recover`, a failed
  `archive-refresh`, every CLI error, the `status` tool and every MCP tool
  error. It is one word from a fixed list, such as `run_discover`,
  `ask_user_consent_for_setup`, `run_archive_refresh` or `restart_server`.
  Each error code maps to one word in `core/next_action.py`, and unknown codes
  get `stop_and_report`. No word runs key capture. See `docs/mcp.md`.
- `serve` now starts when setup is incomplete, so the client connects instead
  of showing only a failed connection. `status` returns the blocking code and
  its `next_action`, and every other tool returns the same code. The tools
  work once setup finishes, without a restart.
- `status` and `archive-status` return `restart_server` when the archive is
  ready but no archive watcher runs, for example after the first
  `archive-refresh`.
- Each CLI subcommand has a one-line description in `--help`.
- Build evidence table in docs/compatibility.md, including reports from
  [@ethanyzhang](https://github.com/ethanyzhang)'s
  [fork](https://github.com/ethanyzhang/Wechat-MCP).

### Changed

- Image key material now loads only for V1 and V2 `.dat` images. A plain or
  XOR-masked image now decodes even when `image-material.json` is broken or
  unsafe; before, `get_attachment` failed with `invalid_image_material` or a
  related code for every image.
- Faster archive refreshes and searches, with the same results and the same
  archive schema. Source message tables are paged by row ID, so a large chat
  no longer costs time quadratic in its size. A refresh keeps one reader open
  per source database and one archive write connection, and reads contacts,
  group members and file hardlinks once. Opening the archive no longer takes
  the write lock, so read tools keep working while a refresh publishes. A
  search reads a row-ID range instead of the generation and kind index tokens,
  and a search with many candidates ranks them in two phases.
- The MCP server now has ten read-only tools.
- `setup run` now reports a specific status for each known LLDB capture
  failure, such as `capture_breakpoint_failed` or `capture_source_symlink`,
  in place of `capture_failed`. `capture_failed` remains for unknown causes.
  See the failure table in `docs/setup.md`.
- `setup prepare` and `setup run` now refuse every WeChat build except 4.1.15
  builds 270102 and 270135 with `setup_build_unvalidated`, before they copy or
  launch anything. This includes 4.2.0 build 270348, which still reads with
  keys saved before the update.
- A truncated or malformed `Info.plist`, or one whose root is not a
  dictionary, no longer gives `internal_error`. `archive-refresh` and
  `setup` now fail with `source_version_unavailable`. `doctor` and the
  `status` tool now show `wechat_version` as `null`, and they and
  `archive-status` give `next_action` `install_requirements`, as for a
  missing WeChat.
- The MCP server now reports the installed package version. It reported
  `0.1.1` before.
- Pillow 13.0.0 (was 12.3.0), required by the optional pillow-heif extra; the
  license is unchanged.

### Fixed

- Group system notices no longer leak source usernames or raw markup. In a
  group, a system notice (`source_type` `10000`) that starts with a
  `name:` line naming the room, a member or another source username now drops
  that line. A notice whose body is markup, such as a template notice, is now
  kept as an `unsupported` record with `unsupported_message_type` and no text,
  as direct-chat markup notices already were. Before, both reached `text` in
  `get_messages`, `get_context` and `search_messages`, and the search index.
  The adapter version is now `-v4`; the next `archive-refresh`, or the next
  refresh by the watcher, rebuilds every row and its search entries. The
  previous archive generation keeps the old notice text until the following
  refresh replaces it.

## [0.1.2] - 2026-10-24

### Fixed

- The `serve` watcher no longer re-imports an unchanged source every 60 s. The
  periodic reconcile backs off to hourly while the source is untouched, and
  every refresh is followed by idle time that caps the watcher at 20% of a core,
  so a source written steadily or a repeating failure cannot hold it busy.

## [0.1.1] - 2026-10-15

### Changed

- `discover` stops with `source_inventory_limit` after 4096 entries under
  `db_storage`, matching the reconcile walk.
- The CLI prints `{"error": "internal_error"}` and exits 2 on unexpected
  exceptions instead of a traceback.
- Build backend pinned to `hatchling==1.32.4`.

### Removed

- The write-only decoded-image cache (`state/decoded/`). Existing folders can
  be deleted.

## 0.1.0 - Initial release (not published as a tag)

First public release. Experimental. Source acceptance remains blocked (see
Known limitations).

### Added

- Source access: private discovery and redacted diagnostics (`doctor`,
  `discover`), a read-only, query-only, authorizer-restricted SQLCipher reader
  with WAL coverage, key verification and partial-coverage reporting
  (`inspect-schema`, `verify-keys`).
- One-time, explicit, recoverable key capture (`setup prepare`, `setup run`,
  `setup recover`).
  After keys are verified and recovery completes, setup deletes its raw-key
  copies (`captured.json`, `candidates.json`) and reports `key_copies_removed`.
- Adapter for WeChat 4.1.15 builds 270102 and 270135 on macOS 27 (arm64):
  messages (text, Zstandard text, image, file, reply), cross-shard replies,
  contacts, groups and locally observed membership. Unsupported or unmapped
  records are retained explicitly.
- Private, owner-only archive published in atomic, complete generations, with
  bounded full reconciliation, a debounced watcher and freshness/coverage
  diagnostics (`archive-refresh`, `archive-status`, `archive-watch`).
- Generation-scoped literal Unicode/Chinese substring search with bounded
  queries and opaque authenticated paging cursors (`search-index`, `search`).
- Stdio MCP server with nine read-only tools (`status`, `list_conversations`,
  `list_contacts`, `get_group`, `search_messages`, `get_messages`,
  `get_context`, `list_attachments`, `get_attachment`) and bounded, verified
  attachment delivery (`serve`). Concurrent `serve` sessions coordinate on a
  per-state-directory watcher lock.
- Attachment resolution for files (size and digest verified) and static
  JPEG/PNG/WebP, legacy XOR and V1/V2 DAT images. Each result carries an
  original or thumbnail label, and one never stands in for the other.
- Source-acceptance proof tool (`prove`) and a query-latency benchmark.
- Project documentation, contributing guide, security policy and code of
  conduct.

### Known limitations

- Live source acceptance is blocked on a supported full original image and
  independent confirmation of the proof samples.
- WXGF image originals are not decoded; they are returned only as labeled
  source bytes. Animated images and HEVC are unsupported.
- Attachment delivery is capped at 8 MiB per call; no chunked transfer.
- Some attachment metadata variants are unmapped and reported as unsupported.
- Setup leaves the `WeChat.disabled` app copy, and setups from before the
  cleanup change may keep raw-key copies (`setup/<plan>/captured.json` and
  `candidates.json`) in the private state directory. Exclude that directory
  from backups. See [SECURITY.md](SECURITY.md).
- The bridge supports the tested WeChat line and fails closed on other builds
  with `unsupported_build`.

[Unreleased]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.2.0...v0.3.0
[0.2.1]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/xerlxzx/Wechat-MCP/releases/tag/v0.1.1
