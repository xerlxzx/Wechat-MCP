# Data flow

This page follows one message from WeChat's encrypted database on disk to a
tool response in your assistant. Each step names the owning package, the bound
that limits it, and what it reads or writes. For package rules and dependency
direction, see [architecture.md](architecture.md).

## Overview

```
 WeChat data folder (.db unchanged)             private <state-dir> (owner-only)
 ------------------------------------           -----------------------------------
 db_storage/**/*.db, *.db-wal, *.db-shm         keys.json   identity.json   inventory.json
        |                                              |            |             |
        | 1. discover   (source/discovery)             |            |             |
        |    names + 16-byte salt headers -------------+------------+------> inventory.json
        |                                              |
        | 2. verify keys (source/keys, reader)  <------+  keys.json
        |    one schema read per database              |
        v                                              |
 3. read (source/reader)                               |
    SQLCipher, read-only, query_only, authorizer       |
        |                                              |
        v                                              |
 4. adapt (adapters/)  <------ identity.json: opaque stable IDs
    rows -> Message, Reply, AttachmentRef records
        |
        v
 5. query (search/live)  at call time, inside a 10 s call budget
    in-memory caches only; search through WeChat's message_fts.db
        |
        v
 6. respond (mcp/service, mcp/server)  ---> stdio ---> MCP client
        ^
        | attachment bytes: attachments/ reads media files, no-follow, pinned
        | beneath the account's media roots
 WeChat media files (never written)
```

Every tool call runs steps 5 and 6. Steps 1 to 4 run when the server opens its
adapter, and again whenever the check before a call finds that a database file,
a key, the private state, the build or a schema changed. Bounded caches keep the
key checks cheap. Every MCP tool, `sql` included, reads the
source databases at call time through `search/live.py`, and nothing is copied
into a second store. Up to v0.2.0 an import step filled a private archive;
`archive-remove` deletes what it left.

## Step by step

### 1. Discovery

- **Owner:** `source/discovery.py`, called from `cli.discover`.
- **Does:** walks `<account>/db_storage`, reads the first 16 bytes of each
  `.db` file (the SQLCipher salt), and records a database ID per relative path
  and salt. It decrypts nothing and reads no message.
- **Output:** `<state-dir>/inventory.json` and counts such as `database_count`
  and `replaced_count`.
- **Bounds:** 4096 directory entries (`source_inventory_limit`), no symlinks
  (`source_symlink`), relative paths with no `..`.
- **Required set:** four fixed databases plus every `message/message_<n>.db`
  shard.

### 2. Key verification

- **Owner:** `source/keys.py`, using `source/reader.py`.
- **Does:** matches each saved key in `keys.json` to a database by account,
  path, salt and incarnation, then authenticates one schema read. It does not
  check every page.
- **Output:** a coverage report. Verified keys that the registry accepts merge
  into `keys.json` atomically. A failure never removes an existing key.
- **Bounds:** a missing `keys.json` returns `setup_required`. A core database
  without a verified key, or no readable message shard, returns
  `key_coverage_incomplete`; the MCP tools skip a message shard without a key.
  Neither starts a debugger.
- **Where keys come from:** one-time `setup/` capture, never at query
  time. When a database has no working key, `verify-keys` derives one
  from the master secret in `master_secrets.json`, if setup saved one, and
  keeps it only if it opens the database. `serve` never derives keys.

### 3. Read

- **Owner:** `source/reader.py` and `source/native.py`.
- **Does:** opens one SQLCipher database with read-only flags, runs
  `PRAGMA query_only=ON`, and installs an authorizer that allows only listed
  statements, pragmas and functions. Only one statement runs at a time.
  SQLCipher merges the WAL; the bridge never merges pages itself.
- **Bounds:** 2 s busy timeout, 5 s query deadline, at most 200 rows and 8 MiB
  per query (`result_too_large`).
- **Read-only guarantee:** source files are opened read-only. A read-only
  open can still create or update the `-wal` and `-shm` companion files and the
  read marks in `-shm`; the `.db` files never change. Writable SQLCipher
  engines exist only under `tests/support/`.

### 4. Adapt

- **Owner:** `adapters/` (`wechat_4_1`, `schema`, `messages`, `replies`,
  `identity`, `wire`).
- **Does:** checks the installed build (270102 or 270135 of 4.1.15, or 270348
  of 4.2.0; an unlisted 4.x build only provisionally, when its schema matches
  the recorded one), observes each schema against a whitelist (a new process
  reuses the schema saved in `adapter-schemas.json` while the file, its salt
  and its `PRAGMA schema_version` are unchanged), decodes message
  content (including Zstandard text, XML and protobuf), and derives opaque IDs
  from the secret in `identity.json`: contact and conversation IDs
  (`<kind>_<64 hex>`) with keyed HMAC-SHA256, and self-locating message and
  attachment IDs with AES-SIV over the row they name.
  `attachments/mapping` turns resource and hardlink rows into attachment
  references.
- **Bounds:** 1 MiB per message payload, schema and table whitelists, reads of
  200 rows at a time, strict wire-format limits.
- **Rule:** unmapped or malformed records keep their source identity and are
  reported. The adapter does not drop them.

### 5. Query

- **Owner:** `search/live.py`, with `search/query.py`, `search/tokenize.py`
  and `search/cursor.py`.
- **Does:** keeps one adapter for the process and checks it before each call
  (file names, inodes and salts, keys, private state, build, and the schema
  version of every open connection). A difference, or a database that the open
  found busy or unreadable, opens a fresh adapter, so a
  new shard, a new table or a replaced database is seen before the call reads.
  Caches of message data live in memory only, keyed by database file
  signatures; the saved schemas hold no message data. Search reads
  WeChat's own text index (`message_fts.db`) and confirms each hit on the
  decoded text after NFKC normalization and case folding. Before Python reads
  an index row, SQL keeps only the rows that hold a literal form of one query
  character (the character itself or a code point that normalizes to text
  containing it), read in windows of 2,000 rows. A row longer than 16 KiB
  divided by the number of those forms skips this check, so a long row costs
  no more than reading it. A search with fewer than 20,000 index rows to read
  does not build the table of forms (about 0.15 s and 8 MB, once per process);
  while that table does not exist, it reads without the check. Each search
  keeps its
  place in the index in memory: a later call reads only the rows that WeChat
  added since, also when a filter such as one conversation drops them. If the
  row at that place is gone or holds another message (WeChat deleted its newest
  row, and a new row took the rowid), the search reads the index again. Cursors are authenticated and bound to the method, filters and
  limit; a cursor from v0.2.0 returns `cursor_expired`.
- **Bounds:** query of at most 256 characters, 50 records by default and 200 at
  most, 100 combined context neighbors, a 10 s call budget (`call_timeout`).
  A page that stops near the deadline carries `scan_incomplete`.
- **Writes:** no message data. Private state files change only when the
  source changes (see [architecture.md](architecture.md#runtime-state)).

### 6. MCP response

- **Owner:** `mcp/service.py` (bytes and status, independent of protocol) and
  `mcp/server.py` (typed read-only tools over stdio). `send_message` is also
  listed by default, unless the server runs with `--read-only` or sending was
  off at server start; a send asks nobody.
  The experimental `download_from_cdn` is off by default and listed only when
  turned on at server start.
- **Does:** validates arguments, calls the repository, resolves attachments on
  demand, and encodes one compact JSON reply. Stdout carries protocol only.
- **Attachments:** `attachments/resolver` opens the media file with a
  no-follow descriptor pinned beneath the account's media roots and checks
  size and SHA-256. Supported images are decoded. A thumbnail
  never satisfies an original.
- **Bounds:** attachments of 1 MiB by default and 8 MiB at most, 1 MiB for a
  metadata reply, 12 MiB for a binary reply on the wire.
- **Errors:** `{"error": "<code>", "next_action": "<action>"}`. Unexpected
  failures become `internal_error` with no chain or path.

## Where read-only holds

| Boundary | Guarantee | Enforced by |
| --- | --- | --- |
| WeChat databases | Opened read-only; no write, no DDL, no `ATTACH` | Flags, `query_only`, authorizer in `source/reader.py`; for `sql` also the read-only statement check in `adapters/sql.py` |
| WeChat media | Read through no-follow descriptors; never modified | `attachments/resolver.py` |
| Private state | Owner-only, symlink-rejecting, atomic writes | `core/config.py` |
| Query time | Read-only source reads at call time inside the call budget; no import and no write | `search/live.py`; `sql` runs on the same adapter as the other tools |
| MCP surface | Read-only except `send_message` (on by default; a send asks nobody, and the optional allowlist is the only bound on the recipient; absent with `serve --read-only` or after `disable-send`) and the CDN download; `sql` exists only with `serve --enable-sql`, runs one read-only statement and can read any row; no shell or arbitrary path. The experimental `download_from_cdn` writes a new file and reaches the network only after the person turned it on in a terminal. | `mcp/server.py` tool set, `attachments/cdn.py` |

Setup is the one exception to "never touches WeChat". It launches a signed
copy of the app under LLDB, once. See [setup.md](setup.md).

## Related

- [architecture.md](architecture.md): packages, locks, runtime state.
- [mcp.md](mcp.md): tool arguments, limits, paging, errors.
- [glossary.md](glossary.md): terms used on this page.
- [troubleshooting.md](troubleshooting.md): the error you hit at a given step.
