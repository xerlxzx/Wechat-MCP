# Dependency and reference provenance

SQLCipher is an external native dependency. The repository does not vendor it. Tested source: [v4.19.0](https://github.com/sqlcipher/sqlcipher/tree/v4.19.0), archive SHA-256 `7075f96cbabe45b4ecfc2e6b1745a625f856f695b0827a5506ce9ed85b906aa0` (also published by Homebrew). SQLCipher is BSD-3-Clause; underlying SQLite is public domain. The installed dependency's source/license is retained in the local build directory; see upstream LICENSE.md and README.md before redistributing binaries.

The native Python reader is its own implementation of the documented SQLite/SQLCipher C interfaces. Public WeChat reference snapshots informed the format work, and none of their code is included. One extraction reference is adapted: the capture helper identified below. The project includes no GPL or noncommercial application code. The only GPL-licensed component is the optional `heif` extra below, which you install only if you choose to.

## Adapted setup capture helper

`src/wechat_bridge/setup/lldb_capture.py` adapts `capture_keys.py` from [acmerfight's local toolkit](https://gist.github.com/acmerfight/0a01249ef72970d07a2603dbb629e80f), gist revision `c98dbb10cf23c30e83d5d744905101b0880887a0`. The inspected original file SHA-256 is `0b0b9f9296bf02219c07537827ed9ce97671611ffeab36572bedb267a7704d65`. MIT license retrieved at that revision: `72380798af61d6131287b0dd3c8dc5345535df641002fece3a02d7ef109c5f8e`; full text in `third_party/licenses/acmerfight-toolkit.txt`.

Changes: private PID/start/executable ownership record, source symlink refusal,
sanitized launch/top-level error output, and integration with this project's
explicit setup lifecycle and native verification. No upstream UI/sending code
is included. Tests cover native page authentication with synthetic fixtures.
Since v0.3.0 the file also holds the passphrase tally and the master-secret
handover, adapted from the fork in the next section.

## Code adapted from the ethanyzhang fork

Version 0.3.0 adapts code from [@ethanyzhang](https://github.com/ethanyzhang)'s
fork of this project, [github.com/ethanyzhang/Wechat-MCP](https://github.com/ethanyzhang/Wechat-MCP),
at commit `8f7cf42727082d6409073731c6f5e9e3fd573f1c`. The fork is MIT licensed.
Its `LICENSE` file keeps this project's copyright line unchanged, and the
fork's changes are under the same MIT terms. The full text is in
`third_party/licenses/ethanyzhang-wechat-mcp.txt` (SHA-256
`f628826ec7e8f681c581de165ccd9df0d66da5061a0fb7cd912a7f1674fe8e9e`).

Adapted features: live reading of WeChat's databases, the `send_message` tool
and its Swift helper, the master secret, Moments, unread counts and recency,
`recent_messages`, display names on messages, system notices and pats, the
`sql` tool, and the setup re-sign that keeps the app's entitlements.

Files that carry an "adapted from" line for the fork:

- `src/wechat_bridge/adapters/messages.py`
- `src/wechat_bridge/adapters/moments.py`
- `src/wechat_bridge/adapters/sql.py`
- `src/wechat_bridge/adapters/wechat_4_1.py`
- `src/wechat_bridge/cli.py`
- `src/wechat_bridge/mcp/server.py`
- `src/wechat_bridge/mcp/service.py`
- `src/wechat_bridge/search/cursor.py`
- `src/wechat_bridge/search/live.py`
- `src/wechat_bridge/search/moments.py`
- `src/wechat_bridge/send/driver.py`
- `src/wechat_bridge/send/log.py`
- `src/wechat_bridge/send/macos.py`
- `src/wechat_bridge/send/sender.py`
- `src/wechat_bridge/send/tool.py`
- `src/wechat_bridge/send/wechat_ui.swift`
- `src/wechat_bridge/setup/capture.py`
- `src/wechat_bridge/setup/lldb_capture.py`
- `src/wechat_bridge/setup/recovery.py`
- `src/wechat_bridge/setup/system.py`
- `src/wechat_bridge/source/keys.py`
- `tests/integration/test_capture_lifecycle.py`
- `tests/support/encrypted.py`
- `tests/support/live.py`
- `tests/support/moments.py`
- `tests/support/samples.py`
- `tests/support/setup.py`
- `tests/unit/test_master_secret.py`
- `tests/unit/test_messages.py`
- `tests/unit/test_passphrase_tally.py`
- `tests/unit/test_send.py`
- `tests/unit/test_send_macos.py`
- `tests/unit/test_trial_copy.py`

Our changes: the code was written again from the fork's tree, with no merge of
its commits. The live layer adds a per-call time budget, partial pages,
resumable index builds and cursors without table names or row IDs. The send
path adds recipient name checks, a send log and block list, and a checked
helper build. Notices and pats are cleaned to one line. Tests use synthetic
data only. No document, count, date or contact detail from the fork is
included. The CHANGELOG lists each change.

## Unicode confusables data

`src/wechat_bridge/send/confusables.txt` is built from the Unicode
confusables data of [UTS #39](https://www.unicode.org/reports/tr39/),
version 18.0.0 (file date 2026-08-06), from
`https://www.unicode.org/Public/security/latest/confusables.txt`. Copyright ©
Unicode, Inc. The data is under the Unicode License V3; the full text is in
`third_party/licenses/unicode-license-v3.txt` (SHA-256
`e7a93b009565cfce55919a381437ac4db883e9da2126fa28b91d12732bc53d96`), and the
project wheel includes it.

Changes: `scripts/build_confusables.py` keeps the mappings whose source
character is outside ASCII, as code points in hex, and drops the comments.
The send path uses the data to count names that look the same.

## Source-format and image dependencies

The identity, protobuf/XML, resource mapping and image modules are independent
implementations informed by observed metadata and public format references.
No parser or media source code was copied from those references. The public V1
format constant is not an account key.

Locked runtime dependencies, with license expressions from installed package
metadata: Pillow 13.0.0 (`MIT-CMU`), cryptography 50.0.2 (`Apache-2.0 OR BSD-3-Clause`),
cffi 2.1.1 (`MIT-0`) and pycparser 3.0 (`BSD-3-Clause`). Their distributions retain
their own notices. The project wheel includes this file, the full adapted
capture-helper MIT license and the full MIT license of the fork.

## Optional WXGF decoders

The optional `heif` extra installs `pillow-heif==1.9.0`. Its own source is
`BSD-3-Clause`, but its binary wheels are licensed GPLv2 as a whole because
they bundle libheif 1.23.7 (LGPLv3), libde265 1.1.3 (LGPLv3) and x265 4.3
(GPLv2); see the wheel's `LICENSES_bundled.txt`. The extra is not installed
by default, and the core runs and passes its tests without it. The MIT
license of this project's own code is unchanged. Install it only if you
accept those terms: `uv sync --locked --extra heif`. The test suite never
loads it and uses a stand-in decoder instead.

The other WXGF decoder is an `ffmpeg` binary that the user installs (for
example `brew install ffmpeg`). The bridge runs it as a separate program with
an argument list and links nothing from it. Its license depends on how it was
built.

## MCP runtime

The official Python MCP SDK is locked to `mcp==2.3.0` (`MIT`) and
`mcp-types==2.3.0` (`MIT`). No SDK source is copied into this project.
The lock also includes the following runtime distributions. License names
below come from the installed distribution metadata; each distribution
retains its own license files and notices.

| License | Distributions and locked versions |
| --- | --- |
| MIT | annotated-types 0.8.0; anyio 4.15.1; attrs 26.1.0; h11 0.16.0; jsonschema 4.26.0; jsonschema-specifications 2025.9.1; pydantic 2.13.5; pydantic-core 2.46.5; PyJWT 2.15.1; referencing 0.37.0; rpds-py 2026.9.1; truststore 0.10.4; typing-inspection 0.4.4 |
| BSD-3-Clause | click 8.5.0; httpcore2 2.13.1; httpx2 2.13.1; idna 3.20; sse-starlette 3.5.0; starlette 1.7.0; uvicorn 0.54.0 |
| Apache-2.0 | opentelemetry-api 1.45.1; python-multipart 0.0.32 |
| PSF-2.0 | typing-extensions 4.16.0 |

`uv.lock` also lists `pywin32` (Windows only) and `httpx2-jsfetch`
(Emscripten only). Their markers exclude them from a macOS install, so they
are not part of this project's runtime.
