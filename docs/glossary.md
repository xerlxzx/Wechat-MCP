# Glossary

Terms in alphabetical order. Each entry links to the document that owns the
fact.

**Account root.** The WeChat data folder for one signed-in account. The bridge
reads its `db_storage` directory and its media folders. It never changes the
content of the databases. A read-only open can leave `-wal` and `-shm` files
beside them. See [data-flow.md](data-flow.md) and [privacy.md](privacy.md).

**Adapter.** The code that interprets source rows for the listed WeChat builds.
The only adapter covers 4.1.15 builds 270102 and 270135 and 4.2.0 build
270348. It turns rows into messages, replies, contacts, groups and attachment
references. See [architecture.md](architecture.md#packages).

**Archive.** The private SQLite file `archive.sqlite3` that v0.2.0 and earlier
wrote to the state directory: a plaintext copy of the history plus its search
index. v0.3.0 never reads it. `archive-remove` deletes it. See
[architecture.md](architecture.md#runtime-state).

**Attachment ref.** A record that ties a message to a file or image resource,
with a kind, a representation (original or thumbnail) and an availability. The
bytes come from WeChat's media folders on request. See
[mcp.md](mcp.md#attachment-delivery).

**Availability.** An attachment's state: `local_unverified`, `not_local`,
`unsupported_format` or `identity_mismatch`. See [mcp.md](mcp.md#tools).

**Build.** WeChat's `CFBundleVersion` number, such as 270102. The adapter
accepts only listed builds. See [compatibility.md](compatibility.md).

**CDN.** Content delivery network. Here, Tencent's servers that hold WeChat
files and images. The experimental `download_from_cdn` tool can fetch one
missing original from there. It is off by default and was never tested on a
real account. See [mcp.md](mcp.md#experimental-cdn-download).

**Coverage.** What the bridge can read relative to the source: mapped message
tables, missing tables, database count, and flags such as
`complete_phone_history: false`. See [compatibility.md](compatibility.md).

**Cursor.** An opaque, authenticated paging token bound to a method, filters
and limit. A cursor from v0.2.0 returns `cursor_expired`. See
[mcp.md](mcp.md#paging).

**Identity secret.** The 32-byte key in `identity.json` that derives every
opaque ID. Deleting it changes all IDs and invalidates cursors. See
[architecture.md](architecture.md#runtime-state).

**Incarnation.** One life of a source database: a relative path plus a salt. A
new salt is a new incarnation with a new database ID. A same-salt rewrite keeps
its ID and awaits key reverification. See
[architecture.md](architecture.md#key-contracts).

**Key manifest.** `keys.json`, the verified per-database keys. See
[setup.md](setup.md).

**LLDB capture.** The one-time step that runs a signed copy of WeChat under
Apple's debugger to obtain database keys. See [setup.md](setup.md).

**Master secret.** A passphrase from which SQLCipher derives a database key
with that database's salt, when WeChat uses one passphrase for several
databases. Setup saves it in `master_secrets.json`, and `verify-keys` uses it
to derive keys for new or rebuilt databases. See
[setup.md](setup.md#master-secret).

**MCP.** Model Context Protocol. The bridge serves typed tools to a client
over stdio. Every tool only reads, except `send_message`, which is on by
default and sends a text message without asking a person, and the
experimental CDN download
(`enable-cdn-download`), which is off by default. See [mcp.md](mcp.md).

**`next_action`.** One fixed word, in every error and in the `doctor`,
`verify-keys`, `setup` and `status` results, that names the next step, for example `run_verify_keys` or
`wait_for_project_update`. See [troubleshooting.md](troubleshooting.md#next-action).

**Opaque ID.** An identifier of the form `<kind>_<hex>`, made with the
identity secret. Contact, conversation and moment IDs are 64 hex characters of
keyed HMAC-SHA256. Message and attachment IDs are self-locating IDs. An ID
stays stable while the identity secret and the source incarnation stay the
same. See [mcp.md](mcp.md#ids).

**Self-locating ID.** A message or attachment ID that holds the database,
table and row it names, encrypted with AES-SIV under a key derived from the
identity secret. A lookup reads that one row, so no ID index is built. Its
length shows only the size class of the row ID and, for an attachment, the
kind of marker and the length of a short text marker (up to 16 bytes); it
holds no raw WeChat identifier in readable form. IDs of this form started in
v0.4.0. An older 64-hex message or attachment ID returns
`invalid_id` with the reason `id_from_older_version`. See [mcp.md](mcp.md#ids).

**Plan.** A one-hour setup record under `setup/<plan-id>/` that names the app
copy, the databases and the recovery state. See [setup.md](setup.md#procedure).

**Proof (`prove`).** The maintainer command that checks private, user-confirmed
samples against the source. The public report omits content and identifiers.
See [architecture.md](architecture.md#key-contracts).

**Provisional build.** An installed WeChat build that is not on the supported
list. The bridge accepts it only while its database layout matches the layout
recorded by the last successful open. Results from it carry `provisional: true`.
See [compatibility.md](compatibility.md#provisional-builds).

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

**SQLCipher.** The encrypted variant of SQLite that WeChat uses for its
databases. The bridge loads a native SQLCipher library to read them with
the saved keys. See [architecture.md](architecture.md#packages).

**State directory.** The private folder for keys, identity, setup plans and
locks, and the v0.2.0 archive if it is still there. The default is
`~/Library/Application Support/WechatBridge`. See
[architecture.md](architecture.md#runtime-state).

**Verified keys.** Saved keys that authenticated a schema read of their
database. Ordinary reads use only these. Verification does not check every
page. See [architecture.md](architecture.md#key-contracts).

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
