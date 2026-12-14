# Compatibility and observed coverage

The adapter supports one tested environment and an explicit list of builds.
An installed build that is not on the list is accepted provisionally only when
its schema matches the schema recorded by the last successful open (see
[Provisional builds](#provisional-builds)); otherwise it is refused with
`unsupported_build`. A build whose schema differs needs new evidence, fixtures
and an adapter change.

## Version rules

- Setup (key capture) runs only on WeChat 4.1.15 builds 270102 and 270135
  (`SETUP_VALIDATED_BUILDS` in `src/wechat_bridge/setup/prepare.py`). Setup
  refuses every other build with `setup_build_unvalidated`. The maintainer's
  override that tests setup on a new 4.x build does not change this list (see
  [setup.md](setup.md#testing-setup-on-an-unvalidated-build)).
- WeChat 4.2.0 build 270348 is on the supported list, but setup is not
  validated on it. It works only with keys saved under 4.1.15 before the
  update.
- Any other 4.x build runs provisionally while its schema matches the
  recorded schema (see [Provisional builds](#provisional-builds)). Otherwise
  it is refused with `unsupported_build`.
- A new install on any build other than 270102 or 270135 must stop. It has no
  saved keys and no recorded schema, and setup refuses the build. Wait for a
  project update.

## Test status

This table separates what has run against a real WeChat account from what has
run only on synthetic data. A real-account run is a dated observation on one
maintainer machine and one account, not a guarantee for other accounts.

| Version | Real account | Synthetic test suite |
| --- | --- | --- |
| v0.2.0 (archive) | Dated runs in October 2026; see [Observations from live runs](#observations-from-live-runs) | Passed |
| v0.3.2, and a v0.4.0 release candidate (live reading) | One short read-only run of the main read tools on 12 December 2026, done to compare speed. No setup, send, CDN download or WeChat-opening helper ran | Passed |
| v0.4.0 as released | The read tools did not run again after the candidate above; the fixes made after it are verified on synthetic data only. Sending ran once on a real account: see the next row | Passed |
| v0.4.0 sending: on by default, nobody asked before a send | One message sent on a real account: on 14 December 2026 the release candidate sent one text to the account's own File Transfer chat (WeChat 4.2.1, English interface); every step ran, the result was `sent`, and the database held one copy. On 13 December 2026 a test build of the send helper, limited to the steps that read the window, open a chat and scroll it to its end, ran against WeChat 4.2.1 with an English interface on chats without unread messages: it opened direct chats and groups, brought a chat that was scrolled up back to its end, found each chat's proof texts in the window and refused proof texts of other conversations. No group and no other chat was sent to | Passed, with synthetic databases and a stand-in for WeChat and the helper |

The CDN download, the offspace fetch and the WeChat-opening helper have not
run on a real account in any version. The account check and the steps that
write the text and press Send ran on a real account once, in the send of
14 December 2026 above, to a direct system chat. They have not run in a group.

## Build evidence

| WeChat | Build | Status | Evidence |
| --- | --- | --- | --- |
| 4.1.15 | 270102 | Supported | Tested on the project's test machine |
| 4.1.15 | 270135 | Supported | Tested on the project's test machine |
| 4.2.0 | 270348 | Listed, provisional | Tested on the project's test machine. Original images, files and setup not checked |
| 4.2.0 | 270390 | Not listed, not tested here | Reported working by [@ethanyzhang](https://github.com/ethanyzhang) in [their fork](https://github.com/ethanyzhang/Wechat-MCP): live reads of all tools |
| 4.2.1 | 270601 | Not listed, not tested here | Reported by @ethanyzhang: saved keys verified, schema checks pass, conversation, recent-message and search reads work. Setup not run |
| 4.2.1 | 270604 | Not listed | Reported by @ethanyzhang: LLDB setup completed with an entitlement-preserving re-sign (fork commit 39f23c9), keys verified, schema checks pass, search works. Media not checked. On the project's test machine only the send helper's steps that read the window and open a chat ran on this build (see [Test status](#test-status)); setup and the read tools were not tested here |

Build 270348 is on the list, so it does not use the provisional rule. Its
status says that original images, files and setup are not checked on it. A
build that is not on the list runs only through the rule in
[Provisional builds](#provisional-builds): the schemas recorded by the last
successful open must exist and match, so a fresh install on an unlisted build
is refused. Setup is blocked on every build except 4.1.15 builds 270102 and
270135 (`SETUP_VALIDATED_BUILDS`), so the fork's setup result on 270604 does
not enable setup here. The fork reports do not make a build supported. They
are evidence for future tests on this project's test machine.

## Tested environment

| Component | Version |
| --- | --- |
| macOS | 27.0, arm64 |
| WeChat | 4.1.15 builds 270102 and 270135; 4.2.0 build 270348 |
| Python | 3.14.6 |
| Native SQLCipher / SQLite | 4.19.0 community / 3.53.4 (checksum-verified source build) |
| MCP SDK | `mcp==2.3.0` (pinned) |
| Image runtime | Pillow 13.0.0, cryptography 50.0.2 (locked) |

`select_adapter` (`src/wechat_bridge/adapters/wechat_4_1.py`) gates support in
three steps:

1. If the installed app's `CFBundleVersion` is in `SUPPORTED_RELEASES`, its
   `CFBundleShortVersionString` must equal the version bound to that build:
   `270102` and `270135` with `4.1.15`, `270348` with `4.2.0`. A mixed pair
   (for example `4.2.0` with `270135`) is refused with `unsupported_build`. A
   build that is not on the list follows the provisional rule below.
2. The required tables and columns must match the explicit mappings, and the
   rowid and primary-key identity constraints must hold. Otherwise the adapter
   raises `unsupported_schema`.
3. Columns the adapter does not interpret report `partial` instead of
   rejecting.

The gate does not use a literal account-wide schema fingerprint, because
dynamic conversation tables make one non-portable.

### Provisional builds

When WeChat updates itself to a build that is not in `SUPPORTED_RELEASES`,
`open_adapter` tries it provisionally instead of stopping. It accepts the build
only if all of these hold, and it checks them again on every open; nothing
records a build as accepted:

- The version is `4.x.y` and the build number is digits only.
- `adapter-schemas.json` in the private state folder holds the schemas from
  the last successful open. A fresh install on an unlisted build has none and
  is refused.
- The saved keys verify, and the required-mapping and rowid checks in
  `select_adapter` pass with `parse_status` `ok`. Any column the adapter does
  not know refuses the build.
- Every table name in the required databases already appears in the recorded
  schemas, so a build that adds a table (for example, to move messages) is
  refused and never reported as `ok`. Message tables match
  by pattern, so a new chat adds nothing. One exception: a new table in
  `session/session.db` that the bridge never reads is ignored, unless its
  name contains `msg` or `message` (any case) or starts with `SessionTable`.
  WeChat 4.2.1 (build 270604) added such a table. The ignored table stays out of `adapter-schemas.json`,
  so later opens on an unlisted build find it again and report it as
  `ignored_new_tables` in the `status` tool (a count for each database, no
  names), until a listed build records it. A new table in any other required
  database is still refused.
- Every interpreted table (contacts, chat rooms and members, sessions, message
  resources, hard links, and each shard's `Name2Id` and message tables) has a
  shape (columns, declared types, primary key, rowid alias) that already
  appears in the recorded schemas.

A new message shard has no saved key, because keys bind to the account, the
path and the database salt. On an unlisted build the tools skip that shard and
read the others. Each result then carries `key_coverage_incomplete: true`, and
a lookup that misses returns `key_coverage_incomplete`, not a definite
`*_not_found`. The messages in the skipped shard stay unseen until a project
update lists the build. Setup is the only way to add the key, but it is not
validated on an unlisted build, so do not run it there. When a core
database or every message shard has no key, the tools return
`unsupported_build` with the reason `key_coverage_incomplete`.

The gate does not see a new database outside the required set (the four fixed
databases and the message shards). If a build moved messages into such a
database, the tools would not see those messages, and no error would say so.

On this path, missing keys, incomplete key coverage and any schema mismatch
are reported as `unsupported_build`, so an unlisted build never leads to setup.
Transient failures such as `source_changed` keep their own code and retry as
usual. An accepted build reports its real version and build, and its adapter
version ends with `+provisional`, for example in `inspect-schema` output and
proof reports.

Every result of a tool call that read through an unlisted build carries
`provisional: true`. The field is absent on a listed build. It tells a client
that the output may depend on meanings that no test has checked. Error
replies do not carry it.

A provisional refusal keeps the code `unsupported_build` and adds a redacted
`reason`. The reason appears in the error output of every MCP tool and of the
`search` and `inspect-schema` commands, and as `source_error_reason` in the
`status` tool. It is one
fixed word and never holds a path, name or count:

| `reason` | What it means | What to do |
| --- | --- | --- |
| `invalid_version` | The version is not `4.x.y`, or the build number is not plain digits. | Wait for a project update. A new major version needs a new adapter. |
| `no_baseline` | No schema was recorded by an earlier successful open, for example on a fresh install. | Wait for a project update that lists the build. |
| `invalid_baseline` | `adapter-schemas.json` is unreadable, malformed or too large. | Stop and report. Do not edit the file. |
| `state_permissions` | `adapter-schemas.json` is a link, or other users can read it. | Restore owner-only access (`chmod 600`), then call the tool again. |
| `missing_key` | `keys.json` does not exist. | Do not run setup on an unlisted build. Wait for a project update. |
| `key_coverage_incomplete` | A core database, or every message shard, has no saved key. When only some message shards lack a key, the tools read the others and mark each result with `key_coverage_incomplete`. | Do not run setup on an unlisted build. Wait for a project update. |
| `schema_changed` | A column, type, primary key or rowid alias differs from the recorded schema, or the adapter does not know a column. | Wait for a project update. |
| `new_table` | A required database has a table that the recorded schema does not have (other than an ignored table in `session/session.db`). | Wait for a project update. |

The `status` tool shows the `adapter_version` of the adapter that reads the
source, so a provisional build shows `+provisional`. It also shows
`ignored_new_tables`: for each database, the number of new tables the
provisional check ignored. It is empty on a listed build and when the source
is refused.

Residual risk of the ignored tables: if a build moved sessions to a new table
in `session/session.db` with a name the rule does not catch, the message tables
of new one-to-one chats would map to no conversation (group chats also map
through `chat_room` in `contact/contact.db`). The tools would not refuse the
build. The `status` tool would count these tables in
`coverage.unmapped_message_tables`.

Residual risk: an identical schema does not prove identical content. A build
can change text encoding, `packed_info`, message types or media formats without
a schema change. Records the adapter cannot parse stay explicit unsupported
records, but a silent change in meaning is possible. To move a provisional
build onto the list, gather the evidence described in
[CONTRIBUTING.md](../.github/CONTRIBUTING.md#adding-support-for-a-new-wechat-build).

### Build 270135 (14 October 2026)

WeChat auto-updated from 270102 to 270135 (still 4.1.15), and refresh failed
closed with `unsupported_build`, leaving the last generation active. The
adapter now accepts the build on this evidence, gathered with ordinary reads:

- All required databases: every table, column, declared type and primary key
  matched the schemas recorded under 270102 (only the observation time
  differed). The comparison ran the package's own `inspect_schema`.
- `select_adapter`'s required-mapping and rowid checks pass on the live schemas.
- Saved keys still verify for every required database, with no setup rerun.

Not re-checked for 270135: media formats, message-type coverage and the LLDB
setup capture. A future setup on this build needs its own revalidation.

### Version 4.2.0, build 270348 (observed 10 December 2026, provisional)

WeChat auto-updated from 4.1.15 to 4.2.0 build 270348 (update date unknown),
and refresh failed closed with `unsupported_build`, leaving the last
generation active. The adapter now accepts this exact version and build pair
provisionally, on this evidence, gathered with ordinary reads:

- All required databases: every table, column, declared type, primary key and
  rowid alias matched the schemas recorded under 4.1.15. The comparison ran
  the package's own `inspect_schema`.
- `select_adapter`'s required-mapping and rowid checks pass, with
  `parse_status` `ok`.
- Saved keys still verify for every required database, with no setup rerun.
- A full `archive-refresh` completes with adapter status `ok`.

At first no database write by 4.2.0 had happened, so the comparison showed
only that the files 4.1.15 left behind still pass. After 4.2.0 was opened and
synced on the same account, the checks were repeated:

- 4.2.0 wrote the contact, session, message-shard and message-resource
  databases, and no new account folder or data store appeared.
- Saved keys still verify, and every required table, column, declared type,
  primary key and rowid alias still matches 4.1.15.
- `archive-refresh` imported the new messages with adapter status `ok`. One
  attempt during the sync stopped with `source_changed` and kept the previous
  generation, as designed; the next attempt completed.
- New text messages parse as text. The new unsupported records are system and
  app message types that were already unsupported under 4.1.15.
- A new image thumbnail decodes as JPEG with `direct_mapping_and_size`
  verification. Its original was not local (`attachment_not_local`).

Not checked for 270348: retrieval of an original image or an ordinary file
written by 4.2.0 (none was local), and the LLDB setup capture. Use 4.2.0 only
with keys saved before the update. Setup refuses 4.2.0 with
`setup_build_unvalidated`.

## Current capabilities

What works today:

- Search messages by word or phrase, Chinese included.
- Read conversations, contacts, groups and replies.
- See unread counts, list chats with the newest activity first, and read the
  newest messages of all chats at once.
- Retrieve files that exist on your Mac, with checks that the bytes match.
  Files up to 200 MiB are read in parts.
- Retrieve static images (JPEG, PNG, WebP) and thumbnails, each labeled as an
  original or a thumbnail.
- Decode WeChat's WXGF images to JPEG when a WXGF decoder is installed (see
  [mcp.md](mcp.md#attachment-delivery)).
- List the files and images that never reached this Mac, with the chat, sender
  and time, so you can open each one in WeChat to download it. An optional
  helper, off by default, can open the chat for you.

Limits to expect:

- Without a WXGF decoder, WXGF originals come back as raw files with a label.
  WXGF images with transparency or animation stay raw either way.
- A file or image that never downloaded to this Mac is not available until you
  open it in WeChat.
- Messages that exist only on your phone are not available.
- Each attachment reply holds at most 8 MiB. A larger file is read in parts.
- The bridge has not passed its source acceptance check (see
  [Known gaps](#known-gaps)). Treat results as best effort, and check anything
  important in WeChat itself.

## Format support

| Area | Supported | Unsupported or explicit |
| --- | --- | --- |
| Messages | Text, Zstandard text, image, file, reply, pat, system notices (plain, recall and group templates) | Other system notice kinds and unknown types stay as unsupported records |
| Replies | Local originals resolve, including across shards | Unresolved references stay explicit; quoted names are content, not identity |
| Groups | Recorded membership and group nicknames | Groups without recorded membership report it as unsupported |
| Images | Static JPEG/PNG/WebP, legacy XOR, verified V1/V2 DAT; single-picture WXGF (to JPEG) when the `heif` extra or `ffmpeg` is installed | Animated, alpha WXGF, other HEVC; never replaced by a first frame |
| Files | Any type, retrieved with size/MD5/SHA-256 and mutation checks | No document text extraction |
| Sources | `contact/contact.db`, `session/session.db`, `message/message_resource.db`, `hardlink/hardlink.db` and every `message/message_<n>.db` shard, each with its own key | Auxiliary KVDB unhandled; no atomic account-wide snapshot |

## Observations from live runs

These are dated observations from one maintainer machine and one account. They
are not independent ground truth, and counts differ from account to account.

### 8 October 2026 (build 270102)

| Check | Result |
| --- | --- |
| Keys | Every discovered database verified at schema-read scope, including all required ones (the four fixed databases and the message shards) |
| Archive | Messages, contacts, conversations, memberships, replies and attachment references imported in one complete generation |
| Local coverage | Only conversations with a local message table had messages. Others had none locally |
| Ordinary files | All retrieved with verification |
| Images | Thumbnails decoded. Some originals were not local, and the local originals were unsupported WXGF |
| MCP client | The SDK stdio client exercised all nine tools, binary and resource delivery, bounds and reconnect |
| Query latency | Warm p95 about 3 ms on the live archive and about 32 ms on 10,000 synthetic records |

A later refresh observed `source_changed` during the scan. The bridge kept the
previous generation and marked it stale, as designed.

The database count rose afterwards because WeChat added message shards. The
required count equals four plus the number of message shards, so it grows as
WeChat adds shards.

### 13 October 2026

Measured against a live archive of roughly ten thousand messages:

- A full refresh took about 30 s and was CPU-bound in per-message attachment
  mapping.
- Warm query p95 stayed under 100 ms.
- Larger archives and sustained synchronization lag are unmeasured.

These numbers describe the v0.2.0 archive. v0.3.0 removed the archive and its
benchmark; the tools now read WeChat's databases at each call.

## Known gaps

- **Live acceptance has not passed.** `wechat-bridge prove` needs a supported
  full original image to pass its gate, and the prepared sample expectations
  await independent confirmation. A thumbnail cannot satisfy the original-image
  check, and source self-consistency is not ground truth.
- Some iPhone history is missing from Mac WeChat. The bridge mirrors the local
  Mac history and has no iPhone backup importer.
- Key verification covers a schema read, not a full-page integrity scan.
- Call latency of the live reads on a large account is unmeasured.
