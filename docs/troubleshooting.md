# Troubleshooting

Find what you saw, read what it means, and take the listed step. The CLI prints
errors as `{"error": "<code>", "next_action": "<action>"}`. MCP tools return
the same fields with `isError` set. Source: `BridgeError` in
`src/wechat_bridge/core/errors.py`.

One rule covers every row: **an ordinary query never needs setup.** Every
tool and `serve` use the keys already saved in `<state-dir>/keys.json`. Run
`setup` only when a row below says so, and only after `verify-keys` fails.
[setup.md](setup.md) holds the procedure.

`<state-dir>` is `~/Library/Application Support/WechatBridge` unless you set
`--state-dir` or `WECHAT_BRIDGE_STATE_DIR`.

## Start here

Two commands give most answers. `doctor` only reads; `verify-keys` can update the saved keys:

```sh
uv run wechat-bridge doctor          # environment, WeChat version and build, setup_supported
uv run wechat-bridge verify-keys     # which databases have a working key
```

The MCP `status` tool reports whether the tools can read WeChat now, the
`source_error` and its `reason` when they cannot, the text index status and
the saved key count. It prints counts and no message text.

## Next action

`doctor`, `verify-keys`, the `setup` commands, the `status`
tool and every error carry `next_action`: one word that names the next step.
An agent can act on it without parsing the tables below. The words are:

| `next_action` | Step |
| --- | --- |
| `none` | Nothing to do. |
| `install_requirements` | Install the missing tool that `doctor` or the error code names. `doctor` does not check Apple's command line tools; for `send_helper_unavailable` and `setup_command_failed`, run `xcode-select --install`. |
| `run_discover` | Run `uv run wechat-bridge discover`. |
| `select_account` | Stop and tell the person. This Mac user has more than one WeChat account folder, and v0.4.0 has no command to choose one. Do not list or open the account folders: their names are WeChat IDs, and anything an agent reads goes to its model provider. The person can use the stopgap under `account_selection_required` below. |
| `run_verify_keys` | Run `uv run wechat-bridge verify-keys` and read `issues`. |
| `ask_user_consent_for_setup` | Key capture is needed. Ask the person first, as [setup.md](setup.md) says. |
| `run_setup_recover` | Run `uv run wechat-bridge setup recover --plan-id <plan>`. |
| `retry_later` | Wait, then retry once. |
| `call_again` | Repeat the same call with the same arguments. Each call continues the work. Stop when the result changes. |
| `fix_request` | Change the tool arguments. |
| `ask_user` | Only the person can act (permission, sign-in, WeChat window). |
| `wait_for_project_update` | The WeChat build is not supported for this step. Do not run setup. |
| `stop_and_report` | Stop and report the code. Unknown codes get this word. |

The table that maps each code to one word is in
`src/wechat_bridge/core/next_action.py`. [mcp.md](mcp.md#next-action) explains
each word.

## Setup and key errors

| You see | What it means | Safe next step |
| --- | --- | --- |
| `invalid_private_state` | `config.json` is missing or unreadable. | Run `uv run wechat-bridge discover`. It reads no messages. |
| `setup_required` | `keys.json` does not exist. No capture has finished on this Mac. | Run the setup procedure once, on WeChat 4.1.15 build 270102 or 270135 only; setup refuses every other build. If you had keys before, stop: do not recreate the file, and see [setup.md](setup.md#when-to-run-setup). |
| `key_coverage_incomplete`, or `verify-keys` exits 2 with `"ready": false` | A database has no verified key. WeChat may have created a new message shard. | Run `verify-keys` again and follow its `next_action`; it adds a key from a saved master secret when it can. If a database still shows `missing_key` on 4.1.15 build 270102 or 270135, run setup once; saved keys stay in place. On any other build, do not run setup, because setup refuses it. When only message shards lack a key, the tools read the other shards and mark each result with `key_coverage_incomplete`. A core database without a key blocks every tool until the key is saved. |
| `invalid_key_manifest` | `keys.json` failed validation. | Do not edit or delete it. Stop and report. Deleting it forces a new capture. |
| `inventory_missing` | `keys.json`, `master_secrets.json` or `identity.json` exists, but `inventory.json` does not. That file holds the account and database IDs that the saved keys belong to. A new file would give every database and message a new ID and leave every key unused, so the bridge refuses to create one. | Stop and report. Restore `inventory.json` from where it was moved, if you know. Do not delete `keys.json` to get past this. |
| `invalid_inventory` | `inventory.json` is not valid JSON or does not have the expected fields. | Stop and report. Do not edit or delete the file; the bridge does not replace it. |
| `invalid_master_secrets` | `verify-keys` needed a derived key, and `master_secrets.json` failed validation. | Delete `master_secrets.json`, then run `verify-keys` again. `keys.json` stays valid. The next setup run saves a new secret. Report the code. |
| `unsupported_build` | The installed WeChat is not on the supported list (4.1.15 builds 270102 and 270135, 4.2.0 build 270348), and the provisional rule refused it: no recorded schema exists, its schema does not match the recorded schema, or its saved keys are missing or incomplete. A listed build paired with the wrong version string is also refused. | Wait for a project update. Setup cannot fix this and no downgrade is needed. See [compatibility.md](compatibility.md). |
| `source_version_unavailable` | The bridge could not read `/Applications/WeChat.app/Contents/Info.plist`. | Check that WeChat is installed in `/Applications`, then run `doctor`. |
| `unsupported_schema` | The database layout differs from the tested build. | Run `inspect-schema` and report the code. Do not run setup. |
| `setup_prerequisites_missing` | The Mac is not arm64, or the command runs as root. | Run `setup prepare` as your normal user on an Apple silicon Mac. |
| `doctor` shows `"setup_supported": false` and `next_action` `wait_for_project_update` | No keys are saved, and setup does not accept the installed WeChat build. | Do not run setup and do not downgrade. Wait for a project update. |
| `setup_build_unvalidated` | `setup prepare` or `setup run` found a WeChat build other than 4.1.15 build 270102 or 270135. Setup capture is not validated on it (4.2.0 build 270348 included). Nothing was copied or launched. | Do not retry and do not downgrade. Existing keys stay. Wait for a project update. |
| `setup_command_failed` | An Apple tool (`lldb`, `codesign` on the installed app, or the system `python3`) failed. | Run `xcode-select --install`, then start again from `setup prepare`. |
| `status: setup_copy_failed` | `ditto` could not copy the app, most often because the disk is full. | Free disk space, then run `setup prepare` and `setup run` again. |
| `status: setup_sign_failed`, `status: setup_entitlements_mismatch` | `codesign` could not sign the copy, or the signed copy did not keep the app's entitlements. Capture did not start, and recovery deleted the copy. | Stop and report. Do not retry. |
| `unvalidated_build_mismatch`, `unvalidated_build_not_confirmed` | The maintainer's override for an unvalidated build was wrong or not typed on a terminal. Nothing was copied. | Only the project maintainer runs this. See [setup.md](setup.md#testing-setup-on-an-unvalidated-build). |
| `client_exit_required` | A WeChat process is running. | Quit WeChat yourself (Cmd+Q), confirm with `pgrep -x WeChat`, then rerun `setup run`. Do not kill the process. |
| `setup_plan_stale`, `invalid_setup_plan` | The plan expired after one hour, WeChat or its databases changed, or the plan id is wrong. | Run `setup prepare` again and use the new `plan_id`. |
| `setup_busy` | Another `setup run` or `setup recover` holds `.setup.lock`. | Wait for it to finish, then retry. The kernel frees the lock when the holder exits. |
| `setup_recovery_required`, or `next_action` `run_setup_recover` from `doctor`, `verify-keys` or `status` | An earlier plan never finished recovery, for example because the computer lost power during `setup run`. The app copy or raw-key copies can still be in the plan directory. | Run `setup recover --plan-id <setup_plan_id>`. The output shows `setup_plan_id`; it is also in `<state-dir>/setup/active.json`. |
| `setup_copy_exists`, `invalid_setup_copy` | The plan directory already holds a copy of the app. | Run `setup recover` for that plan, then `setup prepare`. |
| `process_inspection_unknown` | The process check failed. | Retry once. If it repeats, stop and report. |
| `status: capture_timeout`, `capture_process_ended`, `debug_launch_failed`, any other `capture_*` code, `source_changed`, `partial_coverage` | `setup run` ended without full coverage. | See the status table in [setup.md](setup.md#failure-codes-and-actions). Retry no more than once, and never in a loop. |
| `recovery_status: manual_restore_required` | The temporary WeChat copy was not proved gone. | Quit the extra WeChat window yourself, then run `setup recover --plan-id <id>`. |
| `recovery_status: copy_cleanup_failed` | Recovery could not delete the app copy in the plan directory. | Run `setup recover --plan-id <id>` again. If it repeats, delete `setup/<plan-id>/WeChat.disabled` by hand. |

## Discovery and source errors

| You see | What it means | Safe next step |
| --- | --- | --- |
| `account_selection_required` | More than one WeChat account folder has a `db_storage` directory under this Mac user's WeChat data. `discover` picks the account itself and accepts exactly one. v0.4.0 has no command or option to choose between several accounts. | Stop and report, or use this stopgap. The person does it in their own Terminal; an agent must not list the account folders, because their names are WeChat IDs, and the model provider would see them. Write `config.json` by hand in the private folder (`~/Library/Application Support/WechatBridge`, folder mode 0700, file mode 0600) with `{"version": 1, "account_root": "<absolute path of the account folder to use>", "sqlcipher_library": "<absolute path of libsqlcipher.dylib>"}`. The account folders are under `~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files`; Homebrew's library is `/opt/homebrew/opt/sqlcipher/lib/libsqlcipher.dylib`. Then `discover` exits 0 and `verify-keys` reaches `setup_required`. |
| `source_not_found` | No WeChat account directory exists on this Mac. | Sign in to WeChat once, then run `discover`. |
| `required_source_missing` (in `issues`) | WeChat has not created a required database for this account. | Stop and report. Opening WeChat and loading your chats may create the files, after which `discover` can run again. |
| `source_inventory_limit` | More than 4096 entries sit under `db_storage`. The walk stops at that limit. | Stop and report. The limit is in `source/discovery.py`. |
| `source_symlink` | A symlink sits inside the WeChat data folder. The bridge refuses to follow it. | Find and remove the symlink only if you created it. Otherwise report it. |
| `source_unreadable`, `source_header_invalid` | A database or the data folder cannot be read, or a file has a truncated header. | Check that macOS has granted your terminal access to WeChat's app data, then retry. |
| `source_busy`, `source_changed` | WeChat held a lock longer than 2 seconds, or replaced a database during the call. The server already retried twice. `source_busy` also comes when another call of the server held the source for the whole budget of this call. | Retry once. If it repeats, report the code. |
| `call_timeout`, `query_timeout`, `result_too_large` | The call ran past its 10 second budget, one statement ran past 5 seconds, or a result passed 8 MiB. | Retry once with a narrower filter or a smaller `limit`. |
| `index_building` | The call ran out of time while the server read message tables, built the Moments index or scanned WeChat's text index, and it kept the work done so far. On a large account, a `search_messages` call or any page of `list_attachments` or `list_missing_attachments` can return it. `get_moment` returns it while the Moments index is built. | Repeat the same call. Each call continues the build. Repeat until the call returns a result. |

## The old archive

v0.2.0 kept a plaintext copy of the chat history in the state folder
(`archive.sqlite3`). v0.3.0 never reads it. Only `archive-remove` deletes it,
and only after a person types `delete` in a terminal. See
[Upgrading from v0.2.0](install.md#from-v02).

| You see | What it means | Safe next step |
| --- | --- | --- |
| `command_removed` | You ran `archive-refresh`, `archive-status`, `archive-watch` or `search-index`. v0.3.0 reads WeChat's databases at each call and needs none of them. | Read `hint`. Use the `status` tool or `doctor` instead. |
| `confirmation_required` | `archive-remove` ran without a terminal, for example from an agent. | Ask the person to run `uv run wechat-bridge archive-remove` in a terminal. |
| `archive_in_use` | A v0.2.0 server still holds an archive lock and could write the archive again. | Close every agent session that runs the old server, then run `archive-remove` again. |
| `archive-remove` prints `"status": "partly_removed"` | A file could not be deleted. `not_removed` names it. | Check the owner and permissions of that file in the state folder, then run `archive-remove` again. |
| `operation_cancelled` | You pressed Control-C. | Run the command again. |

## MCP tool errors

Codes and causes are listed in [mcp.md](mcp.md#errors-and-trust). The ones
people ask about most:

| You see | What it means | Safe next step |
| --- | --- | --- |
| `cursor_expired` | The cursor came from v0.2.0, which read an archive, or a search cursor came from WeChat's text index and the index cannot be read now. IDs did not change. | Repeat the first request without a cursor. |
| `text_index_unavailable` in a search page's `diagnostic_codes` | Search cannot read WeChat's text index, so it scanned the message tables (`search_source: "message_scan"`). `text_index_status` is `not_present` (WeChat has not created `message_fts.db`), `key_missing` (no saved key for it), `unsupported_schema` or `unreadable`. The results are newest first and slower to page. | Keep calling while `next_cursor` is not null. For `key_missing` or `unreadable`, run `verify-keys`; it asks for setup consent when it cannot add the key itself. `not_present` means WeChat has not built its index yet. `unsupported_schema` needs a project update. |
| `moments_unavailable` | A Moments tool cannot read `sns/sns.db`. `reason` is `not_present` (WeChat has not created it), `key_missing` (no saved key for it), `unsupported_schema` or `unreadable`. | Follow `next_action`. `not_present` gives `ask_user`. `key_missing` and `unreadable` give `run_verify_keys`, and `unsupported_schema` gives `wait_for_project_update`. When `verify-keys` cannot add the key itself, its `moments` block asks for setup consent; its top-level `next_action` does not. The other tools still work. |
| `moment_not_found` | The `moment_id` is not in WeChat's Moments database now. | List the posts again with `list_moments` and use an ID from that reply. |
| `moments_feed_limit` | The Moments database holds more than 200,000 posts or notifications, or more post text than the in-memory bound. | Stop and report the code. The other tools still work. |
| A Moments page with `"scan_incomplete": true` and no items | The Moments index was still being built when the call reached its time limit. | Call again with its `next_cursor`. The build goes on from where it stopped. |
| `timeline_tie_limit` | More than 20,000 messages share the same time, in one conversation or, for `recent_messages`, across all chats. The bridge does not page such a group. | Stop and report the code. |
| `session_activity_unavailable` | The session table of this WeChat build has no `unread_count` column (`reason` `unread_count_missing`) or no `last_timestamp` column (`last_timestamp_missing`). The bridge does not guess the values. | Call `list_conversations` without `unread_only` and `sort`; each item then shows `null`. Wait for a project update. |
| `invalid_sort`, `invalid_order`, `start_required` | `sort` is not `name` or `recent`, `order` is not `desc` or `asc`, or `recent_messages` has no `start`. | Fix the argument. See [mcp.md](mcp.md#tools). |
| `invalid_cursor` | The cursor was altered, or you changed a filter or `limit` between pages. | Start again without a cursor and keep the filters fixed while paging. |
| `invalid_arguments`, `invalid_filter` | An unknown argument, or a `kind`, `type`, `representation` or `availability` outside the allowed values. | Check the argument table in [mcp.md](mcp.md#tools). |
| `content_too_large` | A reply or attachment passed a size bound (8 MiB attachment maximum). | For a source file, pass `offset: 0` and follow `next_offset`. See [mcp.md](mcp.md#large-files). |
| `invalid_offset` | `offset` is below 0, past the end of the file, not an integer, or used with a decoded image. | Start at `offset: 0` with `representation` `source`, then use each `next_offset`. |
| `wxgf_decoder_unavailable` (as `diagnostic_code`) | The image is WXGF and no decoder is installed, or the `ffmpeg` binary could not start. | Run `uv sync --locked --extra heif`, or `brew install ffmpeg`. Then restart `serve`. `status` lists found decoders in `image_decoding.wxgf_decoders`. |
| `wxgf_decode_failed` (as `diagnostic_code`) | Every installed WXGF decoder rejected the picture or returned the wrong size. | Fetch the labeled source bytes with `representation: source`. Report the code, not the image. |
| `image_key_ambiguous` (as `diagnostic_code`) | The image key material holds more than one XOR byte for the AES key of this WXGF image, and the bridge refuses to guess. | Fetch the source bytes. Report the code; do not edit `image-material.json` by hand. |
| `unsupported_image_format` on a WXGF image | The WXGF file has an alpha layer or more than one picture. | Fetch the source bytes. A first frame is never returned as the image. |
| `image_decode_timeout`, `decoded_image_too_large` on a WXGF image | `ffmpeg` ran past 15 seconds, or its output passed the size bound for the picture. | Retry once. If it repeats, use the source bytes. |
| `ui_automation_disabled` | `wechat-bridge reveal` ran while the helper is off. This is the default. | Run `wechat-bridge ui-automation on` in a terminal if you want the helper. |
| `ui_automation_enable_requires_terminal`, `ui_automation_enable_cancelled` | `ui-automation on` ran without a terminal, or the typed line was not the exact phrase. The helper stays as it was. | The person runs the command in Terminal and types the phrase exactly, only if they accept the risks. |
| `ui_automation_permission_missing` | The app that runs the command (Terminal, your agent's host) has no Accessibility or Automation permission. | System Settings > Privacy & Security > Accessibility: turn it on for that app. Allow Automation for System Events if macOS asks. |
| `wechat_window_unavailable` | WeChat did not open or has no window. With reason `window_not_on_current_space`, the `background` path found no WeChat window on the current Space (it is on another Space, minimized or closed). A full-screen app is its own Space, so no WeChat window can share the Space of a full-screen terminal or editor. On the `offspace` path the reason is `wechat_not_running` (no WeChat process runs), `wechat_process_ambiguous` (more than one WeChat process runs with the WeChat bundle ID) or `window_not_found` (WeChat runs but has no standard window, for example when its main window is closed to the menu bar). | Open WeChat and sign in, then run `reveal` again. For the `background` path, keep a WeChat window open on the Space you work in. If your terminal or editor is full screen, switch to `wechat-bridge ui-automation on --mode offspace`. For `window_not_found`, open the WeChat main window once; it can stay on its own Space. For `wechat_process_ambiguous`, quit the extra WeChat copy. |
| `ui_automation_unverified` | A check failed and the helper stopped before any other input. `reason` names the check: `not_frontmost` (WeChat was not the front app, for example after a switch to another Space), `search_field_not_found` (no search field was found; on the `background` path this is expected with WeChat 4.2, which does not expose its search field to Accessibility), `search_field_not_verified` (the text field is not labeled Search), `search_value_not_set` (the name did not stay in the field), and on the `background` path `search_field_ambiguous` (more than one search field), `search_field_not_empty` (the search field already holds text, which the helper never overwrites; clear it in WeChat), `result_ambiguous` (more than one result has exactly that name) or `no_ax_action` (WeChat offers no Accessibility action to open the match). On the `offspace` path the reason is `chat_list_not_found` (no window holds exactly one list of pressable rows at its side), `main_window_ambiguous` (more than one window looks like the main window), `chat_not_in_recent_list` (no row of the recent-chat list has exactly the name; the helper does not scroll), `row_ambiguous` (two rows have the name, for example two chats with the same name, or another row starts with the name and goes on, as `Alice Smith` does for `Alice`), `open_not_confirmed` (after the one press, no WeChat chat window showed the name within 3 seconds; the helper does not press again) or `press_not_confirmed` (WeChat did not answer the press in time, and no chat window showed the name afterwards). | Click into WeChat once, then retry. With WeChat 4.2 and `search_field_not_found` on the `background` path, retrying does not help: switch to `wechat-bridge ui-automation on --mode offspace`. For `chat_list_not_found`, select the Chats tab in WeChat and run `wechat-bridge ui-automation probe --offspace` to see the window shapes. For `chat_not_in_recent_list` and `row_ambiguous`, open the chat by hand. For `open_not_confirmed` and `press_not_confirmed`, look in WeChat: the chat can be open even when the header did not match; do not run `reveal` again for the same chat before you check. If it repeats on another build, the WeChat build changed its interface; open the conversation by hand. |
| `ui_automation_timeout`, `ui_automation_unavailable`, `ui_automation_failed` | `osascript` ran past 20 seconds, is missing, or failed for another reason. On the `offspace` path: `ui_automation_timeout` means the scan for WeChat windows passed its time limit before the press; `ui_automation_unavailable` with reason `private_api_missing` means this macOS no longer has the private Accessibility function that the path uses; `ui_automation_failed` with reason `press_failed` means WeChat refused the press. | Retry once. Then open the conversation by hand with the details from `list_missing_attachments`. For `private_api_missing`, retrying does not help: use the `focus` path or open the chat by hand, and report your macOS version. |
| `conversation_name_unavailable` | The conversation has no name the helper can search for. | Open it by hand; the reply of `list_missing_attachments` holds its time and excerpt. |
| `ui_automation_unverified` with reason `mode_not_offspace` | `wechat-bridge fetch` ran while the helper is on in the `background` or `focus` mode. `fetch` works only through the `offspace` path. | Run `wechat-bridge ui-automation on --mode offspace`, or open the file in WeChat by hand. |
| `unsupported_kind` | `fetch` ran for an image or another kind. It handles files only. | Open the image in WeChat by hand, or use the CDN option if the person turned it on. |
| `attachment_already_local` | `fetch` ran for an original that is already on this Mac, or the CDN download found a file at the original's mapped path (complete, or not matching, for example while WeChat still writes it). Nothing was pressed and no request was sent. | Read it with `get_attachment`. If it is not available yet, wait and read it again. |
| `ui_element_not_found` | `fetch` opened the chat but did not find what it needs. `reason` is `chat_window_not_found` (no chat window shows the chat name; with `--dry-run`, open the chat in its own window first), `message_list_not_found` (the chat window has no message list), `file_not_in_loaded_messages` (no loaded message shows the file name, for example an older message; the helper does not scroll) or `file_name_unavailable` (the message holds no file name). | Scroll to the message time in the chat window, then click the file's download control by hand. |
| `ui_element_ambiguous` | `fetch` found more than one candidate and pressed nothing in the chat, or `reveal` stopped before any step for one of the two chat name reasons. `reason` is `chat_name_ambiguous` (another contact or chat has the same name as the chat, as display name, remark or nickname; names that differ only in case, spaces or invisible characters count as the same; nothing was read or pressed), `chat_name_unsafe` (the chat name holds a character that can hide or reorder text; nothing was read or pressed), `chat_window_ambiguous`, `message_list_ambiguous`, `file_row_ambiguous` (the file name shows in two rows, or a label starts with the file name and goes on with something other than a line break or tab), `download_control_ambiguous` (the row has two download controls) or `row_too_large` (a message row has more than 200 elements or more than 6 levels below the row, so the helper cannot read all of it and check it). | Download the file in WeChat by hand. For `chat_name_ambiguous` or `chat_name_unsafe`, you can also give the contact a unique remark in WeChat, then run `fetch` or `reveal` again. |
| `download_control_missing` | The file row has no button labeled `Download` or `下载`. The file can be downloaded already, or this WeChat build names the control in another way. Nothing in the chat was pressed. | Run `wechat-bridge ui-automation probe --chat` and report the `controls` counts, not the text. Download the file in WeChat by hand. |
| `download_in_progress` | The file row shows a progress indicator or a cancel or pause control. Nothing in the chat was pressed. | Wait, then call `get_attachment`. |
| `download_timeout` | The helper pressed the download control once, and the file did not arrive within 60 seconds. A large file can take longer. | Look in WeChat. When the download ends, call `get_attachment`. Do not run `fetch` again while WeChat downloads. |
| `sql_write_denied`, `sql_pragma_denied`, `sql_attach_denied`, `sql_temp_object_denied`, `sql_function_denied`, `sql_transaction_denied` | The `sql` statement tries to write, or uses a statement, pragma or function that is not on the read list. | Write one `SELECT`. The read pragmas and functions are in [mcp.md](mcp.md#sql). |
| `sql_too_many_rows`, `sql_result_too_large`, `sql_timeout` | The `sql` call passed 200 rows, 8 MiB or 5 seconds. The budget covers every database of one call. | Add `LIMIT`, select fewer columns, or narrow the `WHERE` clause. |
| `sql_text_encoding_invalid` | A text value in the `sql` result is not valid UTF-8. | Select `CAST(column AS BLOB)` and pass `raw: true` to get the value as hex. |
| `cdn_download_disabled` | `download_from_cdn` or `cdn-download` ran while the experimental CDN download is off. This is the default. The tool is listed only when the option was on at server start, so after `enable-cdn-download` the person must restart `serve`. | Ask the person. Only they can turn it on, in a terminal, with `wechat-bridge enable-cdn-download`. DANGER: it was never tested on a real account and may put the account at risk. See [mcp.md](mcp.md#experimental-cdn-download). |
| `cdn_enable_requires_terminal`, `cdn_enable_cancelled` | `enable-cdn-download` ran without a terminal, or the typed line was not the exact phrase. The option stays off. | The person runs the command in Terminal and types the phrase exactly, only if they accept the risks. |
| `cdn_fields_missing` | The message XML has no absolute download URL or no usable AES key. Desktop messages may hold only a file id, and the bridge never builds a URL from it. | Open the item in WeChat to download it, or use `reveal`. Do not retry. |
| `cdn_url_refused` | The URL or a DNS answer failed a guard: not `https`, a host outside `cdn.weixin.qq.com`, an IP address, a user name, a port other than 443, or a private or local address. | Stop and report the code. Do not retry and do not change the message. |
| `cdn_request_failed`, `cdn_too_large`, `cdn_decrypt_failed` | The request failed, timed out or was redirected; the body passed the size cap; or the decrypt or the size or MD5 check failed. Nothing was written. | Stop and report the code. Do not retry in a loop. Open the item in WeChat instead. |
| `cdn_output_exists`, `cdn_output_refused`, `cdn_write_failed` | A file for this attachment already exists in the folder, the folder is a symlink or missing, or the write failed. | Use the file that exists, or delete it and try again. With `--output`, name an existing real folder. |
| `internal_error` | An unexpected failure. The bridge hides the cause so no private path or text leaks. | Run `doctor` and the `status` tool, then retry once. Report it with the command you ran, and no message content. |
| Every `wechat_bridge` tool returns `invalid_private_state` with `"next_action": "run_discover"` | Setup is incomplete: `serve` started without `config.json`. | Finish setup from `discover` on. The tools work on the next call. |
| The assistant lists no `wechat_bridge` tools | The client has not loaded the server, or the path moved. | Run `claude mcp list` or `codex mcp list`, check the path to `.venv/bin/wechat-bridge`, and start a new session. |

## Send errors

These codes come from `send_message`, `send-message` and `send-unblock`.
Sending is on by default, and a `send_message` call that passes the checks
sends without asking anyone. The full list is in
[mcp.md](mcp.md#send-codes). The bridge never retries a send. Do not resend
after an error or an `unconfirmed` reply until you have checked the chat in
WeChat.

| You see | What it means | Safe next step |
| --- | --- | --- |
| `"state": "unconfirmed"` | The bridge clicked Send but could not see the new message. The message may have gone out. The chat is now blocked. | Check the chat in WeChat. Then run `wechat-bridge send-unblock --conversation-id ID` in a terminal and type `unblock`. |
| `refused_conversation_blocked` | An earlier send to this chat is unconfirmed, or a send stopped half way. | As for `unconfirmed`. |
| After an upgrade from 0.3, your assistant lists a `send_message` tool | Sending is on by default in 0.4.0, and nobody is asked before a send. | To turn it off, add `--read-only` after `serve` in the client configuration and start a new session, or run `uv run wechat-bridge disable-send`. See [install.md](install.md#from-v03). |
| `send_disabled` | Sending is off: someone ran `disable-send`, or the switch file `send-enabled.json` cannot be read. `status` shows `send.reason`. | Nothing, if you want the bridge read-only. To send, the person runs `enable-send` in a terminal and types the phrase. A server that started while sending was off, or with `--read-only`, needs a restart without `--read-only`. |
| `send_cancelled` | From `send_message`: the client cancelled the call or closed its connection before Send was pressed. From `send-message` or `send-unblock`: the person did not type the confirmation word. Nothing was sent. | Do not call again unless the person asks. |
| `send_enable_requires_terminal`, `send_enable_cancelled` | `enable-send` ran without a terminal, or the typed line was not the exact phrase. Sending stays off. | The person runs the command in Terminal and types the phrase exactly, only if they accept the risks. |
| `send_confirmation_unavailable` | `send-message` has no controlling terminal to ask you; a command started by an assistant usually has none. Nothing was sent. | Run the command yourself in a terminal window. |
| `refused_busy` | Another send held the send lock for 30 seconds. | Wait for that send to finish, then ask again. |
| `refused_recipient_ambiguous` | Another contact or chat has the name, or a look-alike of it, as its display name, remark or nickname. A look-alike differs only in case, width, spaces, invisible characters, or letters that look the same (for example Cyrillic or Greek letters that look like Latin ones, small `l` or `1` for capital `I`, capital `I` for capital `L`, or `rn` for `m`). It may be a contact you never chatted with. | Give the chat you want a remark in WeChat that no other contact or chat uses as its display name, remark or nickname, then use that name. A remark on the other contact does not help, because its nickname still counts. |
| `refused_recipient_name_unsafe` | The name holds an invisible or text-reordering character, such as a zero-width space or a bidi control. | Give the contact or group a remark in WeChat with plain characters, then use that name. |
| `refused_chat_list_not_showing` | WeChat does not show its chat list. The bridge never switches tabs for you. | Open the Chats tab in WeChat, then try again. |
| `refused_recipient_mismatch` | `recipient_name`, or the name you typed for `send-message`, differs from the chat's display name and from each remark or nickname that only this chat holds. | Use the exact `display_name` from the same `list_conversations` result as the ID. If more than one chat fits, ask the user which one. |
| `refused_context_mismatch` | `context_message_id` names a message in another chat than `conversation_id`. | Take the ID and the name from the result that holds the message. Do not leave `context_message_id` out to get past the check; if unsure, ask the user. |
| `refused_recipient_not_allowed`, `invalid_send_allowlist` | `send_allowed_conversations` in `config.json` does not hold this chat, or is present but not a list of conversation IDs. The bridge then refuses every send. | Edit `config.json` yourself. Remove the key to allow every chat. |
| `refused_wrong_account` | The running WeChat is signed in to an account other than the configured one. | Sign in to the configured account in WeChat. |
| `refused_no_accessibility` | The app that runs the client has no Accessibility permission. | Turn it on in System Settings > Privacy & Security > Accessibility, then start a new session. |
| `refused_draft_present` | The chat's message box already holds text. | Send or clear that draft in WeChat yourself. |
| `refused_recipient_unverifiable` | The chat has no recent text message that only it holds, so the bridge cannot tell its window from another chat with the same title. This happens when the chat has no message yet, or when its newest 12 messages (notices not counted) are all pictures, files, very short texts or texts that other chats hold too, such as the greeting of a new contact. | Send or receive one text message of at least 4 characters in that chat in WeChat, then ask again. |
| `refused_chat_unverified` | WeChat opened a chat with the right name, but it does not show the recent messages of the chat you named. It can be another chat with the same title, the helper could not scroll the chat to its newest message, or its last text messages are above the part that the window shows. Nothing was sent. | Open the chat you mean in WeChat and scroll to its newest message. Make the WeChat window taller if the chat ends with pictures or files. Make it smaller if it shows more than 40 messages at once. Then ask again. |
| `send_helper_unavailable` | The first send compiles a helper with `/usr/bin/xcrun swiftc`. Apple's command line tools are missing, or the build failed. | Run `xcode-select --install`, then ask again. |
| `throttled`, `duplicate_send` | A rate limit stopped the send. The bridge allows one send every 3 seconds and 30 per hour, and the same text to the same chat once in 10 minutes. | Stop. Ask the user before you send again. |

## Symptoms without an error code

| You see | What it means | Safe next step |
| --- | --- | --- |
| `"sqlcipher_available": false` in `doctor` output, or `sqlcipher_unavailable` from `setup prepare` | The SQLCipher library that the bridge opens is missing: the one `config.json` names or, when that file is gone, the default. `setup prepare` refuses before any key capture. | Run `brew install sqlcipher`, then `doctor` again. In place of Homebrew's sqlcipher, run `uv run python scripts/build_sqlcipher.py` (it needs OpenSSL 3 headers, by default from `brew install openssl@3`). |
| `doctor` says nothing about Apple's command line tools | `doctor` has no field for them, but setup and the first send need them. | Run `xcode-select -p`. If it prints no path, run `xcode-select --install`. |
| A new message is absent | The tools read WeChat's databases at each call. WeChat may not have written the message to disk yet. | Wait a few seconds and call again. |
| A page has fewer items than `limit` and `scan_incomplete` is `true` | The scan stopped near the end of the call budget. | Call again with `next_cursor`. Items are not lost or repeated. |
| `status` shows `legacy_archive_present: true` | The v0.2.0 archive file is still in the state folder. No tool reads it. | Nothing is required. The archive can hold messages that WeChat no longer has, and removal deletes them for good. Keep it if you want that history. To remove it, run `uv run wechat-bridge archive-remove` in a terminal and type `delete`. |
| `recent_messages` returns `call_timeout` before its first page | The call reads the message table of every conversation, and on a large account that can take longer than the call budget. | Retry once with a shorter time window or a `type` filter. If it repeats, report it. |
| `unread_count` and `last_timestamp` are `null` | The page's `diagnostic_codes` holds `session_activity_unavailable` (this build has no such column), or the item's `diagnostic_codes` holds `session_activity_invalid` (WeChat stored a value that is not plausible). A group without a session row also has no values. | Nothing to fix. The bridge does not guess these values. |
| Search returns no results | Matching is a literal substring, after Unicode normalization and case folding. It is not fuzzy or semantic. The query is at most 256 characters. A page with `search_source: "message_scan"` and `scan_incomplete: true` can be empty before the scan reaches a match. | Keep calling while `next_cursor` is not null. Try a shorter word. Check the filters (`conversation_id`, `start`, `end`, `type`). Check `coverage` and `text_index_status` in the `status` tool. |
| A message you saw on your phone is absent | Messages that never synced to this Mac do not exist locally. `complete_phone_history` is always `false`. | Nothing to fix. The bridge reports what the Mac holds. |
| An image arrives as a labeled thumbnail or source bytes | The original is WXGF with no decoder installed, WXGF with an alpha layer or more than one picture, another animated or HEVC image, or not downloaded to this Mac. The bridge never swaps a thumbnail in for an original. | Read `availability` and `diagnostic_code` on the attachment. See [compatibility.md](compatibility.md). |
| A system notice or pat has `type` `unsupported` and `text` `null` | The bridge reads plain notices, recall notices, group notice templates and pats. Other notice kinds, a template with a missing or repeated name, and notice or pat text with markup stay unsupported, so raw XML never reaches the client. `diagnostic_codes` names the case. | Read the notice in WeChat. See [Message types](mcp.md#message-types). |
| WeChat updated and nothing works | The new build may have changed its schema. | Run `doctor` and the `status` tool. An unlisted build with an unchanged schema keeps working provisionally. If `status` reports `source_error` `unsupported_build`, wait for a project update. |

## What not to do

- Do not delete `keys.json` or `identity.json` to "reset". Deleting
  `identity.json` changes every stable ID and invalidates every cursor. To
  delete the v0.2.0 archive, use `archive-remove`.
- Do not quit WeChat by process name, use `sudo`, or re-sign the installed app.
- Do not paste keys, `config.json`, or message content into an issue. See
  [SECURITY.md](../.github/SECURITY.md).
