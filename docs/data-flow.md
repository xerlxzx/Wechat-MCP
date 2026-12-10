# Data flow

This page follows one message from WeChat's encrypted database on disk to a
tool response in your assistant. Each step names the owning package, the bound
that limits it, and what it reads or writes. For package rules and dependency
direction, see [architecture.md](architecture.md).

## Overview

```
 WeChat data folder (never written)             private <state-dir> (owner-only)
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
 5. import (archive/importer)  full reconcile -> new generation N
    search rows written in the same transaction (search/index)
        |  source fingerprint before == after ?
        |    yes: publish N atomically      no: fail N, keep N-1
        v
                                              archive.sqlite3 (generations + FTS index)
                                                       |
 6. query (search/repository)  <-----------------------+  indexed reads only
        |
        v
 7. respond (mcp/service, mcp/server)  ---> stdio ---> MCP client
        ^
        | attachment bytes: attachments/ reads media files, no-follow, pinned
        | beneath the account's media roots
 WeChat media files (never written)
```

Steps 1 to 5 run at import time (`archive-refresh` or `archive-watch`)
and fill the legacy archive, which no tool reads. Every MCP tool, `sql`
included, reads the source databases at call time through `search/live.py`.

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
- **Where keys come from:** one-time `setup/` capture, never at query or
  import time. When a database has no working key, `verify-keys` derives one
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
- **Read-only guarantee:** source files are opened read-only, and SQLite may
  coordinate through the `-shm` file, which is not a write to database
  content. Writable SQLCipher engines exist only under `tests/support/`.

### 4. Adapt

- **Owner:** `adapters/` (`wechat_4_1`, `schema`, `messages`, `replies`,
  `identity`, `wire`).
- **Does:** checks the installed build (270102 or 270135 of 4.1.15, or 270348
  of 4.2.0; an unlisted 4.x build only provisionally, when its schema matches
  the recorded one), observes each schema against a whitelist, decodes message
  content (including Zstandard text, XML and protobuf), and derives opaque IDs
  (`<kind>_<64 hex>`) with keyed HMAC-SHA256 from the secret in `identity.json`.
  `attachments/mapping` turns resource and hardlink rows into attachment
  references.
- **Bounds:** 1 MiB per message payload, schema and table whitelists, batches
  of 200 messages, strict wire-format limits.
- **Rule:** unmapped or malformed records keep their source identity and are
  reported. The adapter does not drop them.

### 5. Import and publish

- **Owner:** `archive/importer.py`, `archive/store.py`, with `search/index.py`.
- **Does:** under `.archive-import.lock`, begins a generation and writes
  contacts, conversations, memberships, messages, replies, attachment refs and
  observations. The search index rows go in the same transaction. A final
  source fingerprint (path, inode, size and timestamp of each `.db` and
  `.db-wal` file) must equal the first one.
- **Publish:** one atomic pointer update makes the generation active. The
  store keeps the current and previous complete generations.
- **Blocks publication:** `source_changed`, `source_shard_missing`,
  `message_table_mapping_incomplete`, `archive_account_mismatch`. A blocked
  refresh records a failed generation with no records and leaves the prior
  generation active.
- **Bounds:** one importer at a time (`archive_refresh_in_progress` for a
  second); an interrupted run restarts the full scan.
- **Driver:** `archive-watch` polls file metadata (1 s debounce) and reconciles
  every 60 s while the source changes, backing off to hourly while it is
  untouched, and rests after each refresh to cap its duty cycle at 20%. `serve`
  runs no watcher, and queries never trigger an import.

### 6. Search and query

- **Owner:** `search/repository.py`, `search/tokenize.py`, `search/cursor.py`.
- **Does:** reads only the archive. Query text is NFKC-normalized and
  casefolded, then matched as a literal substring over Unicode unigrams and
  bigrams. Cursors are authenticated and bound to the method, filters, limit
  and pinned generation.
- **Bounds:** query of at most 256 characters, 50 records by default and 200 at
  most, 100 combined context neighbors, 8 MiB read budget, 2 s deadline
  (`archive_query_failed`).

### 7. MCP response

- **Owner:** `mcp/service.py` (bytes and status, independent of protocol) and
  `mcp/server.py` (typed read-only tools over stdio, plus the experimental
  `download_from_cdn` and, with `serve --enable-send`, `send_message`; both
  are off by default).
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
| MCP surface | Read-only unless sending or the CDN download is on; `sql` runs one read-only statement and can read any row; no shell or arbitrary path. The experimental `download_from_cdn` writes a new file and reaches the network only after the person turned it on in a terminal. `send_message` exists only with `serve --enable-send` | `mcp/server.py` tool set, `attachments/cdn.py` |

Setup is the one exception to "never touches WeChat". It launches a signed
copy of the app under LLDB, once. See [setup.md](setup.md).

## Related

- [architecture.md](architecture.md): packages, locks, runtime state.
- [mcp.md](mcp.md): tool arguments, limits, paging, errors.
- [glossary.md](glossary.md): terms used on this page.
- [troubleshooting.md](troubleshooting.md): the error you hit at a given step.
