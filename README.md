# Wechat-MCP

Wechat-MCP is an MCP (Model Context Protocol) server that lets Claude Code or
Codex search the WeChat history on your Mac and send text messages from your
account. Ask "find the message where Anna sent the invoice", and your
assistant reads your chats and files where WeChat keeps them, at the moment
you ask.

> [!IMPORTANT]
> - **Mac only.** Apple silicon, tested on macOS 27. A new setup needs WeChat
>   4.1.15 (builds 270102 and 270135) and one WeChat account folder on the Mac user.
>   [Compatibility](docs/compatibility.md#version-rules) covers other builds.
> - **It can send text messages, and nobody is asked first.** Sending is on
>   by default. When your assistant calls the send tool and the checks pass,
>   the message goes out from your account. See [Sending](#sending) to limit
>   it to a few chats or turn it off. A WeChat-opening helper, raw SQL and an
>   untested CDN download are separate switches, all off. With them off, the
>   bridge itself opens no network connection; a message it sends goes out
>   through WeChat.
> - **Your assistant's model sees what it reads.** Messages the tools return go
>   to the AI provider behind your client.
> - **Setup runs a re-signed copy of WeChat under a debugger** to read the
>   database keys. That may conflict with WeChat's terms of service, and
>   Tencent could restrict the account. Read [Privacy and risk](docs/privacy.md)
>   before setup.

Status: experimental. v0.4.0 as released is verified on synthetic data; on a
real account, its account check passed and it opened a chat.
One earlier v0.4.0 build had a short read-only run of the read tools on a
real account.
Sending was tested with synthetic databases and a simulated WeChat window. No
message has been sent to a real WeChat account: of the helper program that
works the WeChat window, only the steps that read the window and open a chat
ran against a real WeChat.
[Test status](docs/compatibility.md#test-status) gives the details.

## What you can ask

- "Search my WeChat for messages that mention the word invoice."
- "List my group chats and show the five with the newest messages."
- "Find the PDF files people sent me in the last month."
- "Show ten messages before and after that one."
- "Send 'I'll be ten minutes late' to the chat named Fictional group."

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
[Option B](docs/install.md#option-b-do-it-yourself).

Key capture happens once. Afterwards the bridge reads WeChat's own files at
each call, so new messages show up with no import step.

## Connect

Register the server from your work folder with the command for your client in
[Connect](docs/install.md#connect). For Claude Code, use `--scope local`, so
that only sessions in that folder can read your chats. Claude Desktop and
other clients are not tested.

Start a new session and ask it to call the `wechat_bridge` `status` tool. The
result should show `"ready_for_local_queries": true`. If it does not, see
[Troubleshooting](docs/troubleshooting.md).

## Sending

Sending is on by default, and the bridge asks nobody before a send. Your
assistant decides when to call the send tool, and a call that passes the
checks sends at once.

- Messages go out from your WeChat account, and recipients see them as
  written by you.
- The bridge checks that the chat exists, that the name your assistant gives
  matches it, and that no other chat or contact has a look-alike name. It
  never sees what you asked for. If your assistant picks another real chat
  and gives that chat's own ID and name, the message goes there.
- Text in your messages, Moments or files can try to steer your assistant
  into a send.
- Without a send allowlist, your assistant can send to any chat. The
  allowlist in `config.json` is the only setting that limits which chats a
  send may name; [Allowlist](docs/mcp.md#allowlist) shows how to set it.
- The WeChat terms of use forbid unauthorized third-party tools. Tencent may
  limit, log out or ban the account.

After an upgrade from 0.3, an existing client configuration that runs
`serve` gets the send tool with no further step. Read-only mode and the
allowlist are the two controls you have. If you do not want an assistant to
send on its own, set an allowlist with the chats you accept, or keep the
bridge read-only: add `--read-only` after `serve` in your client
configuration, or run `uv run wechat-bridge disable-send`. Details, limits
and error codes: [Sending messages](docs/mcp.md#sending-messages).

## Release channels

| Channel | Where | Sending |
| --- | --- | --- |
| Stable | `main` and the `v0.4.x` tags; v0.4.0 is the current release | On by default; nobody is asked before a send |
| Legacy | Branch `legacy/v0.3.2`, tag and release `v0.3.2` | Off by default; turning it on needs `enable-send` and `serve --enable-send` |

Stable is the maintained channel. The name says where fixes go, not how much
was tested; [Test status](docs/compatibility.md#test-status) has that. The
legacy channel gets no further changes. You choose a channel with the tag in
the install command, `v0.4.0` or `v0.3.2`. To keep 0.4.0 read-only, use
`serve --read-only` or `disable-send`.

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
| [Install and connect](docs/install.md) | install, connect a client, choose a release channel, update, upgrade from v0.2 or v0.3 |
| [Key setup](docs/setup.md) | know what key capture does, or recover from a failed run |
| [Features](docs/features.md) | turn sending off or on, or turn on the helper, `sql`, WXGF decoding or the CDN download |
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
