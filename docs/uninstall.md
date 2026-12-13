# Uninstall

Removing Wechat-MCP takes four steps: unregister the server, clear the Time
Machine exclusion, delete the private folder, and confirm that nothing
remains. Delete the project folder and any backup copies as well.
Removing the bridge does not change WeChat or its data. See
[What stays](#what-stays) for what the bridge did to WeChat while it ran.

Paths below use `<state-dir>` for the private folder. The default is
`~/Library/Application Support/WechatBridge`. If you set `--state-dir` or
`WECHAT_BRIDGE_STATE_DIR`, use that path instead.

## Delete only the old archive

To keep using the bridge and delete only the copy of your history that v0.2.0
kept, close every client session that runs the old server, then run this in a
terminal and type `delete` when it asks:

```sh
uv run wechat-bridge archive-remove
```

It deletes `archive.sqlite3`, its `-wal`, `-shm` and `-journal` files and the
two archive lock files, and nothing else. Do not delete `identity.json` or
`inventory.json` by hand: together they produce every message, contact,
conversation and attachment ID. Without them every ID changes, and a return to
v0.2.0 would also build new IDs.

## 1. Remove the MCP registration

Close any client session that uses the server. Each client starts its own
`serve` process.

Claude Code:

```sh
claude mcp remove wechat_bridge
```

Without `--scope`, Claude Code removes the server from whichever scope holds
it. The README registers it with `--scope local`, which Claude Code keeps per
folder, so run the command from the folder where you added it or pass
`--scope local|user|project`. Confirm with `claude mcp list`.

Codex:

```sh
codex mcp remove wechat_bridge
codex mcp list
```

[install.md](install.md#connect) shows `codex mcp add` and `codex mcp list`. `remove` is the matching
subcommand of the same CLI.

If you registered a client by hand with a JSON definition, delete the
`wechat_bridge` entry from that client's configuration file.

## 2. Clear the Time Machine exclusion

Skip this step if you never excluded the private folder from backups.
Otherwise macOS stored the exclusion against that path. Remove it with:

```sh
tmutil removeexclusion "<state-dir>"
```

Run it before step 3. The command can fail once the folder no longer
exists. A stale exclusion is harmless, so skip it in that case.

Backups made before you added the exclusion may still hold the keys and the
v0.2.0 archive. APFS local snapshots can hold them too. Delete those copies
in Time Machine if you want the history gone from your backups too.

## 3. Delete the state directory

The directory holds your keys and the identity secret. If you used v0.2.0 and
did not run `archive-remove`, it also holds a searchable copy of your history.
Deleting it is the step that removes your data.

```sh
rm -r "<state-dir>"
```

| Path | Contents |
| --- | --- |
| `keys.json` | Verified database keys |
| `master_secrets.json` | Master secret that derives database keys, if a capture saved one |
| `identity.json` | Identity secret |
| `archive.sqlite3` (and `-wal`, `-shm`) | The v0.2.0 archive and search index, if still present |
| `config.json`, `inventory.json`, `adapter-schemas.json` | Account selection and database inventory |
| `image-material.json` | Optional image-key candidates, if you created it |
| `ui-automation.json` | On or off switch and mode of the optional `reveal` helper |
| `setup/` | Setup plans, journals and capture logs |
| `proofs/` | Private proof evidence, if you ran `prove` |
| `.lock`, `.setup.lock` | Lock files |
| `.archive-import.lock`, `.archive-watcher.lock` | Lock files from v0.2.0, if still present |

[architecture.md](architecture.md#runtime-state) lists the full layout.

### Leftovers inside the state directory

Deleting the directory removes all of these. Read this list only if you keep
the directory and clean it up by hand.

- **`setup/<plan-id>/WeChat.disabled`.** The ad-hoc-signed copy of WeChat that
  versions before 0.3.0 kept after capture. It is a full app bundle, so it
  takes real disk space. Current versions delete it during recovery. Run
  `setup recover --plan-id <plan-id>` to delete an old one, or delete it by
  hand after that plan reports `recovered`.
- **`setup/<plan-id>/captured.json`, `captured.new` and `candidates.json`.**
  Raw key copies. Current versions write only `captured.json` and delete all
  three each time recovery runs. Older versions may have left them. Run `setup recover` for that plan, or
  delete them by hand.
- **`decoded/`.** A decoded-image cache that earlier versions wrote. Version
  0.1.1 removed the cache, so the folder is safe to delete.
- **`send/` and `send-helper/`.** The send log, the block list and the
  compiled send helper. These folders exist only if you used sending. The log
  holds times and conversation IDs, never message text.

### Folders outside the state directory

- `~/.local/share/wechat-bridge/sqlcipher-4.19.0` exists only if you ran
  `scripts/build_sqlcipher.py`. Delete `~/.local/share/wechat-bridge`.
  Homebrew's `sqlcipher` lives elsewhere; `brew uninstall sqlcipher` removes it
  if nothing else needs it.
- The project folder, for example `~/Wechat-MCP` with its `.venv`. Delete it
  after step 1, because the registered command pointed into it.
- The optional `heif` extra (`pillow-heif`) lives inside the project's
  `.venv`, so deleting the project folder removes it. If you installed ffmpeg
  only for this project, `brew uninstall ffmpeg` removes it.
- Claude Code saves large tool results and all images under
  `~/.claude/projects/<project>/tool-results/`. Those files can hold message
  text or pictures from the bridge. Delete them if you want that history gone.

### Accessibility permission

If you turned on the `reveal` helper or sending, macOS gave Accessibility
permission to the app that ran it, for example your terminal. Remove that
entry in System Settings > Privacy & Security > Accessibility if no other tool
needs it.

## 4. Confirm nothing remains

```sh
claude mcp list                          # no wechat_bridge entry
codex mcp list                           # no wechat_bridge entry
ls -d "<state-dir>"                      # No such file or directory
pgrep -fl wechat-bridge                  # no output
ls -d ~/.local/share/wechat-bridge       # absent unless you built SQLCipher
```

If `pgrep` prints a process, quit the client that started it. Do not run
`setup`, `kill` or any WeChat command to finish the removal.

## What stays

- WeChat and its data folder. The bridge reads WeChat's databases and never
  changes their content. Opening a database can leave `-wal` and `-shm`
  companion files beside it. The bridge never modified or re-signed
  `/Applications/WeChat.app`.
- Setup's separate copy of WeChat. Key setup ran a signed copy of WeChat under
  a debugger. That copy is a full WeChat client. Like any client, it can
  write to the account folder and sync with WeChat's servers. Current versions
  delete it during recovery.
- Anything that sending sent. If you turned sending on, messages went through
  WeChat itself and stay in the chats.
- Whatever your assistant already received. A model that read messages in an
  earlier session keeps what it saw according to that client's own policy.
- If the keys or identity secret may have leaked, follow
  [SECURITY.md](../.github/SECURITY.md#if-private-material-leaks).
