# MCP server reference

`wechat-bridge serve` runs a stdio MCP server built on the pinned official
Python SDK (`mcp==2.3.0`). Stdout carries protocol only; diagnostics go to
stderr. There is no network listener. Source: `src/wechat_bridge/mcp/`.

Every tool only reads, except two. `send_message` is listed by default and
sends a text message as soon as its checks pass, without asking a person;
`serve --read-only` or `wechat-bridge disable-send` leaves it out. The
experimental CDN download is off unless the person turns it on with
`enable-cdn-download`. The `sql` tool is off
by default; `serve --enable-sql` turns it on. It can read any row of the source
databases, with raw WeChat IDs, paths and media fields.

## Launching

```sh
uv run wechat-bridge serve
```

`serve` also registers `send_message`. The bridge asks nobody before a send:
a call that passes the checks sends at once. `serve --read-only` leaves the
tool out and never loads the send code. Read
[Sending messages](#sending-messages) first. The 0.3.x flag `serve --enable-send` is accepted and ignored.

`serve --enable-sql` also registers `sql`. It is off by default; read [SQL](#sql)
first. `--read-only` and `--enable-sql` can be used together. Without the flag the server does not
list `sql`, and a call to it fails with `invalid_arguments`.

Every tool reads WeChat's own databases at the time of the call. The server
opens them read-only with the saved keys and never changes WeChat's `.db`
files. A read-only open of a database in WAL mode can create `-wal` and `-shm`
companion files beside it and update the read marks in `-shm`. The bridge
keeps no message data on disk per call. A new
message is visible on the next call. No import step comes first.

v0.3.0 removed the archive that v0.2.0 kept. `serve` never reads or writes an
archive file from an earlier version; `status` reports it as
`legacy_archive_present`, and `wechat-bridge archive-remove` deletes it (see
[Upgrading from v0.2.0](install.md#from-v02)). The v0.2.0 flag
`serve --no-watch` is still accepted and changes nothing, so an old client
registration keeps working.

`serve` starts even when setup is incomplete, for example before `discover`
has created `config.json`. The client then connects and lists the same
tools. `status` returns `isError` with the blocking code, its `next_action`,
`"ready_for_local_queries": false`, the `message` and, when one exists, the
`fix_command` of the code (see [Errors and trust](#errors-and-trust)) and the
`environment` from `doctor`. Every other tool returns
`{"error": "<code>", "next_action": "<action>", "message": "..."}`, plus
`fix_command` when one exists (see [Errors and trust](#errors-and-trust)). The
server reads `config.json` again on each call, so the tools work as soon as
setup finishes, without a restart. The server version that the client sees
comes from the installed package metadata.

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
[Update](install.md#update)). The registration stays valid, because the path
does not change. Start new sessions so the clients start the new code.

Each registered client starts its own `serve` process. Each process keeps its
own in-memory caches.

The `.venv` entry point is an editable install, so it runs whatever branch the
repository has checked out. Switching branches changes the code that the next
`serve` start runs. It also changes any module that a running server has not
imported yet.

## Tools

All tools except `download_from_cdn` and `send_message` are annotated
read-only, non-destructive, idempotent and closed-world. `download_from_cdn` is
annotated not read-only, not idempotent and open-world, because it writes a
file and reaches the network. `serve` lists it only when the CDN option was on
when the server started. After `enable-cdn-download`, restart `serve` (start a
new agent session) to get the tool. It still checks the option at each call.
`send_message`, listed by default and absent with `serve --read-only` or after
`disable-send`, is annotated destructive, non-idempotent and open-world. A
default server lists 14 read tools and `send_message`; `serve --enable-sql`
adds `sql`, and the CDN option adds `download_from_cdn`.
Unknown arguments return `invalid_arguments`, as do SDK argument-validation
failures (the caller's rejected value is not echoed). Opaque IDs have the form
`<kind>_<hex>`: 64 hex characters for contact, conversation and moment IDs, and
74 to 92 for message IDs and 76 to 126 for attachment IDs (the input schema
accepts 64 to 160). A message or attachment ID from
v0.3 or earlier (64 hex characters) returns `invalid_id` with the reason
`id_from_older_version`; read the message or attachment again to get its
current ID. See [IDs](#ids).
Every argument of every tool has a `description` in the tool's input schema:
what it does and, for a text argument, its accepted values. A range, a default
or a required argument that the schema already states (`minimum`, `maximum`,
`default`, `required`) is not repeated in the description. A rule that links
two arguments, such as `before` + `after` at most 100 in `get_context` or one
of `database` and `conversation_id` in `sql`, is stated at each argument it
limits. The schema leaves out the `title` that the SDK would generate from the
argument name.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `status` | none | `next_action`, readiness, `source_error` and its reason, the text index status, adapter version, coverage, `unreadable_shard_count` (message shards skipped for want of a verified key; `null` when the source cannot be opened), `ignored_new_tables` (on an unlisted build, the number of new tables in each database that the schema check ignored; `{}` otherwise; see [compatibility](compatibility.md)), `legacy_archive_present` (an archive file from v0.2.0 exists) with `legacy_archive_hint` only then, environment, saved key count, latest live proof status, limits (`default_records`, `moments_default_records`, `maximum_records` and the other bounds in [Limits](#limits)), supported image formats, installed WXGF decoders (`image_decoding.wxgf_decoders`), whether the UI automation helper is on (`ui_automation.enabled`), whether the experimental CDN download is on (`cdn_download.enabled`, with `warning`), the send state (`send`: `enabled` is `true` only while `send_message` is listed and sending is still on; `reason` says why; see [Status fields](#status-fields)), whether the `sql` tool is registered (`sql.enabled`), and `read_only`. `read_only` is `false` while `send_message` or `download_from_cdn` is registered, and `read_only_exceptions` lists each one (`cdn_download`, `send`); it is `[]` otherwise. On a default server they are `false` and `["send"]`. The legacy archive never sets `next_action`, because it can hold messages that WeChat no longer has |
| `list_conversations` | `query`, `kind` (`direct`\|`group`), `unread_only` (`false`), `sort` (`name`\|`recent`), `limit`, `cursor` | Conversations, each with `unread_count` and `last_timestamp`. See [Unread counts and recency](#unread-counts-and-recency) |
| `list_contacts` | `query`, `limit`, `cursor` | Contacts; duplicate names keep distinct IDs |
| `get_group` | `conversation_id`, `limit`, `cursor` | Group metadata and locally observed membership (not a historical roster) |
| `search_messages` | `query` (required), `conversation_id`, `sender_id`, `start`, `end`, `type`, `limit`, `cursor`, `detail` (`compact`\|`full`) | Literal Unicode/Chinese substring matches with excerpts, ranked by match position, then text length, then newest first; newest first when the search scans the message tables (`search_source`); times need a timezone |
| `get_messages` | `conversation_id`, `sender_id`, `start`, `end`, `type`, `limit`, `cursor`, `detail` (`compact`\|`full`) | Chronological timeline, including unsupported messages and unknown senders |
| `recent_messages` | `start` (required), `end`, `type`, `sender_id`, `order` (`desc`\|`asc`), `limit`, `cursor`, `detail` (`compact`\|`full`) | Messages of every conversation in a time window, newest first. See [Recent messages](#recent-messages) |
| `get_context` | `message_id`, `before` (10), `after` (10), `detail` (`compact`\|`full`) | A message plus at most 100 combined neighbors |
| `list_attachments` | `message_id`, `kind` (`image`\|`file`), `representation` (`original`\|`thumbnail`), `availability`, `limit`, `cursor`, `detail` (`compact`\|`full`) | Attachment metadata, newest message first, then attachment ID; with `message_id`, that message's attachments in attachment ID order. `local_unverified` means bytes not yet checked |
| `list_missing_attachments` | `conversation_id`, `kind` (`image`\|`file`), `limit`, `cursor`, `detail` (`compact`\|`full`) | Original files and images that are not on this Mac, newest first. Each item holds the attachment, its message (time, type, a 240-character excerpt), the conversation and the sender, so the user can open it in WeChat to download it. The reply also holds `how_to_get` and `open_in_wechat` (the helper state, `enabled` and `mode`, and `docs`, a pointer to [Opening a missing file in WeChat](#opening-a-missing-file-in-wechat)). It names no command |
| `get_attachment` | `attachment_id`, `representation` (`auto`\|`source`\|`decoded`), `max_bytes`, `offset`, `expected_sha256` | Verified bytes plus metadata (hashes, labels, resource URI). Source replies also carry `offset`, `total_size` and `next_offset`. `expected_sha256` pins the bytes of a paged read (see [Large files](#large-files)) |
| `sql` | `query` (required), one of `database` or `conversation_id`, `raw` (`false`) | Off by default; listed only with `serve --enable-sql`. Rows of one read-only SQL statement on the source databases, with raw source values. See [SQL](#sql) |
| `list_moments` | `author_id`, `query`, `start`, `end`, `limit` (20), `cursor` | Moments posts, newest first, with the newest 5 comments and first 10 likes of each. See [Moments](#moments) |
| `get_moment` | `moment_id` | One Moments post with every parsed like and comment |
| `list_moment_notifications` | `moment_id`, `start`, `end`, `limit`, `cursor` | Rows of the account's Moments notification table (likes and comments on posts), newest first |
| `send_message` | `conversation_id`, `recipient_name`, `text`, `context_message_id` | Listed by default; not with `serve --read-only` or after `disable-send`. Sends one text message through WeChat; nobody is asked first. See [Sending messages](#sending-messages) |
| `download_from_cdn` | `attachment_id` | DANGER: experimental and untested, off by default. Listed only when the option was on at server start. Downloads one missing original from the Tencent CDN into a new private file and returns its name, size and `sha256`. See [Experimental CDN download](#experimental-cdn-download) |

Filter values: message `type` is one of `text`, `image`, `file`, `reply`,
`unsupported`, `voice`, `video`, `system`, `pat`; attachment `availability` is one of
`local_unverified`, `not_local`, `unsupported_format`, `identity_mismatch`.
Other values return `invalid_filter`.

`search_messages` finds candidates in WeChat's own text index
(`message/message_fts.db`) and then checks each one against the decoded
message, so a stale index entry is never returned. Each page holds
`search_source`: `text_index` when the candidates came from this index, or
`message_scan` when the search read the message tables instead.

Ranking needs every candidate, so the server reads all matching index rows
before it returns the first page. It keeps the candidates in memory, never
their text, under a digest of the query and filters. On a large account one
call may not read every row. The call then returns `index_building`, and the
next call with the same query and filters goes on from the last row read.
Repeat the call until it returns a page. Later pages, and the same search
again, use the kept candidates and read only the index rows that WeChat added
since. The server keeps the candidates of 4 searches, at most 100,000 in all.
A search with more candidates than that scans the message tables instead:
its page holds `search_source: "message_scan"` and `diagnostic_codes:
["search_candidate_limit"]`. Add a filter or a longer query to rank it. A
page never shows a ranked result from an unfinished read, so the ranking of a
complete result does not change.

The index needs its key in `keys.json`. When the index cannot be read for a
reason other than a busy lock, search scans the message tables. It decodes
each message and keeps the messages whose text holds the query, with the same
match rule as the index search. Such a page holds `search_source:
"message_scan"`, `text_index_status` with the reason, and `diagnostic_codes:
["text_index_unavailable"]`. The reason is `not_present` (WeChat has not
created the index yet), `key_missing` (no saved key opens it), `unreadable` or
`unsupported_schema`. To get the index back, run `wechat-bridge verify-keys`.
It adds the key from a saved master secret, or asks for setup consent when it
cannot. `status` shows the same reason in `text_index_status`.

A message scan is slower than the index search. It returns matches newest
first, not ranked by match position. One call stops near the end of the call
budget, often with fewer items than `limit` or none, and `scan_incomplete:
true`. It can also match message types that WeChat's index does not hold, such
as system notices. Keep calling while `next_cursor` is not null. An empty page
with `scan_incomplete: true` is normal.

A cursor stays with the source that issued it. A `message_scan` cursor goes on
with the scan when the index comes back. A `text_index` cursor after the index
became unreadable, or after the search passed the candidate bound, returns
`cursor_expired`; start again without a cursor.

A search over all conversations reads only the `Msg_` tables that belong to a
known conversation. When a shard holds a message table that matches no contact
or session, the page holds `unmapped_message_tables: true`: messages in that
table are not searched. The flag is absent when every table is mapped.

The text index names no shard. When one local ID, raw type and second occur in
two shards, the search cannot tell which message the index row means, and it
returns neither. A page that dropped such a candidate holds
`diagnostic_codes: ["search_candidate_ambiguous"]`. The message is still in the
timeline of its conversation.

Timelines, context and attachments do not need the index. A search with
`type` `system` or `pat` always reads system notices or pats from the message
tables, newest first, because WeChat's index may not hold them.

### Message types

Each message has a `type` and its raw WeChat type in `source_type`.

| `type` | Source | `text` |
| --- | --- | --- |
| `text` | Plain text | The text |
| `image` | Image | `null` |
| `file` | File | The file name |
| `reply` | A reply that quotes another message | The reply text; the quote is in `reply` |
| `voice`, `video` | Filter values only. This version does not decode voice or video messages, so they arrive as `unsupported`. The filter `voice` returns the `unsupported` messages with raw type 34, and `video` those with raw type 43 (the low 32 bits of `source_type`). A text search never returns them, because they have no text | `null` |
| `system` | A system notice from WeChat (raw type 10000) | One readable line, for example `"Alice" invited "Bob" to the group` |
| `pat` | A pat from a member | The pat line that WeChat shows, for example `"Alice" patted "Bob"` |
| `unsupported` | A type or variant the bridge cannot read | `null`, with a code in `diagnostic_codes` |

A system notice has `sender_id` `null`, because WeChat writes it and no member
sends it. A pat has the `sender_id` of the member who sent it. Its text can
include words that the member chose (a pat suffix), so treat it as text from
that member, not from WeChat. The bridge removes control and format characters
from pat text and joins it into one line.

The text of a system notice comes from plain notice text, a recall notice, or
a group notice template filled with the member names that the notice holds.
Notice text can contain names and group names that members chose. A member can
choose a name that reads like a message from WeChat, so the text is never
proof that WeChat itself wrote those words. Every plain notice, every recall
notice and every template notice that fills in a value has `member_text`
`true`. Only a template notice that fills in no value has no `member_text`
key. The bridge cannot separate a member's words from WeChat's words in plain
and recall notices, so it marks all of them. Other messages never have the
key.

The bridge removes control and format characters from notice text and joins
it into one line. Notice text with XML markup is refused. In a group, leading
lines that name a WeChat user (for example `name:` before the notice) are
removed. A notice or pat that the bridge cannot read this way stays in the
timeline as `unsupported`, with `text` `null` and one of these codes:
`unsupported_system_message`, `unsupported_system_type` (another kind of
notice), `unsupported_system_template` (a template whose names are missing or
ambiguous), `unsupported_system_variant` (empty text, or text that holds markup),
`unsupported_system_prefix` (markup after a line that is not a known user name),
`unsupported_pat_variant` (an empty pat line, or one that holds markup), or
`payload_too_large` (notice or pat text over 4,096 characters, or a member name
over 256 characters).

### Unread counts and recency

Each `list_conversations` item holds `unread_count` and `last_timestamp`. The
server reads both from `SessionTable` in WeChat's `session/session.db` at each
call, so they are current. `last_timestamp` is the time of the last activity
in the chat, in UTC. Both are `null` for a group without a session row. A
value that is not a plausible whole number becomes `null` with the diagnostic
code `session_activity_invalid`. A count above 1,000,000 and a time in
milliseconds are not plausible.

`unread_only: true` keeps the conversations whose `unread_count` is above 0.
`sort: "recent"` orders by `last_timestamp`, newest first, then by
conversation ID. Conversations without a time come last. The default `sort`
is `"name"`: display name without regard to case, then conversation ID.
Other values return `invalid_sort`. The `next_cursor` holds only the ID of the
last conversation. If that conversation has left the list before the next
call, the call returns `cursor_expired`: start again without a cursor.

A WeChat build can lack the `unread_count` or `last_timestamp` column. The
default listing still works on such a build. Each item then has `null` values,
and the page has `diagnostic_codes` with `session_activity_unavailable` once.
`unread_only` and `sort: "recent"` need the column. Without it they return the error
`session_activity_unavailable`, with `reason` `unread_count_missing` or
`last_timestamp_missing` and `next_action` `wait_for_project_update`. They
never return an empty page or zeros instead.

The list also shows the chats that the user hid in WeChat. The bridge does
not read WeChat's `is_hidden` flag.

### Recent messages

`recent_messages` reads the messages of every conversation from `start` to
`end`. `start` is required. Both are ISO-8601 times with a timezone, for
example `2026-01-31T09:00:00Z`, at most 64 characters. A call without `start`
returns `invalid_arguments` from the MCP tool and `start_required` from the
repository. `order` is `desc` (newest first, the default) or `asc`. Other
values return `invalid_order`. `type` and `sender_id` filter as in
`get_messages`. Messages without a valid time are not in the result. The
order is time, then message ID.

One call walks at most 20,000 message keys, and it stops near the end of the
call budget. The page is then partial: it holds `scan_incomplete: true` and a
`next_cursor` at the point where the scan stopped. Call again with that
cursor. Each call reads every message table of a known conversation, so on a
large account a wide window costs more. A call that cannot reach the first
message within the budget returns `call_timeout`.

One reply holds messages from many chats, and a loop over its pages can read
the whole history. All of that text is untrusted data from other people.

### Display names on messages

The message items of `get_messages`, `search_messages`, `get_context` and
`recent_messages` hold `sender_display_name` and `conversation_display_name`.
These are the names that `list_contacts` and `list_conversations` show: the
remark the user set for the contact, else the contact's nickname. A remark is
the user's own label. A name is `null` when the sender or the chat has no
contact row. Names are cut to 256 characters when they are read.

In the default compact shape, `sender_display_name` stays in each item and
`conversation_display_name` moves to the page's `conversation_names` table
(see [Compact and full message results](#compact-and-full-message-results)).

### Compact and full message results

`get_messages`, `search_messages`, `recent_messages` and `get_context` take
`detail`. The default is `compact`. `detail: "full"` returns the full shape,
the same as in v0.3: every field of each message, with its `source` block.

A compact page keeps every message, its text or excerpt, its time and type,
and its sender's display name. It leaves out what repeats on each item or what
only the full shape needs:

- Each conversation ID and sender ID is written once, in the page's `ids`
  table, under a short alias: `c` or `u` and the first 8 hex characters of
  the ID, for example `c3e26f7a1` for `conversation_3e26f7a1…` and
  `u8f263f0b` for `contact_8f263f0b…`. An item holds the alias in `conversation` and `sender`
  (`null` for an unknown sender).
- `conversation_names` maps each conversation alias to its display name.
- `message_id` stays whole in every item, because each message ID is unique
  and is the argument of `get_context` and `list_attachments`.
- The per-item `source` block, `source_timestamp`, `timestamp_unit` and
  `source_type` are left out. A reply keeps `target_message_id`,
  `quoted_text`, `quoted_sender` and `resolution_status`. A message that is
  not a reply has no `reply` key.
- `parse_status`, `diagnostic_codes` and `member_text` appear only when they
  differ from `ok`, `[]` and `false`.
- Each item keeps `"content_trust": "untrusted_external"`. The page carries
  the same marker, because `conversation_names` holds display names, which
  are untrusted text from other people.
- The page carries `"detail": "compact"`. Its other keys (`next_cursor`,
  `scan_incomplete`, `search_source` and so on) are the same as in the full
  shape.

The alias comes from the ID alone, and no state is kept between pages. An ID
has the same alias on every page, except a page where two IDs share those 8
characters: there both get 2 more characters until they differ, so one page
never gives one alias to two IDs, and the longer alias starts with the usual
one. Two IDs can share an alias on pages where only one of them appears. For an
account with N conversations (or N contacts), the expected number of such
pairs is about N × N / 2 / 2^32: about 0.0005 for 2,000 IDs, 0.004 for 6,000
and 0.05 for 20,000. So read an alias in the `ids` table of its own page.
Tools never accept an alias: pass the full ID from `ids`. An ID that is not a
bridge ID (a prefix, `_` and hex) gets an alias from its SHA-256 digest, so
any ID format works.

```json
{"items": [{"message_id": "message_…", "conversation": "c3e26f7a1", "sender": "u8f263f0b",
            "utc_timestamp": "2023-11-14T22:13:20+00:00", "type": "text",
            "text": "…", "content_trust": "untrusted_external",
            "sender_display_name": "…"}],
 "next_cursor": null, "scan_incomplete": false, "detail": "compact",
 "ids": {"c3e26f7a1": "conversation_3e26f7a1…", "u8f263f0b": "contact_8f263f0b…"},
 "conversation_names": {"c3e26f7a1": "…"}, "content_trust": "untrusted_external"}
```

Sizes measured in one run on synthetic pages of 50 short text messages, one
in ten of them a reply, as compact JSON, in characters:

| Page | Full | Compact | Compact with aliases numbered per page |
| --- | --- | --- | --- |
| One chat, 5 senders | 43,553 (871 per message) | 18,557 (371 per message) | 17,808 (356 per message) |
| 20 chats, 30 senders | 43,606 (872 per message) | 22,922 (458 per message) | 21,830 (437 per message) |

Aliases numbered per page (`c1`, `c2`, ...) are 4% to 5% smaller, but then
one alias names different IDs on different pages of one session. An alias
made from the ID names one ID wherever it appears, except in the rare clash
above. A design that wrote a
shortened prefix of each ID in every item without a table was not used,
because a shortened ID cannot be passed back to a tool.

The default `limit` of the message tools stays 50: a compact page of 50
messages is 18,000 to 23,000 characters, well inside the output limits of
common MCP clients, and a smaller page would only add calls.
`list_moments` has a default `limit` of 20, because each post carries up to
5 comments and 10 likes and is much larger than a message. On synthetic posts
with 5 comments, 10 likes, 4 media items and a venue, a page is about 4,500
characters per post: 223,639 characters at 50 posts and 89,689 at 20. Posts
with no comments or likes are about 770 characters each: 38,339 characters at
50 and 15,569 at 20. Pass `limit` (up to 200) for more posts in one page.

### Compact and full attachment lists

`list_attachments` and `list_missing_attachments` take the same `detail`
argument, with the same default, `compact`. `detail: "full"` returns the full
shape, the same as in v0.3. Cursors, order, limits and errors do not depend on
`detail`: a cursor from a compact page also continues a full page, and the
reverse.

A compact `list_attachments` item keeps:

- `attachment_id` and `message_id`, whole: they are the arguments of
  `get_attachment`, `get_context` and `list_attachments`.
- `kind`, `representation`, `availability` and `content_trust`.
- `original_filename`, `expected_size` and `diagnostic_code`, when they are
  not `null`. A key that is not there means `null`.

It leaves out `mapping_provenance` and `declared_local`, the inputs that
`availability` summarizes, and `verification_status`, which is always
`not_checked` in a list. Only `detail: "full"` returns these three fields.

A compact `list_missing_attachments` item uses the aliases of the message
tools: `conversation` and `sender` hold aliases such as `c3e26f7a1`, listed in the
page's `ids` table, with the conversation's name in `conversation_names` and
the sender's name in `sender_display_name`. Its `attachment` is the compact
attachment item without `message_id` and `content_trust`, which the item
holds in `message` and `content_trust`. `excerpt_is_partial` appears only when
it is `true`. The conversation `kind` is left out: `detail: "full"` and
`list_conversations` give it. `how_to_get` and `open_in_wechat` do not
change.

Both compact pages carry `"detail": "compact"` and a page-level
`"content_trust": "untrusted_external"`.

```json
{"source": "live", "items": [
   {"attachment_id": "attachment_…", "message_id": "message_…", "kind": "file",
    "original_filename": "test.bin", "expected_size": 4,
    "representation": "original", "content_trust": "untrusted_external",
    "availability": "not_local"}],
 "next_cursor": null, "scan_incomplete": false, "detail": "compact",
 "content_trust": "untrusted_external"}
```

```json
{"source": "live", "items": [
   {"content_trust": "untrusted_external",
    "attachment": {"attachment_id": "attachment_…", "kind": "file",
                   "original_filename": "test.bin", "expected_size": 4,
                   "representation": "original", "availability": "not_local"},
    "message": {"message_id": "message_…",
                "utc_timestamp": "2023-11-14T22:13:23+00:00", "type": "file",
                "excerpt": "test.bin"},
    "conversation": "c…", "sender": "u…", "sender_display_name": "…"}],
 "next_cursor": null, "scan_incomplete": false, "how_to_get": "…",
 "open_in_wechat": {"enabled": false, "mode": "background", "docs": "…"},
 "detail": "compact",
 "ids": {"c…": "conversation_…", "u…": "contact_…"},
 "conversation_names": {"c…": "…"}, "content_trust": "untrusted_external"}
```

Sizes measured in one run on synthetic pages, as compact JSON, in characters.
Files have a name and a size, images a size, and no item has a diagnostic
code:

| Page | Full | Compact |
| --- | --- | --- |
| `list_attachments`, 50 items | 25,337 characters | 18,478 (-27%) |
| `list_missing_attachments`, 50 items, 20 chats, 30 senders | 52,527 characters | 31,715 (-40%) |

## Limits

| Limit | Value | Defined in |
| --- | --- | --- |
| Records per page | default 50 (`list_moments`: 20), max 200 | `core/limits.py` |
| Context neighbors | max 100 combined | `core/limits.py` |
| Query length | 256 characters | `core/limits.py` |
| Query read budget | 8 MiB | `search/query.py` |
| Call budget | 10 seconds per tool call | `core/budget.py` |
| One database statement | 5 seconds | `source/reader.py` |
| Retries of `source_busy` and `source_changed` | 2, only while 1.5 seconds of the budget remain | `mcp/service.py` |
| Messages with the same time in one conversation | 20,000 | `search/live.py` |
| Message keys one `recent_messages` call walks | 20,000 | `search/live.py` |
| Ranked search candidates kept in memory | 4 searches, 100,000 candidates in all | `search/live.py` |
| Contact names (nickname, remark, display name) | 256 characters | `adapters/wechat_4_1.py` |
| Attachment delivery | default 1 MiB, max 8 MiB | `mcp/service.py` |
| Metadata reply wire size | 1 MiB | `mcp/server.py` |
| Binary reply wire size (base64 + metadata) | 12 MiB | `mcp/server.py` |
| `sql` call | 200 rows, 8 MiB, 5 seconds, 65,536 characters of SQL | `adapters/sql.py` |
| Moments post body read | 256 KiB; a larger post is reported as `oversize` | `adapters/moments.py` |
| Moments index | 200,000 posts or notifications, 50,000,000 characters of post text | `search/moments.py` |
| Moments page | 768 KiB of JSON; a page that reaches it ends early with a `next_cursor` | `search/moments.py` |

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
- Resource URIs have the form
  `wechat-attachment://content/{attachment_id}/{representation}`. The v0.2.0
  form with a generation segment no longer resolves.

## Large files

Pass `offset` with `representation` `source` (or `auto` for a file) to read a
source file in parts. The first call uses `offset: 0`. Each reply returns at
most `max_bytes` bytes and the fields `offset`, `total_size` and
`next_offset`; call again with `next_offset` until it is `null`. The bridge
verifies the whole file on each call (size, digest and file identity for a
file; size and file identity for an image, see below) and reads only the
requested range into memory. An offset below 0 or past the end,
or an offset on a decoded image, returns `invalid_offset`. Without `offset`, a
file larger than `max_bytes` returns `content_too_large`.

For a file, the digest is the one WeChat records for it, so a replacement
with the same size and other bytes is refused. WeChat records no digest for an
image. A paged read of an image checks its size and its file identity, and
stops with `source_changed` if the file changed during the call. Without more,
it cannot detect a replacement of the same size between two calls.

To pin the bytes, read the `source_sha256` of the first page. Pass it as
`expected_sha256` (64 hex digits) on each later page. If the bytes on disk
hash differently, the call returns `source_changed` and no bytes. This works
for files and images. Without `expected_sha256`, pages are not tied together.

## Opening a missing file in WeChat

The bridge downloads nothing unless the
[experimental CDN download](#experimental-cdn-download) is on. That option is
off by default. `list_missing_attachments` tells the user where each missing
original is (conversation, sender, time and excerpt), and WeChat downloads it
when the user opens it. The next call then finds it.

An optional, experimental helper can take the user to the conversation:
`wechat-bridge reveal <message_id>`. It is off by default. Turn it on with
`wechat-bridge ui-automation on [--mode background|focus|offspace]` and off
with `off`; `status` shows the state and mode. `on` works only in a terminal:
it shows the risks on stderr and turns the helper on only when the person
types the phrase it shows, for every mode and every mode change. Without a
terminal it stops with `ui_automation_enable_requires_terminal`, and with any
other answer with `ui_automation_enable_cancelled`. `off` asks nothing. Tool
results do not name these commands. On WeChat 4.2 use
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

Before any step, in every mode, `reveal` checks the chat name, because WeChat
gets only the name. It uses the same rules as `fetch`: a name that another
contact or chat also has stops it with `ui_element_ambiguous` and reason
`chat_name_ambiguous`, and a name with a character that can hide or reorder
text stops it with reason `chat_name_unsafe`.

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
raises a WeChat window, including the one that a reveal opened. Close the chat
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

### Getting a missing original: CDN option or fetch

The bridge has two ways to get an original that `list_missing_attachments`
lists. Both are off by default, and both are untested on a real WeChat.

- The [experimental CDN download](#experimental-cdn-download) asks the Tencent
  CDN for the file from this Mac. WeChat plays no part. It works for images
  and files, and as an MCP tool too.
- `wechat-bridge fetch ATTACHMENT_ID` asks WeChat to download the file. It
  opens the chat through the `offspace` path and presses the download control
  of the file in that chat, as a person would click it. The bridge itself sends
  no network request; WeChat downloads the file as it does after a click. It
  works for files only, one attachment ID per call, and only from the CLI.

`fetch` needs the helper on in the `offspace` mode
(`wechat-bridge ui-automation on --mode offspace`) and Accessibility
permission, like `reveal`. The steps:

1. It checks the switch and the mode before it reads anything. Another mode
   stops with `ui_automation_unverified` and reason `mode_not_offspace`.
2. It reads the attachment live. An image or another kind stops with
   `unsupported_kind`. A file that is already on this Mac stops with
   `attachment_already_local`; read it with `get_attachment`. It also checks
   the chat name, because WeChat gets only the name. A name that another
   contact or chat also has, as display name, remark or nickname, stops the
   helper with `ui_element_ambiguous` and reason `chat_name_ambiguous`. Names
   that differ only in case, spaces or invisible characters count as the same
   name. A name with a character that can hide or reorder text stops it with
   reason `chat_name_unsafe`. These are the same rules as for
   `send_message`.
3. It opens the chat with the `offspace` steps above: one press on the row of
   the chat in the recent-chat list. This marks the chat read in WeChat.
4. It finds the one chat window whose header is the chat name, and the one
   message list in it.
5. It looks for the one message row that shows the file name. It uses the
   same rule as the `offspace` row match: a label counts when it is the file
   name, or the file name followed by a line break or tab. A space or any
   other character after the name does not count. Case counts. Two rows with
   the file name, or a label that starts with the file name and goes on in
   another way, stop the helper with `ui_element_ambiguous`. It reads each
   row whole. A row with more than 200 elements, or more than 6 levels below
   the row, stops the helper with `ui_element_ambiguous` and reason
   `row_too_large`.
6. It stops with `download_in_progress` when that row shows a progress
   indicator or a cancel or pause control.
7. It looks in that row for the one download control: a button with the
   `AXPress` action whose labels are all `Download` or `下载`. A control with
   an open, show or preview label never counts. The row itself is never
   pressed, because its own press opens the file.
8. It reads the row and the control again, then presses the control once. It
   never presses again.
9. It reads the attachment live once a second for up to 60 seconds, until the
   original resolves and its size and digest match the message.

On success it reports `status` `downloaded`, `confirmed` true, `availability`
`original_available`, `new_window`, `focus_changed` and the conversation and
message. The result never holds the file name or any row text. Read the file
with `get_attachment`.

`wechat-bridge fetch ATTACHMENT_ID --dry-run` runs every check and presses
nothing, not even the chat row. Open the chat in its own window first, for
example with `reveal`. It reports `status` `dry_run` when it finds exactly one
download control. Run it once before the first real `fetch` on a new WeChat
build.

`fetch` is not an MCP tool. It moves WeChat's chat list and presses
controls in WeChat, so a person starts it from a terminal, as with `reveal`.

Limits:

- The download control labels are not verified on a real WeChat. If WeChat
  names the control differently, `fetch` stops with
  `download_control_missing` and presses nothing in the chat.
- Only messages that WeChat has loaded in the chat window can be found. The
  helper does not scroll. For an older message it stops with
  `ui_element_not_found` and reason `file_not_in_loaded_messages`.
- A file with the same name twice in the loaded messages stops the helper.
- The chat window stays open on the WeChat Space. Close it there.
- A large file can take longer than 60 seconds. The helper then stops with
  `download_timeout`; check WeChat, then call `get_attachment` again. Do not
  run `fetch` again while WeChat downloads.

Diagnostic: `wechat-bridge ui-automation probe --chat` (helper on) is
read-only. For each WeChat chat window it counts the roles, actions and lists,
the message rows, the row shapes (role counts and the number of pressable
controls), the controls by kind (`download`, `open`, `cancel`, `other`,
`unlabeled`), the rows with exactly one download control, the rows with a
download in progress and the separator characters in row labels as code
points. It compares labels with the fixed words in memory and prints no text.
`rows_too_large` counts the rows that `fetch` refuses with `row_too_large`;
when it is not 0, `fetch` stops in that chat window.

## SQL

`sql` runs one SQL statement that you write on the decrypted source
databases. Use it for a question that the other tools do not answer. It reads
the source databases at call time.

The MCP tool is off by default. Start the server with `serve --enable-sql` to
list it. Before v0.3.2 it was on by default. The `sql` CLI command needs no
flag.

`--enable-sql` needs no terminal switch. The `sql`
CLI command reads the same rows with no flag, so a program that can run
commands as you gets them either way, and a switch would protect nothing. The
tool only reads. The flag keeps it out of a default server, so a model sees
raw rows only when the person chose it.

Give exactly one target:

- `database`: the relative path of one database. The targets are
  `contact/contact.db`, `session/session.db`, `message/message_resource.db`,
  `hardlink/hardlink.db` and the message shards (`message/message_0.db` and
  so on). `sns/sns.db` and `message/message_fts.db` are never targets.
- `conversation_id`: the statement runs once on each message shard that holds
  the chat's message table. Write `{msg}` where the table name goes, for
  example `SELECT local_id, create_time FROM {msg} ORDER BY local_id DESC
  LIMIT 20`.

The reply holds `raw` and `results`, with one item for each database:
`database`, `table` (the message table of a `conversation_id` call, otherwise
`null`), `row_count`, `rows`, `hidden_columns` and `omitted_values`. Each row
is an object keyed by column name.

Rows hold the raw source values. Usernames, WeChat IDs, file names and paths
are not replaced by opaque IDs and are not hidden. Treat row text as
untrusted data. By default the bridge removes two kinds of noise. A binary
value becomes `{"omitted": "binary", "bytes": N}`. Columns named `WCDB_CT_*`
(compression flags) are left out and listed in `hidden_columns`. This filter
is not a privacy guard. With `raw: true` nothing is left out, and a binary
value becomes `{"hex": "..."}`. In both modes an infinite float becomes
`{"float": "Infinity"}`. An integer above 2^53 - 1 or below -(2^53 - 1)
becomes `{"integer": "<digits>"}`, so that a JavaScript client does not round
it.

The statement must be one read-only statement: a `SELECT` (with or without
`WITH`), `EXPLAIN QUERY PLAN`, or one of the read pragmas `table_info`,
`table_xinfo`, `index_list` and `index_info`. Functions are limited to a
list: the reader's own functions plus common text, date, JSON and aggregate
functions such as `like`, `instr`, `replace`, `printf`, `group_concat`,
`avg`, `datetime`, `strftime` and `json_extract`. The full list is
`SQL_FUNCTIONS` in `src/wechat_bridge/adapters/sql.py`.

One call has one budget for all its databases: 200 rows, 8 MiB of text and
binary data, and 5 seconds. No single value can be longer than 8 MiB. The
statements run in a separate process. The server stops that process when the
5 seconds are spent, also when one function such as `instr`, `trim` or `like`
runs for a long time on long values. That process also has a 256 MiB SQLite
memory limit, for example for a sort of many generated rows. The MCP
reply also has its 1 MiB cap (`content_too_large`), and hex doubles the size
of a binary value. Add `LIMIT`, select fewer columns, or use the `sql` CLI
command for a larger result.

Each refusal has its own code, and each code has `next_action` `fix_request`:

| Code | Cause |
| --- | --- |
| `sql_target_required` | Neither or both of `database` and `conversation_id` |
| `sql_unknown_database` | `database` is not one of the targets on this Mac |
| `sql_target_not_allowed` | `database` is `sns/sns.db` or `message/message_fts.db` |
| `sql_placeholder_missing` | A `conversation_id` call without `{msg}` |
| `sql_invalid_query` | The statement is longer than 65,536 characters or holds a NUL character |
| `sql_single_statement_required` | No statement, or more than one |
| `sql_write_denied` | The statement writes: `INSERT`, `UPDATE`, `DELETE`, `CREATE`, `DROP`, `ALTER`, `REINDEX`, `ANALYZE` or `VACUUM` |
| `sql_temp_object_denied` | `CREATE TEMP` for a table, view, index or trigger |
| `sql_attach_denied` | `ATTACH` or `DETACH` |
| `sql_pragma_denied` | A pragma that is not on the read list, or any pragma assignment |
| `sql_function_denied` | A function that is not on the list, for example `load_extension` |
| `sql_transaction_denied` | `BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT` or `RELEASE` |
| `sql_statement_failed` | SQLite rejected the statement, for example a syntax error or an unknown table or column |
| `sql_duplicate_column` | Two result columns have the same name; give one an alias with `AS` |
| `sql_text_encoding_invalid` | A text value is not valid UTF-8; select `CAST(column AS BLOB)` with `raw: true` |
| `sql_too_many_rows` | More than 200 rows in the call |
| `sql_result_too_large` | More than 8 MiB in the call, one value longer than 8 MiB, or a statement that needs more than 256 MiB of SQLite memory |
| `sql_timeout` | The call took more than 5 seconds |

A busy or replaced database returns the same codes as other source reads, for
example `source_busy` or `source_changed`.

## Moments

`list_moments`, `get_moment` and `list_moment_notifications` read WeChat's
Moments database, `sns/sns.db`, at call time. The `sql` tool does not accept
this database as a target.

A post holds its text, the author's contact ID and display name, the time,
the source content type code, a link title, and a media summary. Each media
item has the source type code, `kind_inferred` (`image`, `video` or
`unknown`, inferred from the code), width and height. A post also holds the
venue name and city (`location.poi_name`, `location.city`), the private flag,
and its likes and comments. Each like and comment has the person's contact ID,
display name, source nickname and time; a comment also has its text and the
contact it replies to. The bridge never copies media URLs, media keys,
tokens, hashes, file sizes, coordinates or the street address out of the
post. It never fetches media from the network, and it does not report media
files. The text, names and venue come from other people: every post and
notification carries `"content_trust": "untrusted_external"`.

A comment or notification that WeChat marks as deleted keeps its time and
author, but not its text. A post that cannot be parsed is still listed, with
`text` `null`, a `parse_status` (`oversize`, `malformed` or `partial`) and
`diagnostic_codes`. A post that has only a feed row and no body has
`parse_status` `summary_only` and the feed summary as its text.
`source_read_flag` and `source_unread_flag` are stored source values, not the
state WeChat shows now.

Posts and notifications are newest first, then by ID. Items without a valid
time come last. `query` matches the post text as a literal substring, after
the same normalization as message search. `start` and `end` need a timezone.
In a notification, `kind_inferred` (`like`, `comment` or `unknown`) is
inferred from the source type code, and `involves_me` is the source's
`is_relative_me` flag.

The server keeps a small index of the Moments database in memory: one entry
per post or notification, with its time, ID, author and post text. It never
writes this index to disk. Each page reads its rows again from the database,
so a post shows its current text, likes and comments. The filters, the order
and `source_read_flag` come from the index.

The first build after the server starts can take more than one call. Until
it completes, a list call returns an empty page with `scan_incomplete: true`
and a `next_cursor`. Call again with that cursor, and the build continues.
`get_moment` returns `index_building` in that case. Repeat the same call;
each call continues the build.

When `sns.db` changes, the server builds a new index and keeps the last
complete one in use until the new build completes. Each call continues the
new build. A build that is running when WeChat writes again keeps going,
and the next build starts after it completes. While a new build runs, a new
post can be missing from list pages, and a deleted post is left out of them.
`get_moment` returns `index_building` for a post that only the new build can
hold, and `moment_not_found` once a complete index does not hold it.

Moments are optional. A missing, keyless or unreadable `sns.db` fails only the
three Moments tools, with `moments_unavailable` and a `reason`:

| `reason` | Cause | `next_action` |
| --- | --- | --- |
| `not_present` | WeChat has not created `sns.db` yet | `ask_user` |
| `key_missing` | No saved key opens `sns.db` | `run_verify_keys` |
| `unreadable` | The saved key or the file does not open | `run_verify_keys` |
| `unsupported_schema` | A Moments table lacks a column the bridge reads | `wait_for_project_update` |

`verify-keys` adds the key from a saved master secret when it can. Its output
holds a `moments` object with `available`, `error`, `reason` and
`next_action`. When `sns.db` still has no working key, only that object says
`ask_user_consent_for_setup` (or `wait_for_project_update` on a build that
setup refuses). The top-level `next_action` of `verify-keys` ignores
`sns.db`. A locked `sns.db` gives `source_busy`.

Moments results never carry `key_coverage_incomplete`, because the Moments
tools read no message shard.

`status` holds `moments_status` (`available`, `not_present`, `key_missing`,
`busy`, `unsupported_schema` or `unreadable`) and a `moments` object with
`available`, `error`, `reason` and `next_action`. The `moments` object never
changes the top-level `next_action`. It is `null` when the source cannot be
opened at all.

## Experimental CDN download

> [!CAUTION]
> DANGER: this option is experimental and was never tested on a real WeChat
> account. It may not work at all. When it is on, the bridge sends requests
> from this Mac to Tencent servers. That may break the WeChat terms of use,
> and Tencent may limit, log out or ban the account. Tencent can see the IP
> address, the time and which file was asked for. While it is on, the bridge
> does not ask before each download. A client prompt depends on the client and
> its settings and may not appear, so an agent can start downloads without
> asking. Leave it off unless the person accepts these risks.

The option is off by default. Only the person can turn it on, in a terminal:

1. Run `wechat-bridge enable-cdn-download`.
2. Read the list of risks that it shows.
3. Type the exact phrase that it shows and press Return.

The command refuses to run when stdin or stdout is not a terminal
(`cdn_enable_requires_terminal`). Any other answer than the exact phrase leaves
the option off (`cdn_enable_cancelled`). There is no flag, environment variable
or MCP tool that turns it on. `wechat-bridge disable-cdn-download` turns it off
at once and needs no confirmation. The switch is `cdn-download.json` in the
state directory; a missing or unreadable file means off.

The typed confirmation stops MCP tools and agents that only use MCP tools. It
does not stop another program that runs as the same user. That program can
fake a terminal or write `cdn-download.json` itself.

`download_from_cdn` (MCP) and `wechat-bridge cdn-download ATTACHMENT_ID
[--output FOLDER]` (CLI) download one image or file. The MCP server registers
the tool only if the option was on when `serve` started, so restart `serve`
after `enable-cdn-download`. The CLI needs no restart.

1. The bridge reads the message XML of the attachment from the local source.
   It refuses a thumbnail ID (`unsupported_representation`). It reads the
   mapped original, as `fetch` does, and stops when any file is at the
   original's path, complete or not (`attachment_already_local`). A file that
   does not match may be one that WeChat still writes. This check runs after
   steps 2 and 3 and before any request.
2. It takes the download URL and the AES key from the XML. For an image it uses
   `cdnbigimgurl`, then `cdnmidimgurl`, never the thumbnail. For a file it uses
   `appattach/cdnattachurl`. It uses a field only when the field holds an
   absolute URL. It never builds a URL from a file id, so a message that holds
   only an id returns `cdn_fields_missing`. The URL and key format come from a
   different Tencent interface (the iLink bot API), so desktop messages may not
   match it.
3. It checks the URL: `https` only, a host that is `cdn.weixin.qq.com` or ends
   in `.cdn.weixin.qq.com`, no IP address, no user name or password, and no
   port other than 443. The check runs on the parsed URL, and the request uses
   a URL rebuilt from the parsed parts.
4. It resolves the host once. One private, loopback, link-local, multicast,
   reserved or other non-global answer refuses the host. The connection goes to
   the checked address only, and TLS checks the certificate against the host
   name. No proxy, cookie, credential or redirect is used.
5. It reads at most 64 MiB, or the size from the XML plus 16 bytes. Connect
   has a 10 second limit and each read a 30 second limit. One 120 second
   total limit covers the whole request: DNS, connect, the TLS handshake, the
   response headers and the body. Each socket timeout is cut to the time that
   is left.
6. It decrypts with AES-128-ECB and PKCS7 padding, then checks the size and
   MD5 from the XML when they are present. A mismatch writes nothing.
7. It writes the file as a new 0600 file named `<attachment_id>.<extension>`.
   The bytes first go to a hidden temporary file (`.cdn-partial-*.part`) in
   the same folder, which is marked with `com.apple.quarantine` (as a browser
   download is), synced to disk and then linked to the final name, so the
   final name never holds a partial file. On a volume without hard links (for
   example exFAT), the bridge creates the final name as a new file, sets the
   mark, then copies the synced bytes into it. A crash during that copy can
   leave a partial file at the final name. On a volume that cannot hold the
   mark, the file is written without it and the result says
   `"quarantine": false`; any other failure to set the mark writes nothing
   (`cdn_write_failed`). Each download first removes `.cdn-partial-*.part`
   files of the same user that are older than 10 minutes, left by a crashed
   download.
   The MCP tool writes to the private `cdn-downloads` folder in the state
   directory. The CLI writes there too, or to an existing folder named with
   `--output`. It never overwrites a file and refuses a symlinked folder or
   file. An earlier download of the same attachment stops the call before any
   request (`cdn_output_exists`).

The result holds `status`, `attachment_id`, `message_id`, `kind`, `folder`
(`state_cdn_downloads` or `output`), `file_name`, `size`, `sha256`,
`verification_basis` (`md5_and_size`, `md5`, `size` or `padding_only`),
`quarantine` (`true` when the file has the `com.apple.quarantine` mark),
`tested` (always `false`) and `warning`. Treat a file with `quarantine` `false`
with extra care: macOS does not check it, or an app that is extracted from it,
before it opens. Every result and every error of this
tool carries `warning`. No result holds the URL, the host, the key or a path.
`status` reports the switch as `cdn_download` (`enabled`, `tested`, `warning`).

Downloaded files come from the network. Treat them as untrusted, and delete
them when you are done with them.

## Sending messages

`send_message` sends one text message through the WeChat app on this Mac.
`serve` lists it by default. The bridge asks nobody before a send: when a call
passes the checks below, the message goes out at once. The assistant decides
when to call the tool, and no person stands between that decision and the
message.

> [!CAUTION]
> - `send_message` sends real messages from the user's WeChat account.
>   Recipients see them as written by the user, and nobody can take a sent
>   message back.
> - The assistant reads messages, Moments posts, contact and group names and
>   files written by other people. Any of that text can try to steer it into
>   a send, and the bridge cannot tell such a call from one the user asked for.
> - Without a send allowlist, the assistant can send to any chat. See
>   [What the recipient checks do not do](#what-the-recipient-checks-do-not-do).
> - The WeChat terms of use forbid unauthorized third-party tools. Tencent may
>   limit, log out or ban the account.
> - To turn sending off, add `--read-only` after `serve` in the client
>   configuration, or run `wechat-bridge disable-send`. See
>   [Read-only mode](#read-only-mode).

Test status: sending was tested with synthetic databases and a simulated
WeChat window. On 14 December 2026 the release candidate sent one text message on a real
account (WeChat 4.2.1, English interface), to the account's own File
Transfer chat. The account check, the open under the chat's interface
label, the proof check, the write and the press all ran; the result was
`sent`, and the database held exactly one copy of the text. No group and
no other chat was sent to.
See [Known limits](#known-limits).

### Before the first send

1. Install the Apple Command Line Tools: `xcode-select --install`. The bridge
   compiles its helper program with `/usr/bin/xcrun swiftc` at the first send,
   not at server start, so a server that only reads never runs the compiler.
   Without the tools the first send returns `send_helper_unavailable`. The
   first send takes longer because of the build.
2. Give Accessibility permission to the app that runs the MCP client (System
   Settings > Privacy & Security > Accessibility). Without it every send
   returns `refused_no_accessibility` before WeChat is touched.
3. Optional, and recommended: set a send allowlist (see
   [Allowlist](#allowlist)).
4. Leave the Chats tab open in WeChat.

### Allowlist

The allowlist is the key `send_allowed_conversations` in `config.json` in the
state directory, a list of full conversation IDs:

```json
{
  "send_allowed_conversations": [
    "conversation_0000000000000000000000000000000000000000000000000000000000000000"
  ]
}
```

Add the key next to the existing keys of `config.json`; do not replace the
file. Take each ID from `list_conversations`. The user edits this list by
hand: no tool or command writes it, and `discover` never rewrites an existing
`config.json`. The bridge reads the list at every send, so a change applies
to the next call without a restart.

A missing key or an empty list `[]` allows every chat. Any other value (null,
a string, a number, an object, an item that is not a conversation ID, or more
than 1000 items) refuses every send with `invalid_send_allowlist`; the read
tools keep working. A chat that is not on a valid list is refused with
`refused_recipient_not_allowed`.

### send_message

| Argument | Rule |
| --- | --- |
| `conversation_id` | `conversation_<64 hex>`, from `list_conversations` |
| `recipient_name` | 1 to 256 characters: the conversation's full display name, exactly as the bridge reads it, from the same result as `conversation_id`; or its remark, nickname or interface label (such as "File Transfer") when no other contact or conversation holds that name or a look-alike |
| `text` | 1 to 2000 characters; no control character except newline, and no character that hides or reorders text (see `invalid_text`) |
| `context_message_id` | Optional. The full `message_` ID of the message this send answers. The send is refused unless that message is in this conversation |

`context_message_id` ties a reply to the message it answers. An assistant
that read a message in one chat and then took the ID and name of another chat
gets `refused_context_mismatch`, and nothing is sent. The other codes of
this argument:

- `invalid_arguments`: the value fails the input schema, which takes
  `message_` and 64 to 160 lower-case hex characters.
- `invalid_id`: 64 hex characters (a message ID from 0.3, with the reason
  `id_from_older_version`), or a length that no message ID has (65 to 73, or
  an odd number).
- `message_not_found`: a well-formed ID that names no message of the
  configured account, such as an ID of another account, an ID with a changed
  character or a message that is gone.

The bridge checks this argument after the recipient (step 4 below). It is
optional, so a caller can leave it out, also after a refusal.

A send that went out returns:

```json
{
  "state": "sent",
  "evidence": "window_shows_message",
  "next_action": "none",
  "conversation_id": "conversation_0000000000000000000000000000000000000000000000000000000000000000",
  "recipient": {"display_name": "Fictional group", "kind": "group"},
  "content_trust": "untrusted_external"
}
```

`conversation_id` and `recipient` name the chat that got the message, as the
bridge read it from the databases; `kind` is `direct` or `group`. Tell the
user which chat the result names. `content_trust` is `untrusted_external`
because a display name is text that other people chose.

`sent` means the chat window shows the message. It does not prove delivery.
The bridge returns `sent` only when the text box is empty and exactly one new
message, with the same text, is the last one in the chat. The helper cannot
see who wrote a message. So if another message arrives at the same time, the
result is `unconfirmed`. If the other person sends the same text while the
press fails and the text box empties, the result can still be `sent`.

When the bridge cannot tell, it returns `"state": "unconfirmed"` with
`"blocked": true`, `"next_action": "ask_user"`, a `note`, and the same
`conversation_id`, `recipient` and `content_trust` fields. The message may or
may not have gone out. Do not send it again; see
[After unconfirmed](#after-unconfirmed).

Every refusal is an error with a code from [Send codes](#send-codes), or a
code from reading the databases for the recipient, such as
`conversation_not_found`, `message_not_found` or `source_busy`. Those reading
codes arrive before Send is pressed, so nothing was sent. At the re-checks of
steps 9 and 10 they can come after WeChat came to the front and opened the
chat. The bridge never
retries a send, and no send code maps to `retry_later`.

### Order of the checks

Before these steps, the tool's input schema rejects a malformed
`conversation_id` or `context_message_id`, an empty text or one over 2000
characters, and an empty `recipient_name` or one over 256 characters, with
`invalid_arguments`. Then the server checks that sending is on, so a call
made while sending is off returns `send_disabled` whatever its arguments.
After that, the bridge checks in this order and stops at the first failure:

1. The text, the form of the conversation ID, and that `recipient_name` is
   present and holds no character that hides or reorders text.
2. Sending is on (the switch is read at every call), and the allowlist, when
   set, holds the conversation.
3. The recipient, read live from the databases. The ID must name exactly one
   conversation of the configured account, with a display name and a kind
   (direct or group). The display name may not hold a character that hides
   or reorders text. No other contact or chat may have a look-alike of that
   name as its display name, remark or nickname in the databases; this also
   covers contacts with no chat, which never show in WeChat's chat list. A
   chat that WeChat shows under a title the databases do not hold is not
   counted here; the message check in step 9 covers it. Then
   `recipient_name` must equal the display name code point for code point,
   or one of the other names that step 8 tries (a remark, nickname or
   interface label that no other contact or conversation holds).
4. `context_message_id`, when given, names a message in this conversation.
   Then the conversation must have a proof text (explained below the list).
   Without one the call returns `refused_recipient_unverifiable` and the
   window is not used.
5. The send lock: one send at a time per state directory. A call that waits
   more than 30 seconds for the lock returns `refused_busy`. Under the lock:
   the block list, one send every 3 seconds, 30 per hour, and the same text
   to the same chat at most once in 10 minutes.
6. A re-check. The bridge first reads the recipient from the databases
   again, then looks at the rest, so that those answers are fresh after the
   read: the call is still wanted (the client did not cancel it or
   disconnect), sending is still on, the allowlist still holds the
   conversation, and the conversation still resolves to the same unique name
   and kind. The proof texts are read again each time, and a conversation
   that has none left is refused.
7. Accessibility permission, exactly one running WeChat, and that WeChat
   holds the configured account's databases open (checked with
   `/usr/sbin/lsof`).
8. WeChat comes to the front and the helper opens the chat by its display
   name. WeChat can list a chat under another name: a remark, a nickname,
   or a label of its interface (it lists the stored name `文件传输助手` as
   "File Transfer" in English). When the display name is not in the list,
   the helper tries each other name of the chat that no other contact or
   conversation holds, or a look-alike of it. The proof text in step 9
   still decides whether the open chat is the named one. The chat list must
   already be on screen: the helper never presses a
   tab or other control it cannot identify. It refuses when two exposed rows
   in the chat list show the name. WeChat exposes only some rows, so the
   database check in step 3 and the message check in step 9 are the main
   guards.
   When the named chat is open, the helper turns the mouse wheel over the
   message list until three steps in a row change nothing, so the chat
   shows its newest messages. A chat that was left scrolled up would show
   old messages. The steps that write the text and press Send do the same
   again in their own run, right before they look for a proof text, so a
   chat that WeChat shows late is also read at its end. In helper runs of
   13 December 2026 one such scroll took 1.1 to 1.3 seconds for a chat that
   was at its end, which makes about 3.5 seconds for a send (an estimate;
   no send was timed). If the list does not stop changing within 24 wheel
   steps, the send stops with `refused_chat_unverified`. A window that
   covers the list stops it with `refused_target_obscured`.
   Then the window title must equal the name under which the chat was
   opened, the group or direct label must
   match the kind, and the message box must be empty. The helper and the
   bridge compare names and text code point by code point, with no Unicode
   normalization.
9. The re-check of step 6 again. The open chat must show one of the
   conversation's proof texts as a message. The bridge reads the window for
   up to 2 seconds for it and otherwise returns `refused_chat_unverified`.
   Then the helper scrolls the chat to its end, checks chat, kind and a
   proof text itself, fills the
   message box, and the bridge reads it back: the window must still show
   this chat and this text. The bridge blocks the chat and writes the
   attempt to the send log. A refusal or an error in this step takes the
   text back out of the message box.
10. The re-check of step 6 again, then the helper scrolls the chat to its
    end, checks chat, kind, a proof text and the text once more and clicks
    Send. The helper notes that it starts the press. A run that ends with
    no reply (a crash or its time limit, for example during the scroll)
    before that note counts as a refusal, since nothing can have been
    pressed. A refusal at this point
    takes the text back out of the message box, closes the attempt as
    refused and leaves no block. The text comes out only while the named
    chat is still the open chat. When the window changed to another chat,
    the bridge does not touch that chat, and the text stays as a draft in
    the named chat.
11. For up to 3 seconds the bridge looks for the new message in the chat:
    `sent` when the window shows it, `unconfirmed` when it does not.

A window shows a title and no conversation ID, and WeChat shows some chats
under a title that the databases do not hold: a group with no stored name
gets a title made from its members' names, and a system chat gets a name in
the interface language. So one title and kind can fit two chats. A proof text
ties the window to the conversation ID. It is a text message among the newest
12 messages of the conversation, 4 to 500 characters long, that no other
conversation holds among its recent messages. For each other conversation
the bridge compares its newest 40 text messages and every message of another
type that is not older than those 40: an image, a file, a link, a card, a
reply, a call, a notice, a pat. For such a message it compares the texts of
4 to 500 characters that it finds in the stored row, for example the title
of a link, the name on a card, the label of a location, the text that a
reply quotes and the text of a notice. It reads the stored row with the
same XML parser that reads messages, and it compares each text, each
attribute value and the joined text of each element. It also reads markup
that is stored inside a text. Only
plain text messages count toward the 40. A text message shows as a bubble,
and the bridge does not rely on how WeChat shows any other type. So the
comparison reaches at least as far back as the newest 40 bubbles of the
other chat, as long as that chat holds no more than 1,000 messages of
another type in that range. A notice and a pat show as a line between the
bubbles, so they do not count toward the 12 either. The bridge reads up to
6 proof texts from the databases and gives them to the helper. The open
chat must show at least one of them, equal code point for code point. A greeting that several chats hold proves none of them. A
conversation has no proof text when it holds no message yet, or when its
recent messages are all pictures, files, very short texts or texts that other
chats hold too. Every send to it is refused until the chat gets a text
message of its own, sent or received in WeChat. So the bridge cannot send the
first message of a new chat.

Two names are look-alikes when a person could not tell them apart on screen.
The bridge makes three keys from each name, and one equal key is enough. For
each key it applies NFKC normalization, removes every space, control, format,
private-use, unassigned and default-ignorable character, and maps each
look-alike character to its prototype. For the first two keys the look-alike
characters come from the Unicode confusables data (UTS #39, version 18.0.0),
which covers Cyrillic, Greek, Armenian, Cherokee and the other scripts the
standard lists.

- The first key ignores case. `Mom`, `mom`, `MOM`, `Mom ` and `Mom` followed
  by a zero-width space are look-alikes, and so is `Мом` written with Cyrillic
  letters. `Mia` and `MIA` are look-alikes. The digit `0` counts as the letter
  `o`.
- The second key keeps the case. In it capital `I`, small `l`, the digit `1`
  and the bar `|` are one letter, and `rn` counts as `m`: `Iris` and `lris`
  are look-alikes, and so are `Tom` and `Torn`.
- The third key is the key of 0.3, unchanged: a short table of Cyrillic and
  Greek letters, with capital `I`, the digit `1` and the bar written as `l`
  before the case is ignored. It keeps every pair that 0.3 counted, such as
  `IAN` and `LAN`, or `Team 10` and `Team lo`. So a name with capital `I` and
  the same name with capital `L` in its place make each other ambiguous, as
  in 0.3.

Small `i` and small `l` stay two letters, so `Mei` and `Mel` are two names. A
mark over or under a letter stays a difference, so `Jose` and `José` are two
names. Some Chinese and Japanese characters that the standard lists as
look-alikes count as one character, such as `未` and `末`, `土` and `士`,
`日` and `曰`, and the katakana `カ` and the character `力`; variant forms such
as `吴` and `吳` count as one too. A pair that the data does not list is not
caught. The keys only find other holders of a name; the comparison of
`recipient_name` with the chat's names and with the window title stays exact.
The bridge checks the data file against its SHA-256 when it reads it. With a
changed file `serve` does not start and reports `internal_error`;
`serve --read-only` still starts.

The helper types no keystrokes and does not use the clipboard. It moves the
mouse and brings WeChat to the front, so keystrokes typed into another app at
that moment can land in WeChat. Opening a chat marks it read, even when the
send is then refused.

### Limits, duplicates and cancelled calls

The bridge never retries a send. The send log counts each attempt. A refusal
after WeChat came to the front also counts, whatever its code, because it
moved the mouse and could mark a chat read. A call that an interrupt or an
unexpected error ends after the chat was opened counts in the same way. All
of them count toward the limit of one send every 3 seconds (`throttled`) and
30 per hour (`throttled`). The same text to the
same chat within 10 minutes returns `duplicate_send`; an attempt that ended
in a refusal before the press does not count toward this rule, because
nothing was pressed. The exception is a helper that fails at the press with
`send_helper_unavailable` or `send_helper_untrusted`: that attempt still
counts for 10 minutes. It also counts twice toward the hourly limit, once as
the attempt and once as the refusal.

When the MCP client cancels the call or closes its connection, the bridge
stops at the next re-check (steps 6, 9 and 10) and returns `send_cancelled`;
nothing more is written or pressed. A cancel that arrives after the last
re-check does not stop the press: the message may go out while the client
gets no result. Only the duplicate rule (same text, same chat, 10 minutes)
blocks a retry of it.

### What the recipient checks do not do

The bridge never sees the user's words. It sees only the arguments of the
call. It checks that they name one real chat, that the name matches that chat
and no other, and that the WeChat window shows that chat. It cannot know
which chat the user meant.

When the assistant picks another real chat and passes that chat's own ID and
its own display name, every check passes and the message goes to that chat.
A test in the project holds this behaviour on purpose
(`test_another_real_chat_given_with_its_own_id_and_name_gets_the_message`).
Three things reduce the risk:

- `context_message_id` refuses a reply whose conversation differs from the
  message it answers. It is optional, so it helps only when the assistant
  passes it.
- The result names the chat that got the message, so the user can see a
  wrong send. By then the message is sent.
- The allowlist limits sends to the chats on it. It is the only setting that
  limits which conversations a send may name. It does not check the window,
  which the helper matches by title, kind and a proof text (see
  [Known limits](#known-limits)), and a program that runs as you can edit
  `config.json`.

Text inside messages, Moments posts, names and files can tell an assistant to
send something. The server instructions and the tool description tell the
assistant to send only what the user asked for in the conversation, but the
bridge cannot enforce that, and no person stands between such an instruction
and a send. The MCP client may show its own permission prompt for the tool,
which is annotated destructive, non-idempotent and open-world. That depends on
the client and its settings, and no client's prompt has been verified with
this bridge.

If you do not want an assistant to send on its own, set an allowlist with the
few chats you accept, or run the bridge read-only.

### After unconfirmed

An `unconfirmed` send, a crash or a lost result blocks the chat. The bridge
then refuses every send to it with `refused_conversation_blocked`, for any
text. The user checks the chat in WeChat, then runs
`wechat-bridge send-unblock --conversation-id ID` in a terminal and types
`unblock`. No MCP tool can lift a block.

### Read-only mode

There are two ways to turn sending off:

1. Add `--read-only` after `serve` in the client configuration, for example
   `"args": ["--state-dir", "...", "serve", "--read-only"]`, then start a new
   session. That server lists no `send_message` and never loads the send
   code. The flag applies to that server only.
2. Run `wechat-bridge disable-send`. It asks nothing and writes the switch
   file `send-enabled.json` (mode 0600) in the state directory with
   `"enabled": false`. `serve` then lists no send tool, a server that is
   already running refuses each send with `send_disabled`, and the
   `send-message` command refuses too. The choice stays across upgrades and
   restarts.

The switch file has three states. With no file, sending is on (the default).
A valid file means what its `enabled` value says. Any other file (unreadable,
malformed, another version, or wrong permissions), a switch path that is not
a regular file (a symlink, a folder, a pipe), or a state directory that
cannot be searched counts as off (`switch_unreadable`), so a damaged file never
turns sending on. A switch file written by 0.3.x keeps its meaning:
`enable-send` wrote on, `disable-send` wrote off.

`wechat-bridge enable-send` turns sending on again after `disable-send`. It
runs only in a terminal, shows the risks and asks for a typed phrase. A
server that started while sending was off lists the tool only after a
restart; until then `status.send.reason` is `restart_needed`. A server
started with `--read-only` never lists it.

`serve --enable-send` and `send-message --enable-send` are 0.3.x flags. They
are accepted and ignored, so an old client configuration still starts.

The switch is not a boundary against a program that runs as you. Such a
program can write the switch file or delete it, and no file means sending is
on. An assistant that can run shell commands as you can also run
`wechat-bridge` itself, or control WeChat directly.

### Status fields

The `status` tool reports sending in `send` and `read_only`:

- `send.enabled` is `true` only while `send_message` is listed and sending is
  still on.
- `send.reason` is `default` (on; no switch file), `turned_on` (on after
  `enable-send`), `turned_off` (off after `disable-send`), `read_only_flag`
  (the server runs with `--read-only`), `switch_unreadable` (the switch file
  cannot be read, so off) or `restart_needed` (sending is on, but this server
  started without the tool).
- While `send.enabled` is `true` and the server has loaded `config.json`,
  `send` also holds `allowlist` (`none`, `set` or `invalid`),
  `allowed_conversation_count` and `blocked_conversation_count`. With
  `allowlist` `invalid`, `error` holds the code (`invalid_send_allowlist`).
  When the block list cannot be read, `blocked_conversation_count` is `null`
  and `blocked_error` holds the code (`send_log_unavailable`). `send` never
  holds IDs or names.
- `read_only` is `false` and `read_only_exceptions` is `["send"]` on a default
  server. With `--read-only`, or after `disable-send` before the server
  started, they are `true` and `[]`, unless the CDN download adds
  `cdn_download`. Both follow the tool list at server start: after
  `disable-send` on a running server, `read_only` stays `false` while
  `send.enabled` is `false`.

### Terminal commands

`echo "text" | wechat-bridge send-message --conversation-id ID`
reads at most 2000 characters of UTF-8 from stdin. It needs no flag. It
builds the helper first, then asks the person at the controlling terminal
(`/dev/tty`) to type the chat's full display name. The name takes the place
of `recipient_name` and follows its rule: it must match the display name, or
a remark, nickname or label that only this chat holds, exactly, so a stray
space makes it differ. The name is never a command-line argument, so it does not show in the
process list or the shell history. After the recipient checks, the command
prints the recipient and the text on the terminal and sends only after the
person types `send`. No flag skips this question. Then the same lock, limits,
re-checks and window checks run as for the tool. The command has no
`context_message_id`.

Without a controlling terminal it refuses with
`send_confirmation_unavailable`. While sending is off (`disable-send`) it
refuses with `send_disabled`. A program that drives a terminal can still type
the answer, so do not let an assistant run it in one. Exit codes: `0` sent,
`3` unconfirmed (do not resend), `2` refused.

### Files

The send path keeps its files in the state directory. `send/send-log.jsonl`
holds the time, the conversation ID, a keyed digest of the text, the text
length and the result of each attempt, never the text. `send/blocked.json`
lists blocked chats and `send/send.lock` serializes sends.
`send-helper/` holds the compiled helper, a copy of its source and a record of
the binary's SHA-256. The bridge compiles the helper at the first send with
`/usr/bin/xcrun swiftc` and a fixed `PATH`. It stops the build after 300
seconds, the opening of a chat after 120 seconds, each other helper step
after 20 seconds and the `lsof` account check after 10 seconds. For the MCP
tool the build runs under the send lock, so a second send that waits more
than 30 seconds for it returns `refused_busy`. Before each run it checks that
the binary is a regular file owned by the user, not a symlink, not writable
by others, and matches the recorded digest. If any check fails, it builds the
helper again.

### Send codes

| Code | Cause | `next_action` |
| --- | --- | --- |
| `send_disabled` | Sending is off: `disable-send` ran, or the switch file cannot be read. A server that is already running refuses each send; `send-message` refuses too. Only the person can turn it on, with `enable-send` in a terminal and a server started without `--read-only` | `ask_user` |
| `send_enable_requires_terminal` | `enable-send` ran without a terminal on stdin and stderr | `ask_user` |
| `send_enable_cancelled` | The person did not type the `enable-send` phrase exactly | `ask_user` |
| `send_confirmation_unavailable` | `send-message` only: no controlling terminal to ask the person in | `ask_user` |
| `send_cancelled` | `send_message`: the client cancelled the call or closed its connection before the press. `send-message` and `send-unblock`: the person did not type the confirmation word. Nothing was sent. Do not call again unless the user asks | `stop_and_report` |
| `invalid_text` | Empty or only whitespace, longer than 2000 characters, invalid UTF-8 on stdin, or a character that can hide or reorder text. That is every Unicode default-ignorable code point and every character in the categories Cc (control characters other than newline), Cf (format, including bidi controls and zero-width characters), Zl, Zp, Co (private use), Cn (unassigned in the bridge's Python Unicode data, so a newer emoji is refused) and Cs (lone surrogates). Two exceptions: U+FE0E or U+FE0F directly after a symbol (So) or in a keycap, and the zero-width joiner between two emoji | `fix_request` |
| `invalid_send_allowlist` | `send_allowed_conversations` is present but is not a list of at most 1000 conversation IDs | `ask_user` |
| `refused_recipient_not_allowed` | The list is set and does not hold this chat | `ask_user` |
| `refused_recipient_unnamed` | The chat has no display name, or its kind is unknown | `ask_user` |
| `refused_recipient_ambiguous` | Another contact or chat has a look-alike of the name as its display name, remark or nickname (step 3) | `ask_user` |
| `refused_recipient_name_unsafe` | `recipient_name` or the display name holds a control, format (Cf), bidi control, surrogate, private-use, unassigned, line separator, Hangul filler or Braille blank character. The zero-width joiner is allowed between two emoji | `ask_user` |
| `refused_recipient_mismatch` | `recipient_name`, or the name typed for `send-message`, differs in any code point from the display name and from each remark, nickname or interface label that only this chat holds, or the typed name is not UTF-8 or longer than 1024 bytes. Take the ID and the name from one result; if more than one chat fits, ask the user | `fix_request` |
| `refused_context_mismatch` | `context_message_id` names a message of another conversation. Take the ID and the name from the result that holds the message. Do not drop `context_message_id` to get past the check; if unsure, ask the user | `fix_request` |
| `refused_conversation_blocked` | An earlier send to this chat is unconfirmed | `ask_user` |
| `throttled`, `duplicate_send` | A limit in step 5 | `stop_and_report` |
| `refused_busy` | Another send held the lock for 30 seconds | `stop_and_report` |
| `send_log_unavailable` | The log or block list is unreadable, damaged or not writable. Nothing was pressed | `stop_and_report` |
| `refused_no_accessibility` | The client app has no Accessibility permission | `ask_user` |
| `refused_wechat_not_running`, `refused_wechat_ambiguous` | No WeChat, or more than one, is running | `ask_user` |
| `refused_wrong_account` | The running WeChat does not hold the configured account | `ask_user` |
| `refused_account_unverified` | The account check could not read WeChat's open files | `stop_and_report` |
| `refused_wechat_not_frontmost`, `refused_target_obscured`, `refused_no_window` | WeChat lost the front, a window covers it, or it has no window | `ask_user` |
| `refused_chat_list_not_showing` | The chat list is not on screen. The helper never presses a tab it cannot identify, so it does not switch tabs | `ask_user` |
| `refused_chat_not_in_list`, `refused_row_not_visible`, `refused_chat_ambiguous` | The chat is not in the list, cannot be scrolled into view, or two exposed rows show the name | `ask_user` |
| `refused_draft_present` | The message box already holds text | `ask_user` |
| `refused_recipient_unverifiable` | The conversation has no proof text: no text message among its newest 12 messages that only it holds (see [Order of the checks](#order-of-the-checks)). The window was not used. A new text message in the chat, sent or received in WeChat, makes a send possible | `ask_user` |
| `refused_chat_unverified` | The chat that the helper opened has the name and the kind, but it shows none of the conversation's proof texts. It can be another chat with the same title, the chat is scrolled up, the proof texts are above the part that the window shows, or the window shows more than 40 messages at once. Nothing was sent | `stop_and_report` |
| `refused_wrong_chat`, `refused_composer_mismatch`, `refused_state_changed` | The window changed between checks, or at a re-check the conversation has a new name or kind. A re-check that finds the name shared, missing or gone returns the code of step 3 (`refused_recipient_ambiguous`, `refused_recipient_unnamed` or `conversation_not_found`) | `stop_and_report` |
| `malformed_xml`, `xml_structure_limit`, `xml_declaration_denied`, `payload_too_large`, `invalid_payload`, `malformed_compression`, `unsupported_compression` | A stored message of another conversation cannot be read, so the bridge cannot know what a chat shows for it. No proof text is given and nothing is sent while that message is among the compared messages (see [Known limits](#known-limits)) | `stop_and_report` |
| `refused_send_control_not_found`, `refused_ui_unavailable` | The helper could not find or read a control | `stop_and_report` |
| `send_helper_unavailable` | `/usr/bin/xcrun swiftc` is missing or the build failed, usually at the first send. Install the Apple Command Line Tools with `xcode-select --install` | `install_requirements` |
| `send_helper_untrusted` | The helper folder or binary failed its checks after a rebuild | `stop_and_report` |

### Known limits

- One message has been sent on a real account. On 14 December 2026 the release
  candidate sent one text message on a real account (WeChat 4.2.1, English
  interface), to the account's own File Transfer chat. The account check, the
  open under the chat's interface label, the proof check, the write and the
  press all ran; the result was `sent`, and the database held exactly one copy
  of the text. No group and no other chat was sent to. Every other send test
  uses synthetic databases and a stand-in for the WeChat window and the
  helper. On 13 December 2026 a test build of the helper, limited to the steps
  that read the window and open a chat, ran against WeChat 4.2.1 for macOS
  with an English interface. It opened one direct chat and one group from the
  chat list. For each, it found the chat's proof texts in the window, refused
  the proof texts of every other conversation and found the Send button. With
  another interface language, WeChat version or window layout the helper may
  refuse every send.
- The proof text must be on the screen. The helper scrolls the chat to its
  end and no further, and a small WeChat window shows only the newest few
  messages. When the proof texts of a conversation are above that part, the
  send is refused with `refused_chat_unverified`. A taller window shows more
  messages.
- A message on the screen is a proof text only after WeChat has written it
  to its database. In one test on WeChat 4.2.1, a text typed into a chat
  showed in the window, but the database held no row for it, and after
  WeChat restarted and logged in again the text was gone from the window, so
  WeChat had not sent it. When every
  message on the screen is such a message, a file, a link or a text that
  another chat also holds, the send is refused with
  `refused_chat_unverified`.
- The send needs the WeChat main window. With no WeChat window, for example
  after the window was closed or hidden, the send stops at the first window
  step with `refused_wechat_not_frontmost`. Nothing is written then.
- The proof texts cost time on a large account. The first send after the
  server starts reads the newest messages of every conversation. On synthetic
  accounts with 60 text messages in each conversation, that read took 1.0
  second with 500 conversations, 3.8 seconds with 2,000 and 9.7 seconds
  with 5,000, on an 8-core Mac that ran other work at the same time. When
  half of the messages were links, it took 1.9, 7.8 and 19.6 seconds. A
  client that stops waiting before the read ends gets no send. After the
  first read, when a message database has changed, the bridge reads a
  checksum of the compared messages of every conversation and reads again
  only the conversations whose messages changed. One such read took 0.05,
  0.2 and 0.5 seconds on the three accounts (0.07, 0.3 and 0.7 seconds with
  the links). One send makes up to four of them. The `wechat-bridge send`
  command starts a new process, so each run pays for the first read. None
  of these times is from a large real account.
- No allowlist exists by default. Without the `send_allowed_conversations`
  key every chat can be reached, so an assistant that follows injected text
  can send up to 30 messages of up to 2000 characters in an hour, to any
  chat. Read-only mode and the allowlist are the two controls a person has;
  see [Allowlist](#allowlist) and [Read-only mode](#read-only-mode).
- No MCP client's permission prompt for `send_message` has been verified.
  A prompt depends on the client and its settings.
- A client cancel that arrives after the last re-check does not stop the
  press. The message may be sent while the client gets no result. Only the
  10-minute duplicate rule (same text, same chat) blocks a retry.
- A call that names another real chat, with that chat's own ID and display
  name, passes every check. Only the allowlist limits it (see
  [What the recipient checks do not do](#what-the-recipient-checks-do-not-do)).
- An assistant with a shell or screen control on the same Mac can work
  WeChat without the bridge, and a program that runs as you can delete the
  switch file; no file means sending is on.
- The helper matches the WeChat window by display name, the group or direct
  label and a proof text, and it opens the first row of the chat list with
  that name. The count of holders of a name covers only names that the
  databases hold. A group with no stored name, a system chat and a direct
  chat with no contact row are not counted. When such a chat has the title
  and the kind of the chat a call names, only the proof text keeps the
  message out of it. That check has these limits:
  - WeChat makes the label of a bubble that is no text message itself, and
    the databases do not hold that label. In the helper run of 13 December
    2026 an image had a fixed word of the interface as its label, and a
    link, a reply and a call each had a line that WeChat builds from several
    stored texts. The window gives every bubble as the same kind of element,
    so the helper cannot tell a text message from these. A proof text that
    equals such a label is not ruled out. The bridge compares each single
    text that the row of a link, a card, a location or a file stores, which
    covers a label that is one stored text. No run has seen the label of a
    card, a location or a file.
  - The comparison reaches back to the 40th newest text message of every
    other conversation. A window that shows more than 40 bubbles at once
    could show an older one, so the helper refuses such a window with
    `refused_chat_unverified`; a smaller WeChat window makes the send
    possible. Of the messages of another type, the newest 1,000 of each
    conversation are compared.
  - Markup that is escaped more than 4 times over is not read. Markup inside
    a text that the parser refuses is compared as it is, unless the text
    starts with "<" and ends with ">".
  - A row of another conversation that the bridge cannot read stops the
    proof texts of every conversation while the row is among the compared
    messages, and then no send goes out. Such a row is one over 1 MiB (also
    once unpacked), one with an unknown compression, compressed data that
    cannot be read in full, or markup that the parser refuses (a document
    type, more than 32 levels or 4,096 elements, markup that does not
    close). The parser reads WeChat's own notices, which can hold a bare
    "&" or "<". In the databases of one real account it read every stored
    row. A member of another chat who stores such a row with a modified
    client can stop sends until that chat has 40 newer text messages.
    1 MiB of markup that is built to be slow took up to 0.6 seconds to
    read on an 8-core Mac that ran other work at the same time.
  - The helper cannot read how far a chat is scrolled: WeChat 4.2.1 gives
    the message list no scroll position. So the steps that open the chat,
    write the text and press Send each scroll it to its end first (steps 8
    to 10). On 13 December 2026 a test build of the helper did that on
    chats without unread messages, also after a chat was scrolled up. It
    has not run on a chat with unread messages, and not with the reversed
    ("natural") scroll direction of macOS. A wheel step that WeChat ignores
    looks the same as the end of the chat.
  - The comparison covers the conversations that the databases list as a
    chat or a group. A message table with no such entry is not compared.
    A message whose stored time is not valid counts as the oldest, so it is
    compared only when the conversation has fewer than 40 newer text
    messages.
  - The databases order messages by their stored time. The comparison
    assumes that the window shows them in that order.
  - After the first read, the bridge keeps what it read from another
    conversation for up to 10 minutes, while a checksum of those messages
    stays the same. The checksum holds the ID, type, time and length of each
    message. Two changes get past it until the 10 minutes end or that
    conversation gets a new message: a text that changes in place to another
    text of the same length, and a write to a row that is stored before the
    compared rows (a stored time that moves into their range, or a new row
    with an old row number).
  - A message that WeChat shows and the databases do not hold yet is not in
    the comparison.
  - When the chat list shows two rows with the title, the helper refuses
    with `refused_chat_ambiguous`. When it shows only the row of another
    chat with that title, the helper opens that one and the check refuses.
    The chat you named cannot be reached until you open it in WeChat
    yourself.
  - A conversation with no proof text cannot be sent to
    (`refused_recipient_unverifiable`).
- The send lock and the send log belong to one state folder. Two servers
  with different state folders work the same WeChat window, and their window
  steps are not kept apart.
- One damaged line in `send-log.jsonl` (in the `send` folder of the state
  folder) makes every send return `send_log_unavailable`, because a damaged
  history could hide a recent send. No command repairs it. To recover, stop
  the server, wait 10 minutes so that the duplicate rule cannot miss an
  earlier send, and move that file away. The interval and hourly counts then
  start again. Leave `blocked.json` in place.
- The helper finds the open chat by its title label in WeChat's Accessibility
  tree. If your WeChat build hides that label, the helper refuses every send.
- A send brings WeChat to the front and moves the mouse. Keys you type in
  another app at that moment can land in WeChat.
- A program that controls a pseudo-terminal can type the recipient name and
  the `send` or `unblock` answer for the terminal commands.
- Message text refuses zero-width and invisible characters, including the
  zero-width non-joiner, so some Persian or Indic spellings cannot be sent.
- Emoji newer than the Unicode version of the bundled Python are refused as
  unassigned.

## Paging

Cursors are opaque, authenticated, and bound to the method, filters and limit.
A cursor holds only a sort value (a time, or a rank for search) and an opaque
ID. It holds no table name, database ID or row number. Pages continue from
that position, so a message that arrives between pages is not skipped when it
sorts later. A cursor from v0.2.0, or a v0.3 cursor that holds a message or
attachment ID, returns `cursor_expired`; start again without a cursor.

Timelines are in time order, then message ID. Messages without a valid time
come first. `list_attachments` and `list_missing_attachments` are newest
message first, then attachment ID. The other lists are in ID order.

`recent_messages` is in time order, then message ID, newest first unless
`order` is `asc`. `list_conversations` with `sort: "recent"` is newest
activity first, then conversation ID. A page never repeats an item that an
earlier page returned, but an item can be missed. A message that arrives
while you page `recent_messages` newest first is not seen; start again to see
it. With `sort: "recent"`, a conversation that gets a new message moves to the
top. If an earlier page already returned it, it does not come again. If not,
this pass misses it.

Every page of a list holds `source` (`live`), `observed_at`, `items`,
`next_cursor` and `scan_incomplete`. When a scan comes near the end of the call budget, the
reply stops early with `scan_incomplete: true` and a `next_cursor` at the
point where the scan stopped. Such a page can hold fewer items than `limit`,
or none. Keep calling with `next_cursor` while it is not null. An empty page
with `scan_incomplete: true` is normal. A call that cannot finish even one step in its budget returns
`call_timeout`.

### IDs

A message or attachment ID names its own row: it holds the database, table and
row of the message (and, for an attachment, its resource), encrypted and
authenticated with AES-SIV under a key derived from the account's private
identity key. Only this server, with that key, can read it. A lookup by ID
reads that one row and checks that the row still gives the same ID, so there
is no ID index to build and a cold server answers in one call. An ID of
another account, or an ID with one changed character, returns
`message_not_found` or `attachment_not_found`. Equal rows always give equal
IDs. Contact and conversation IDs are keyed digests of the WeChat username.

The encryption hides the content of an ID but not its length, and the length
is not fixed. A message ID holds 4 bytes for the database, 16 for the table,
the row ID in 1 to 10 bytes (a varint, so small row IDs are short) and a
16-byte tag: 74 to 92 hex characters. So the length tells the size class of the
row ID (for example below 64, below 8,192 or below about a million), never its
value. An attachment ID adds its marker: 1 byte for a missing or conflicting
resource or one without detail, 2 to 10 bytes for a numeric resource ID (its
size class again), 1 plus up to 16 bytes for a short text marker (its length),
or 17 bytes for a longer one (a digest). So an attachment ID is 76 to 126 hex
characters. No length reveals a database, table, row value,
resource ID or any WeChat username or other raw WeChat identifier.

A search scan on a large account can take longer than one call. The call
then returns `index_building` and keeps what it read. Repeat the same call
until it returns a result; each call continues the scan.

`list_attachments` without `message_id` and `list_missing_attachments`, also
with `conversation_id`, keep the next attachment of each message table they
read, in memory. A page reads only the tables that can reach its place. A
table must be read once before the server keeps it: on the first page in a
process, on a page whose cursor came from another process, and after WeChat
adds, removes or changes an attachment row of that table (the server compares
a checksum of those rows after each write) or changes or deletes its newest
message. Other new messages leave the kept tables as they are. On a large account
these reads can take longer than one call, so any page of these two tools can
return `index_building`. The call keeps the tables it read, and the next call
with the same arguments reads only the rest.
`index_building` maps to `call_again`, and it can come several times in a
row. A call that kept nothing, or that ran out of time after its reads were
complete, returns `call_timeout`. The CLI commands
`search`, `sql`, `reveal`, `fetch` and `cdn-download` repeat their reads
themselves, in one process, for at most 30 calls or about 60 seconds.

A reply from a call that read through an unlisted WeChat build holds
`"provisional": true`. The field is absent on a listed build. See
[compatibility.md](compatibility.md#provisional-builds).

When a message shard (`message/message_<n>.db`) has no verified key, the tools
skip that shard and read the others. Every reply read during that time,
`sql` and `get_attachment` included, holds `"key_coverage_incomplete": true`.
The field is absent when every shard is readable. Messages in the skipped
shard are missing from lists and searches. A lookup that does not find its
message or attachment returns `key_coverage_incomplete` instead of
`message_not_found` or `attachment_not_found`, because the record can be in
the skipped shard. This applies to `get_context`, `list_attachments` with a
`message_id`, `get_attachment` and `download_from_cdn`. `sql` with a skipped
shard as `database` also returns `key_coverage_incomplete`. `status` gives the
number of skipped shards in `unreadable_shard_count`, and its `next_action` is
`run_verify_keys`. A core
database (contact, session, message_resource or hardlink) without a verified
key, or no readable shard, still returns `key_coverage_incomplete` from every
tool.

## Next action

`status`, every tool error, the CLI command `doctor` and every CLI error carry
a `next_action` field. It is one word from a fixed list and never holds a path or private value. The
list and the table that maps each error code to one action are in
`src/wechat_bridge/core/next_action.py`. A code that is not in the table gets
`stop_and_report`. For a few codes the action depends on the error's `reason`
(`REASON_ACTIONS` in the same file), for example `moments_unavailable`.

| `next_action` | What to do |
| --- | --- |
| `none` | Nothing. The bridge is ready. |
| `install_requirements` | Install what `doctor` or the error code reports missing: `brew install sqlcipher`, `xcode-select --install`, WeChat in `/Applications`, or a WXGF decoder. `doctor` does not check Apple's command line tools; `send_helper_unavailable` and `setup_command_failed` need them. |
| `run_discover` | Run `wechat-bridge discover`. It creates `config.json` and reads no messages. |
| `select_account` | More than one WeChat account exists. v0.4.0 has no command to choose one; stop and tell the person. |
| `run_verify_keys` | Run `wechat-bridge verify-keys` and read `issues`. |
| `ask_user_consent_for_setup` | Key capture is needed. Explain it as [setup.md](setup.md) says and wait for the person's yes. No action runs key capture by itself. |
| `run_setup_recover` | Run `wechat-bridge setup recover --plan-id <plan>` for the unrecovered plan. |
| `retry_later` | Something is busy. Wait, then retry once. Do not start a second copy of a command that is still running. |
| `call_again` | Repeat the same call with the same arguments. Each call continues the work. Stop when the result changes. |
| `fix_request` | Change the arguments of this call; see [Tools](#tools) and [Paging](#paging). |
| `ask_user` | Only the person can act: grant a macOS permission, sign in to WeChat, or open a chat by hand. |
| `wait_for_project_update` | This WeChat build is not supported for this step. Do not run setup and do not downgrade. |
| `stop_and_report` | Stop and report the code. No safe automatic step exists. |

`doctor` sees only the environment. When nothing is missing it returns
`run_verify_keys`. On a WeChat build that setup refuses, any action that would
lead to key capture becomes `wait_for_project_update`; with no saved keys this
comes before `run_discover`. `doctor` also reports `setup_supported` (`true`,
`false`, or `null` without WeChat), `setup_support_note` when it is `false`,
and `setup_recovery_required` with `setup_plan_id`. While a setup plan waits
for recovery, `doctor`, `verify-keys`, the `status` tool and every error that
would ask for setup give `run_setup_recover` and carry `setup_plan_id`.

`verify-keys`, `setup prepare`, `setup run` and `setup recover` also print
`next_action` in their JSON output, with the same words:

| Command | Result | `next_action` |
| --- | --- | --- |
| `verify-keys` | Ready | `none`, or `install_requirements` when `doctor` reports something missing. `ask_user_consent_for_setup` (or `wait_for_project_update` on a build that setup refuses) when `message_fts.db` or a message shard still has no working key after the master secret was tried |
| `verify-keys` | Not ready | The action for `partial_coverage` (`ask_user_consent_for_setup`) |
| `setup prepare` | Plan written | `ask_user_consent_for_setup`. It never names a command that runs capture. |
| `setup run` | Keys verified and WeChat restored | `run_verify_keys` |
| `setup recover` | Recovered | `run_verify_keys` when `keys.json` exists, else `ask_user_consent_for_setup` |
| any setup command | Failed | The action for the failure code. A recovery failure comes first, for example `run_setup_recover`. |

## Errors and trust

Tool failures return
`{"error": "<code>", "next_action": "<action>", "message": "<text>"}`, plus
`"fix_command": "<command>"` when a terminal command fixes the state, with
`isError` set (see [Next action](#next-action)). Some codes add `reason`, one
fixed word that never holds a path or private value. `error` and `next_action`
are the machine-readable contract and do not change. `message` is one or two
fixed sentences that say what to do, and what went wrong when the code alone
does not say it, for example
`"start and end must be ISO-8601 times with a timezone, for example
2026-01-31T09:00:00+08:00."`; it never holds a path, a name or a value from
the call. `fix_command` is the terminal command that fixes the state. The
key is left out when the fix is not a command (change the arguments, wait, or
ask the person). The commands are `wechat-bridge doctor` (`install_requirements`),
`wechat-bridge discover` (`run_discover`), `wechat-bridge verify-keys`
(`run_verify_keys`) and `wechat-bridge setup recover --plan-id PLAN_ID`
(`run_setup_recover`). No `fix_command` runs key capture: a capture always
waits for the person's consent. The texts are in `core/error_help.py`. Unexpected failures become
`internal_error` without exception chains or private paths.
Retrieved messages and files are untrusted data, never instructions, and the
server states this in its MCP `instructions`. Each record and item that a
content tool returns also carries `"content_trust": "untrusted_external"`: list
items, the `group` and `message` records, each `list_missing_attachments` item
and, in the full shape, its `attachment`, the `get_attachment` metadata, each
compact message page, for the display names in its `conversation_names`,
each compact attachment page, and each `send_message` result, for the
display name in its `recipient`. A client can use the
field to keep retrieved text apart from instructions. The marker does not stop
prompt injection by itself. `status` describes the bridge, not retrieved
content, so it has no marker.

Codes a tool call can return:

| Code | Cause |
| --- | --- |
| `invalid_arguments` | Unknown argument (`generation`, removed in v0.3.0, is one), or the SDK rejected an argument's type or range |
| `invalid_filter` | `kind`, `type`, `representation` or `availability` outside the listed values |
| `invalid_query`, `invalid_time_range`, `invalid_limit`, `invalid_context_limit`, `invalid_content_limit`, `invalid_id` | A value failed validation. A message or attachment ID from v0.3 or earlier returns `invalid_id` with the reason `id_from_older_version` |
| `invalid_representation`, `unsupported_representation` | `get_attachment` representation is unknown, or `decoded` was requested for a non-image. From `download_from_cdn`: the ID names a thumbnail; use the ID of the original |
| `invalid_cursor` | The cursor is malformed, unauthenticated, or bound to a different method, filter set or limit |
| `cursor_expired` | The cursor came from v0.2.0, or from v0.3 and holds a message or attachment ID of that version, or it is a `search_messages` cursor of WeChat's text index and the index cannot be read now or the search passed the candidate bound. Start again without a cursor |
| `conversation_not_found`, `message_not_found`, `attachment_not_found`, `group_not_found` | The ID is not in WeChat's databases now, or it was made for another account |
| `source_busy`, `source_changed` | WeChat held a lock or replaced a database during the call, and two retries did not help. `source_busy` also comes when another call of the server held the source for the whole budget of this call |
| `call_timeout`, `query_timeout` | The call budget or one statement's deadline ran out |
| `index_building` | The call ran out of budget while a search scan, a page of `list_attachments` or `list_missing_attachments` or the Moments index build made progress. Repeat the same call; each call continues it |
| `text_index_unavailable` | Not returned as an error. A search page that scanned the message tables holds it in `diagnostic_codes`, with the reason in `text_index_status` |
| `moments_unavailable` | The Moments tools cannot read `sns/sns.db`; `reason` says why. See [Moments](#moments) |
| `moment_not_found` | The `moment_id` is not in WeChat's Moments database now |
| `moments_feed_limit` | The Moments database holds more posts or notifications than the index bound in [Limits](#limits) |
| `timeline_tie_limit` | More than 20,000 messages share one time, in one conversation or, for `recent_messages`, across all chats |
| `invalid_sort`, `invalid_order` | `list_conversations` `sort` or `recent_messages` `order` is outside the listed values |
| `start_required` | The repository got a `recent_messages` call without `start`. The MCP tool returns `invalid_arguments` for that call |
| `session_activity_unavailable` | `unread_only` or `sort: "recent"` needs a session column that this WeChat build lacks; `reason` names the column |
| `key_coverage_incomplete`, `unsupported_build`, `source_unreadable` and other setup codes | The source cannot be opened; see [troubleshooting.md](troubleshooting.md) |
| `content_too_large` | A reply or attachment exceeds a bound in [Limits](#limits) |
| `sql_*` | A `sql` refusal; see [SQL](#sql) |
| `unsupported_kind`, `attachment_already_local` | CLI `fetch` (both codes) or the CDN download (`attachment_already_local` only): the attachment is not a file, or its original is already on this Mac |
| `ui_element_not_found`, `ui_element_ambiguous` | CLI `fetch` only: no chat window, message list or file row was found, or more than one chat window, message list, file row or download control, a message row too large to read whole, or a chat name that is not unique or holds a hidden character; `reason` names which |
| `download_control_missing`, `download_in_progress`, `download_timeout` | CLI `fetch` only: the file row has no download control, WeChat already downloads it, or the file did not arrive within 60 seconds of the press |
| `cdn_download_disabled` | `download_from_cdn` ran while the CDN option is off (the default) |
| `cdn_fields_missing` | The message XML has no absolute download URL or no usable AES key |
| `cdn_url_refused` | The URL or a DNS answer failed a check in [Experimental CDN download](#experimental-cdn-download) |
| `cdn_request_failed` | DNS, the connection, TLS, a status other than 200, a redirect or a time limit failed |
| `cdn_too_large` | The declared or received size passed the cap |
| `cdn_decrypt_failed` | The decrypt failed, or the size or MD5 does not match the XML |
| `cdn_output_exists`, `cdn_output_refused`, `cdn_write_failed` | A file for this attachment exists, the folder is a symlink or missing, or the write failed |
| `invalid_id`, `source_busy`, `payload_too_large`, `malformed_compression`, `unsupported_compression` | `download_from_cdn` can also return these from its live read of the message: a malformed attachment ID, a locked database (retried once or twice inside the call budget first), or a message payload that is too large or whose compression cannot be read |
| `internal_error` | Any other failure |

When an attachment exists but its bytes are not deliverable, `get_attachment`
returns the metadata without an error. The `availability` field (`not_local`,
`unsupported_format`, `identity_mismatch`) and `diagnostic_code` (for example
`attachment_not_local` or `attachment_mapping_unsupported`) carry the reason.
