# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims
to follow [Semantic Versioning](https://semver.org/) once it reaches 1.0.

## [Unreleased]

### Added

- Provisional support for WeChat 4.2.0 build 270348. Its required tables and
  columns match 4.1.15, and text and image thumbnails written by 4.2.0 import
  and decode. Original images, ordinary files and setup on 4.2.0 are not yet
  validated. Each supported build is now bound to its exact version string,
  and a mixed version and build pair is refused with `unsupported_build`. See
  `docs/compatibility.md`.
- An installed WeChat 4.x build that is not on the supported list now runs
  provisionally when its interpreted schema matches the schema recorded by the
  last successful open, so an auto-update with an unchanged schema no longer
  stops refreshes. Any other unlisted build is refused with
  `unsupported_build`, and so are missing keys and schema mismatches on that
  path; transient failures keep their own code. A table name that the recorded
  schemas do not have also refuses the build. A provisional adapter version
  ends with `+provisional`.
- A provisional `unsupported_build` refusal carries a redacted `reason` (one
  fixed word, such as `no_baseline`, `schema_changed` or `new_table`) in error
  output, in the failed `archive-refresh` result and as `last_refresh_reason`
  in `archive-status` and the `status` tool.
- `archive-status` and the `status` tool show the `adapter_version` that built
  the active generation. Older generations show `null`.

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

[Unreleased]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/xerlxzx/Wechat-MCP/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/xerlxzx/Wechat-MCP/releases/tag/v0.1.1
