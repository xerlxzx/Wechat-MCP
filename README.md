# Wechat-MCP

Wechat-MCP is an MCP (Model Context Protocol) server that lets Claude Code or
Codex search the WeChat history on your Mac.
Ask "find the message where Anna sent the invoice", and your assistant reads
your chats and files where WeChat keeps them, at the moment you ask.

> [!IMPORTANT]
> - **Mac only.** Apple silicon, tested on macOS 27. A new setup needs WeChat
>   4.1.15 (builds 270102 and 270135) and one WeChat account folder on the Mac user.
>   [Compatibility](docs/compatibility.md#version-rules) covers other builds.
> - **Reads by default.** It does not post to your account or talk to a cloud
>   service. Sending, a WeChat-opening helper, raw SQL and an untested CDN
>   download are separate switches, all off.
> - **Your assistant's model sees what it reads.** Messages the tools return go
>   to the AI provider behind your client.
> - **Setup runs a re-signed copy of WeChat under a debugger** to read the
>   database keys. That may conflict with WeChat's terms of service, and
>   Tencent could restrict the account. Read [Privacy and risk](docs/privacy.md)
>   before setup.

Status: experimental. Live reading was run read-only on a real account for a
v0.4.0 release candidate. This release is verified on synthetic data only.
[Test status](docs/compatibility.md#test-status) gives the details.

## What you can ask

- "Search my WeChat for messages that mention the word invoice."
- "List my group chats and show the five with the newest messages."
- "Find the PDF files people sent me in the last month."
- "Show ten messages before and after that one."

## Requirements

- A Mac with Apple silicon and WeChat for Mac, signed in. A new setup needs
  WeChat 4.1.15
- Claude Code or Codex
- [Homebrew](https://brew.sh), git, [uv](https://docs.astral.sh/uv/) and
  SQLCipher (`brew install uv sqlcipher`)
- Apple's command line tools (`xcode-select --install`)
- Your phone, in case WeChat asks you to confirm the sign-in

[Install and connect](docs/install.md#before-you-start) has a check command
for each one.

## Install

The easiest way is to let your agent do it. Open Claude Code or Codex in the
folder where you want to use the bridge, and paste the prompt from
[Option A in the install guide](docs/install.md#option-a-let-your-agent-do-it).
The prompt tells the agent to check your Mac, ask before it installs
anything, and ask again before key capture. The bridge does not enforce these
stops, so watch the agent.

To type the commands yourself, follow
[Option B](docs/install.md#option-b-do-it-yourself). The short form:

```sh
git clone --branch v0.4.0 https://github.com/xerlxzx/Wechat-MCP.git ~/Wechat-MCP
cd ~/Wechat-MCP
brew install sqlcipher && uv sync --locked
uv run wechat-bridge doctor
uv run wechat-bridge discover
uv run wechat-bridge setup prepare                  # read the risks first
uv run wechat-bridge setup run --plan-id PLAN_ID    # quit WeChat first
```

Key capture happens once. Afterwards the bridge reads WeChat's own files at
each call, so new messages show up with no import step.

## Connect

From your work folder, register the server with Claude Code:

```sh
claude mcp add --scope local wechat_bridge -- "$HOME/Wechat-MCP/.venv/bin/wechat-bridge" \
  --state-dir "$HOME/Library/Application Support/WechatBridge" serve
```

`--scope local` keeps your chats visible to sessions in that folder only. Codex
and other clients are in [Connect](docs/install.md#connect). Claude Desktop is
not tested.

Start a new session and ask it to call the `wechat_bridge` `status` tool. The
result should show `"ready_for_local_queries": true`. If it does not, see
[Troubleshooting](docs/troubleshooting.md).

## Privacy in short

- Everything runs on your Mac. The server opens no network port.
- Keys live in the private folder, `~/Library/Application Support/WechatBridge`.
  Anyone who can read it can read your chats, so keep FileVault on and exclude
  it from backups.
- Message text can contain instructions aimed at your assistant. The tools
  label retrieved content as data, but what the assistant does is up to you.
- Your chats hold other people's messages. Use the tool on your own history.

[Privacy and risk](docs/privacy.md) has the full account, including copies
that Claude Code keeps and a known limit on leftover key copies.

## Documentation

| Page | Read it when you want to |
| --- | --- |
| [Install and connect](docs/install.md) | install, connect a client, update, upgrade from v0.2 or v0.3 |
| [Key setup](docs/setup.md) | know what key capture does, or recover from a failed run |
| [Optional features](docs/features.md) | turn on sending, the helper, `sql`, WXGF decoding or the CDN download |
| [Privacy and risk](docs/privacy.md) | know what is read, stored and sent, and what can go wrong |
| [Compatibility](docs/compatibility.md) | check your WeChat build and what works on it |
| [Troubleshooting](docs/troubleshooting.md) | look up an error code or a `next_action` |
| [Uninstall](docs/uninstall.md) | remove the bridge and its private folder |
| [Commands](docs/cli.md) and [MCP tools](docs/mcp.md) | look up a command, a tool, its arguments and limits |
| [All docs](docs/README.md) | see architecture, data flow, glossary and security notes |

Security reports: [SECURITY.md](.github/SECURITY.md). Contributing:
[CONTRIBUTING.md](.github/CONTRIBUTING.md). Changes:
[CHANGELOG.md](.github/CHANGELOG.md).

## License and credits

MIT ([LICENSE](LICENSE)). Third-party licenses are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Wechat-MCP is an
independent project. Tencent did not make it and does not endorse it, and
"WeChat" is a Tencent trademark. Use it on your own account and follow the
laws and terms that apply to you.

Thanks to [@ethanyzhang](https://github.com/ethanyzhang), whose
[fork](https://github.com/ethanyzhang/Wechat-MCP) reported results on WeChat
4.2.0 and 4.2.1. Version 0.3.0 adapts code from that fork under the MIT
license; [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists the files.
