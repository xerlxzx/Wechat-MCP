# Glossary

Terms in alphabetical order. Each entry links to the document that owns the
fact.

**Account root.** The WeChat data folder for one signed-in account. The bridge
reads its `db_storage` directory and its media folders, and never writes to it.
See [data-flow.md](data-flow.md).

**Adapter.** The code that interprets source rows for the listed WeChat builds.
The only adapter covers 4.1.15 builds 270102 and 270135 and 4.2.0 build
270348. It turns rows into messages, replies, contacts, groups and attachment
references. See [architecture.md](architecture.md#packages).

**Archive.** The private SQLite file `archive.sqlite3` in the state directory.
It holds generations and the search index, and is separate from WeChat's
databases. See [architecture.md](architecture.md#runtime-state).

**Attachment ref.** A record that ties a message to a file or image resource,
with a kind, a representation (original or thumbnail) and an availability. The
bytes come from WeChat's media folders on request. See
[mcp.md](mcp.md#attachment-delivery).

**Availability.** An attachment's state: `local_unverified`, `not_local`,
`unsupported_format` or `identity_mismatch`. See [mcp.md](mcp.md#tools).

**Build.** WeChat's `CFBundleVersion` number, such as 270102. The adapter
accepts only listed builds. See [compatibility.md](compatibility.md).

**Coverage.** What the archive holds relative to the source: mapped message
tables, missing tables, database count, and flags such as
`complete_phone_history: false`. See [compatibility.md](compatibility.md).

**Cursor.** An opaque, authenticated paging token bound to a method, filters,
limit and pinned generation. See [mcp.md](mcp.md#paging).

**Freshness / stale.** `archive-status` reports `stale: true` when no
generation is active, the source files changed since publication, or the last
refresh failed. See [troubleshooting.md](troubleshooting.md).

**Generation.** One complete, immutable import of the source into the archive.
A refresh publishes a new generation atomically or leaves the previous one
active. The store keeps the current and previous complete generations. See
[architecture.md](architecture.md#key-contracts).

**Identity secret.** The 32-byte key in `identity.json` that derives every
opaque ID. Deleting it changes all IDs and invalidates cursors. See
[architecture.md](architecture.md#runtime-state).

**Incarnation.** One life of a source database: a relative path plus a salt. A
new salt is a new incarnation with a new database ID. A same-salt rewrite keeps
its ID and awaits key reverification. See
[architecture.md](architecture.md#key-contracts).

**Key manifest.** `keys.json`, the verified per-database keys. See
[setup.md](setup.md).

**Master secret.** A passphrase from which SQLCipher derives a database key
with that database's salt, when WeChat uses one passphrase for several
databases. Setup saves it in `master_secrets.json`, and
`verify-keys` uses it to derive keys for new or rebuilt databases. See
[setup.md](setup.md#master-secret).

**LLDB capture.** The one-time step that runs a signed copy of WeChat under
Apple's debugger to obtain database keys. See [setup.md](setup.md).

**MCP.** Model Context Protocol. The bridge serves typed tools to a client
over stdio. It is read-only unless sending (`serve --enable-send`) or the
experimental CDN download (`enable-cdn-download`) is on. See [mcp.md](mcp.md).

**Opaque ID.** An identifier of the form `<kind>_<64 hex>`, derived by keyed
HMAC-SHA256. It stays stable while the identity secret and the source
incarnation stay the same. See [mcp.md](mcp.md#tools).

**Plan.** A one-hour setup record under `setup/<plan-id>/` that names the app
copy, the databases and the recovery state. See [setup.md](setup.md#procedure).

**Proof (`prove`).** The maintainer command that checks private, user-confirmed
samples against the source. The public report omits content and identifiers.
See [architecture.md](architecture.md#key-contracts).

**Reconcile.** A full, bounded scan of the source into a new generation. See
[architecture.md](architecture.md#key-contracts).

**Representation.** `original`, `thumbnail`, `source` or `decoded`. The server
keeps the label with the bytes and never substitutes one for another. See
[mcp.md](mcp.md#attachment-delivery).

**Shard.** One `message/message_<n>.db` database. The number of required
databases grows with the shard count. See
[architecture.md](architecture.md#key-contracts).

**Source acceptance.** The check that the bridge's output matches what WeChat
shows. It needs a full-resolution original image and independently confirmed
samples, and it is blocked. Results are best effort until it passes. See
`prove` in [architecture.md](architecture.md#key-contracts).

**State directory.** The private folder for keys, identity, archive, setup plans
and locks. The default is `~/Library/Application Support/WechatBridge`. See
[architecture.md](architecture.md#runtime-state).

**Verified keys.** Saved keys that authenticated a schema read of their
database. Ordinary reads use only these. Verification does not check every
page. See [architecture.md](architecture.md#key-contracts).

**Watcher.** The legacy archive watcher that `archive-watch` runs. It polls
database and WAL metadata and reconciles the archive. `serve` no longer starts
it. See [mcp.md](mcp.md#launching).

**WAL / SHM.** SQLite's write-ahead log (`-wal`) and shared-memory index
(`-shm`) beside a database. SQLite appends recent writes to the WAL before it
folds them into the main file. SQLCipher merges the WAL on read, and the
bridge never merges pages itself. See
[architecture.md](architecture.md#key-contracts).

**WeChat.disabled.** The name that setup gives its app copy after capture, so
that the copy cannot start. Recovery then deletes it from `setup/<plan-id>/`.
Versions before 0.3.0 kept it. See [uninstall.md](uninstall.md).

**WXGF.** WeChat's newer proprietary image container: a short header in front
of one HEVC picture (two with an alpha layer). With a WXGF decoder installed
(the `heif` extra or `ffmpeg`), the bridge decodes a single-picture WXGF to
JPEG; otherwise, and for alpha or animated WXGF, it returns the raw file with
a label. See [mcp.md](mcp.md#attachment-delivery).
