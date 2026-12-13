# Architecture

`wechat-bridge` is a local pipeline from WeChat's encrypted local databases to
a stdio MCP server. Each tool call reads the databases at that time. v0.3.0
removed the private archive that v0.2.0 kept; `archive-remove`
(`legacy_archive.py`) deletes its old files on request.

The bridge only reads, except for sending and the experimental CDN download.
Sending is on by default: `serve` registers `send_message` unless it runs
with `--read-only` or `disable-send` turned sending off. A send asks nobody,
so a call that passes the recipient checks sends. The CDN download
(`enable-cdn-download`) is off by default. The send path in `send/` drives the
WeChat app through Accessibility. The CDN download in `attachments/cdn.py`
reaches Tencent's CDN
and writes a new file. The `sql` tool is off by default (`serve --enable-sql`
turns it on). It can read any row of the source databases, with raw WeChat
IDs, paths and media fields, and runs its statement in a child process that
the server stops at the 5 second limit.

This page describes the code as implemented. Update it in the same change as
any structural code change.

```mermaid
flowchart LR
    S[setup/<br/>one-time key capture] -.keys.json.-> K
    D[(WeChat SQLCipher DBs + WAL)] --> K[source/<br/>discovery · keys · reader]
    K --> A[adapters/<br/>builds 270102 · 270135 · 270348 mappings]
    A --> L[search/<br/>live · query · cursor]
    F[(WeChat media files)] --> T[attachments/<br/>mapping · resolver · images]
    A --> T
    L --> M[mcp/<br/>service · server]
    T --> M
    M --> C[MCP client over stdio]
    A --> P[proof.py<br/>acceptance gate]
    T --> P
```

## Packages

All under `src/wechat_bridge/`. Each module's one-line docstring states its
invariant; read it before editing the module.

| Package | Responsibility | Key modules |
| --- | --- | --- |
| `source/` | Lowest layer above `core/`. Inventory DB identities without decrypting; hold exact per-database keys; run read-only, query-only, authorizer-restricted, deadline-bounded SQLCipher transactions. Never merges WAL pages manually. Read the installed build and version from `Info.plist` and hold the supported build table. | `discovery`, `keys`, `native` (ctypes bindings), `reader`, `release` |
| `adapters/` | Interpret source rows for the listed builds (`SUPPORTED_RELEASES` in `source/release.py`: 270102 and 270135 of WeChat 4.1.15, 270348 of WeChat 4.2.0), and provisionally for an unlisted 4.x build whose interpreted schema matches the recorded one (see [compatibility.md](compatibility.md#provisional-builds)). Bounded schema observation and identifier whitelisting; decode messages, replies, protobuf wire data; derive stable opaque IDs from a private persisted identity secret. Unmapped/malformed records keep their source identity and are reported, never dropped. Run one caller-written read-only statement for the `sql` tool. Bind the optional Moments database (`sns/sns.db`) and parse posts and notifications into a field whitelist. | `wechat_4_1`, `schema`, `messages`, `replies`, `identity`, `wire`, `models`, `sql`, `moments` |
| `search/` | `live` answers every tool from the source at call time, through one adapter that stays open for the process and is checked before each call. It keeps a bounded in-memory record of verified keys per database file (salt, inode, size and mtime), checked again when one of these changes or after a key error. Its other caches are in memory too, keyed by database stat signatures; the conversation list keys on the session table rows that name the chats instead of the session database's stat, so a new message does not rebuild it. Message and attachment IDs are self-locating (`adapters/identity.py` `SelfIds`), so a lookup by ID reads one row and no ID index exists. Attachment lists, newest first, keep the next attachment key of each table between pages, so a deep page reads only the tables near its place. When a shard's stat signature changes, each table keeps its key while its newest row is unchanged or only new rows without attachments follow it; a replaced file drops them all. Search goes through WeChat's own text index, lets SQL drop index rows that cannot hold the query (`tokenize.filter_terms`), and confirms each hit on the decoded text; when the index cannot be read, it scans the message tables newest first. A page stops near the call deadline with `scan_incomplete`. `query` holds the shared validation. Authenticated opaque cursors hold a sort value and an opaque ID, bound to method, filters and limit; a v0.2.0 cursor is recognized and refused with `cursor_expired`. `moments` keeps a compact in-memory index of the Moments database and parses each page again from its rows. | `live`, `query`, `cursor`, `tokenize`, `moments` |
| `attachments/` | Exact resource/hardlink joins on tested layouts; no-follow descriptor reads pinned beneath the account's media roots with size/digest/streaming SHA-256 checks; static image decoding; media key material is separate from database keys. `cdn` is the experimental, untested CDN download (off by default; see [mcp.md](mcp.md#experimental-cdn-download)). | `mapping`, `resolver`, `images`, `models`, `cdn` |
| `mcp/` | `service` produces verified bounded bytes and safe status independently of protocol; `server` exposes typed read-only tools over stdio, plus the experimental `download_from_cdn` when the CDN download was on at server start and `send_message` unless the server runs with `--read-only` or sending was off at server start (stdout is protocol only). See [mcp.md](mcp.md). | `service`, `server` |
| `send/` | Text send path, loaded by `serve` unless it is read-only, and by `send-message` and `send-unblock`; `reveal` and `fetch` load only its name checks (`names`, `recipient`). Checks the allowlist, the live recipient, the optional context message and the account; `send-message` also asks the person at the terminal. Checks the call, the switch, the allowlist and the recipient again after the lock wait, before the text is written and before Send is pressed. `recipient.py` is the one place that reads contacts for a send; it reads through `search/live.py`, outside the call budget and retries. Keeps the log, lock and block list in `send/`; builds the Swift helper in `send-helper/` at the first send and checks it before each run; the helper works the WeChat window. See [mcp.md](mcp.md#sending-messages). | `sender`, `log`, `allowlist`, `recipient`, `account`, `macos`, `wechat_ui.swift`, `tool`, `terminal` |
| `setup/` | One-time key capture, never called by retrieval. Expiring plan → ad-hoc-signed *copy* of WeChat (original entitlements kept) under Apple LLDB → page-authenticated, natively verified keys → idempotent recovery that deletes the copy. See [setup.md](setup.md). | `prepare`, `capture`, `lldb_capture`, `recovery`, `lock`, `system` |
| `proof.py` | Source-acceptance gate: private selection of samples with explicit expected values; redacted public report. | none |
| `cli.py` | `wechat-bridge` entry point; lazy-imports each subsystem per command. | none |
| `legacy_archive.py` | `archive-remove`: deletes the v0.2.0 archive files after a typed `delete` on a terminal, never while a v0.2.0 archive lock is held, and no other state file. | none |
| `ui_automation.py` | Optional macOS Accessibility helper behind `reveal`; off by default, state in `ui-automation.json`. | none |
| `offspace.py` | The `offspace` path of the helper: find WeChat's windows on any Space, press the one recent-chat row with the name, confirm the chat window. See [mcp.md](mcp.md#the-offspace-path). | none |
| `macos_ax.py` | ctypes binding to the macOS Accessibility API for `offspace.py`: reads and `AXPress` only, through the private `_AXUIElementCreateWithRemoteToken`. | none |
| `ax_fetch.py` | CLI `fetch`: open the chat through `offspace.py`, press the one checked download control of a missing file, confirm the file through a live read. See [mcp.md](mcp.md#getting-a-missing-original-cdn-option-or-fetch). | none |

Shared foundation modules live in the `core/` package and import nothing above
it. The top-level modules `cli.py` and `proof.py` sit above the layers they
orchestrate:

| Module | Purpose |
| --- | --- |
| `core/config.py` | Frozen `Config`; owner-only, symlink-rejecting, `O_NOFOLLOW`, size-bounded, atomic (temp + rename + fsync under `flock`) private-state I/O. Rejects state inside the repository (`state_inside_repository`); the guard runs in `create_config` and only means something for a source checkout. |
| `core/errors.py` | `BridgeError(code)`. Public output is a code, never source material. |
| `core/next_action.py` | The fixed `next_action` vocabulary and the table that maps each error code to one action (see [mcp.md](mcp.md#next-action)). |
| `core/budget.py` | The per-call deadline (10 s). Source reads stop at the call deadline with `call_timeout`; long scans check `soft_expired()` to return a partial page in time. |
| `core/limits.py` | Public query-contract limits (values in [mcp.md](mcp.md#limits)). Other bounds live next to the code that uses them. |
| `core/validate.py` | Shared strict input validators raising a caller-chosen `BridgeError` code. |
| `core/serialize.py` | The single compact JSON encoding for MCP text. |
| `core/clock.py` | UTC ISO-8601 timestamps. |
| `core/switches.py` | The typed terminal confirmation for `enable-send` and `ui-automation on`, and the send switch that `serve`, each send and `status` read (no file: on; `disable-send`: off; an unreadable file: off). Imports nothing from `send/`. |
| `core/ui_switch.py` | The saved state of the UI automation helper (on or off, and the mode). Read by the status tool and `ax_fetch.py`; `ui_automation.py` writes it. |

## Dependency direction

The intended layering (module-level imports follow it):

```
foundation = core/ (config, errors, next_action, clock, validate, serialize, limits)
  ← source ← adapters ← search ← mcp
                      ← attachments (also imported by search, mcp, proof)
  source ← setup ← environment (doctor and next-action helpers; imported by mcp and cli)
  source, adapters ← send
```

Known exceptions, all function-local imports:

| Import | Reason |
| --- | --- |
| `adapters/wechat_4_1.py` → `attachments.mapping` | Attachment references are derived while adapting messages; `attachments.mapping` itself imports `adapters.identity` and `adapters.wire`. |
| `send/recipient.py` → `search.live` | The recipient check reads contacts and conversations through the live layer and its caches. |
| `mcp/server.py` → `send.tool` | Unless `serve --read-only` or the send switch is off at server start, so a read-only server never imports the send package. |

The top-level modules (`cli`, `environment`, `ui_automation`, `ax_fetch`, `offspace`, `macos_ax`, `proof`, `legacy_archive`) have their own import rules in `tests/unit/test_layering.py`. No package imports `cli`, `ui_automation` or `ax_fetch`, and the top-level modules have no import cycle.

Add no new upward imports. Move shared code down a layer.

`setup/lldb_capture.py` is a special case: it runs under Apple's system
`/usr/bin/python3` inside LLDB, not the project interpreter. It must stay
standard-library only, import nothing from the package, and remain compatible
with that older Python.

## Runtime state

Private state lives outside the repository, by default in
`~/Library/Application Support/WechatBridge` (override with `--state-dir` or
`WECHAT_BRIDGE_STATE_DIR`). Directories are 0700, files 0600.

| Path | Contents |
| --- | --- |
| `config.json`, `inventory.json` | The account root and native library path. The account root is the one WeChat account folder that `discover` found; it refuses a Mac user with more than one. Also the discovered DB identities, written only when they change |
| `keys.json` | Verified per-database keys. Never print, copy or commit. |
| `master_secrets.json` | `{"version": 1, "secrets": {<account_id>: <hex>}}`, the passphrase that derives each database key. Only the CLI (`verify-keys`, `setup run`) reads it, never `serve`. Delete it to stop key derivation; `keys.json` stays valid. Never print, copy or commit. |
| `identity.json` | Identity secret. Deleting it changes every stable ID. |
| `image-material.json` | Optional explicit image-key candidates; when absent, material is derived from known app-data locations |
| `ui-automation.json` | Optional `{"version": 1, "enabled": true\|false, "mode": "background"\|"focus"\|"offspace"}` switch for the `reveal` helper; only `ui-automation on` in a terminal, after the typed phrase, writes `true`; absent or unreadable means off, and a missing mode means `background` |
| `send-enabled.json` | Optional `{"version": 1, "enabled": true\|false}` switch for sending; `disable-send` writes `false`, and only `enable-send` in a terminal writes `true`; absent means on (the default); unreadable, malformed, a symlink or wrong permissions means off |
| `cdn-download.json` | Optional `{"version": 1, "enabled": true\|false}` switch for the experimental CDN download; only `enable-cdn-download` in a terminal writes `true`; absent or unreadable means off |
| `cdn-downloads/` | Files that the CDN download wrote, each a new 0600 file named `<attachment_id>.<extension>` with the `com.apple.quarantine` mark; a `.cdn-partial-*.part` file is a temporary file of a download in progress or of a crashed one |
| `adapter-schemas.json` | Schema observation, written only when the observed shapes change. Each entry also holds the database's salt, device and inode, `PRAGMA schema_version`, a SHA-256 of its table names and definitions and the inspection form, so a new process reuses it instead of inspecting that database again while all of them are unchanged; a missing, damaged or older entry is inspected again |
| `send/send-log.jsonl`, `send/blocked.json`, `send/send.lock` | Send attempts and results (keyed text digests, never text), chats blocked after an unconfirmed send, and the send lock; only when sending is used |
| `send-helper/` | The compiled send helper, a copy of its Swift source and a record of the binary's SHA-256 |
| `archive.sqlite3` (+ WAL/SHM) | Only on an account that ran v0.2.0 or earlier: its archive and search index. No code reads it; `status` reports `legacy_archive_present`, and only `archive-remove` deletes it |
| `setup/<plan-id>/`, `setup/active.json` | Setup plans, journals, capture diagnostics; the plan that owns setup now |
| `proofs/<uuid>.json` | Private proof evidence |
| `.lock`, `.setup.lock` | `flock` files, described under [Locks](#locks) |
| `.archive-import.lock`, `.archive-watcher.lock` | Only from v0.2.0 or earlier; `archive-remove` deletes them |

The native SQLCipher library resolves to Homebrew's
`/opt/homebrew/opt/sqlcipher/lib/libsqlcipher.dylib` if present, otherwise
`~/.local/share/wechat-bridge/sqlcipher-4.19.0/lib/libsqlcipher.dylib` (built by
`scripts/build_sqlcipher.py`, which checks the source archive's SHA-256). A saved
`config.json` keeps its explicit path while that file exists; when it does not,
the bridge uses the default above.

### Locks

Both are advisory `flock` files in the state directory (mode 0600,
`O_NOFOLLOW`). The kernel releases a lock when its process exits, so a crashed
holder leaves no stale lock.

| File | Taken by | Behaviour on contention |
| --- | --- | --- |
| `.lock` | `core.config.state_lock`: registry, key-manifest and identity-secret read-modify-write (`discover`, `publish_verified_manifest`, identity creation) | Blocks until free |
| `.setup.lock` | `setup.lock.setup_lock`: `setup run` and `setup recover` | Fails at once with `setup_busy`. A separate `setup/active.json` check returns `setup_recovery_required` while an earlier plan is unrecovered |

## Key contracts

- **Source reads:** read-only flags, `query_only`, restrictive authorizer, 2 s
  busy timeout, 5 s query deadline, 8 MiB result cap (`result_too_large`). A
  statement also stops at the call deadline (`call_timeout`); transaction
  control statements are exempt so a rollback always runs. A locked database
  is `source_busy`, and so is a call that waits for another call of the server
  until its own budget ends.
  A read-only open can create or update the `-wal` and `-shm` companion files
  and the read marks in `-shm`; the `.db` files never change. Between calls the
  kept connections are outside any read transaction, so they do not block
  WeChat's checkpoints. Because they stay open, WeChat is not the last
  connection when it quits: SQLite then keeps the `-wal` file instead of
  deleting it, and the next connection that opens the database reads it
  (standard SQLite behaviour; not yet tested with a real WeChat quit and
  restart). An open connection also keeps the disk space of a database file
  that WeChat deleted or replaced, until the next call opens a fresh source.
  Per-database observation times; no atomic account-wide snapshot is claimed.
- **Key verification** (`verify-keys`) authenticates a schema read per database
  using an exact account/path/salt/incarnation match. It does not prove
  full-page integrity. Only verified candidates whose ID the registry accepts
  are merged atomically into the manifest; failures preserve existing keys.
  A missing `keys.json` returns `setup_required`. A core database without a
  verified key, or no readable message shard, returns
  `key_coverage_incomplete`. The MCP tools skip a message shard without a key
  and mark each result with `key_coverage_incomplete`. Neither starts a
  debugger.
- **Required databases:** `contact/contact.db`, `session/session.db`,
  `message/message_resource.db`, `hardlink/hardlink.db`, plus every
  `message/message_<n>.db` shard (`REQUIRED` and `MESSAGE_SHARD` in
  `source/discovery.py`). The required count therefore grows with the number of
  message shards. Other databases are discovered and keyed but not required.
  Discovery flags any `.kvdb` path as `auxiliary_storage_unhandled`.
- **Database incarnations:** a database ID belongs to a relative path + salt.
  A new salt is a new incarnation with a new ID (and new message IDs). A
  same-salt rewrite (new inode) keeps its ID and is flagged for reverification;
  the saved key must still open it; the flag (`replaced_count`) clears at the
  next `verify-keys`. If the registry holds a different ID for the same path +
  salt on a row flagged replaced, `verify-keys` restores the verified key's ID
  once that key opens the file, unless another row owns that ID. That run still
  reports `replaced` (exit 2); the next run reports `verified`.
- **Live reads:** every tool call runs in a 10 s budget (`core/budget.py`).
  `mcp/service.py` retries `source_busy` and `source_changed` at most twice,
  after 150 ms and 600 ms (each with jitter), and only while 1.5 s of the
  budget remain. One adapter, with its read-only connections, stays open for
  the process. Before each call a check compares the database files (names,
  inodes and salts), the saved keys and other private state, the installed
  build and `PRAGMA schema_version` of every open connection with their values
  at open. A difference or an error in the check makes the call open a fresh
  adapter, which takes over the idle connections of files that did not change
  (same path, salt, inode and key) and reads their schemas again. A failure that
  points at the source closes the adapter and all its connections, so a retry
  opens every file again. So a new shard, a new table or a replaced database is
  seen before the call reads. Message data needs no check: each read
  transaction sees the latest commit. Caches of message data live in memory
  only; the schema of each database (table names and definitions, no message
  data) is saved in `adapter-schemas.json`. While the
  server runs, the kept adapter holds the verified keys, and SQLCipher holds key
  material in its open connections.
  A cache hit is a candidate: the row is decoded and its ID computed again
  before it is returned. Opaque IDs are byte-identical to v0.2.0; a frozen
  synthetic account in `tests/support/golden_ids.json` pins them.
- **The v0.2.0 archive:** `archive-remove` deletes `archive.sqlite3`, its
  `-wal`, `-shm` and `-journal` files and the two archive lock files, and
  nothing else. It needs a terminal and the typed word `delete`
  (`confirmation_required` otherwise). It first takes both v0.2.0 archive
  locks without blocking and never creates them; a held lock means a v0.2.0
  server still runs and gives `archive_in_use`. It prints file names only.
- **Session activity:** unread counts and last-activity times come from
  `SessionTable` in `session/session.db`, in a cache of their own keyed on that
  file. A new message re-reads only this small table; the contact list stays
  cached on `contact.db`. Contact reads select only the username, nickname and
  remark columns and cut names to 256 characters in SQL.
- **Attachments:** files ≤ 200 MiB; images ≤ 50 MiB encoded/decoded and ≤ 40 M
  pixels. Static JPEG/PNG/WebP, legacy XOR and verified V1/V2 DAT decode;
  single-picture WXGF decodes to JPEG through `attachments/wxgf.py` when the
  optional pillow-heif extra or an `ffmpeg` binary is installed; animated and
  alpha WXGF and other HEVC files are unsupported. A thumbnail never stands in for an
  original, and a first frame is never labeled an original. Media key material
  is derived only from documented app-data locations or an owner-only
  `image-material.json` in private state; no debugger runs during reads, and
  database keys are never used as media keys.
- **Acceptance proof** (`prove`): a private selection lists `samples` for
  `message`, `contact`, `group`, `reply`, `original_image` and `ordinary_file`,
  each with explicit expected values; message samples pin conversation and
  database/table/local-row identity. Only `expectation_basis: user_confirmed`
  (set after independent confirmation) can pass; missing checks and
  automatically selected expectations cannot. Production JSON cannot assert
  `synthetic_fixture` ground truth or override the detected build. Detailed
  evidence goes to private `proofs/`; the public report omits sample content,
  identifiers, hashes and paths.
- **Errors:** every failure surfaces as a `BridgeError` code; CLI exit codes
  are listed in [cli.md](cli.md#exit-codes). MCP codes are in
  [mcp.md](mcp.md#errors-and-trust).

## Tests

`tests/unit/` and `tests/integration/` use synthetic data only. `tests/support/`
provides the writable SQLCipher fixture engine (`encrypted.py`, never imported
by production), hand-authored schemas, sample builders, image generators, a
complete synthetic proof and a controlled setup backend. Native tests need the
SQLCipher library above; the suite has no skipped tests.
