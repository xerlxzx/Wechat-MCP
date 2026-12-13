# Documentation index

Each fact has one home page. Link to that page instead of restating the fact.
Start with the first question you have and read down.

| Page | Question it answers |
| --- | --- |
| [install.md](install.md) | How do I install the bridge and connect it to my assistant? |
| [setup.md](setup.md) | How do I capture my database keys, once? |
| [features.md](features.md) | How do I turn sending off, or turn the optional features on? |
| [privacy.md](privacy.md) | What does the bridge read, what leaves my Mac, and what risks do I accept? |
| [compatibility.md](compatibility.md) | Which WeChat builds work, and what can the bridge do today? |
| [troubleshooting.md](troubleshooting.md) | What does this error code or `next_action` word mean, and what do I do? |
| [uninstall.md](uninstall.md) | How do I remove the bridge and its private folder? |
| [cli.md](cli.md) | Which commands does `wechat-bridge` have, and what do they take? |
| [mcp.md](mcp.md) | Which MCP tools does the server list, with what arguments, limits and errors? |
| [glossary.md](glossary.md) | What does this term mean? |
| [architecture.md](architecture.md) | How are the packages, runtime state and key contracts laid out? |
| [data-flow.md](data-flow.md) | How does one message travel from the encrypted source to an MCP reply? |
| [security-review.md](security-review.md) | What did the v0.1.1 security review find? A historical report, kept for the record. |

## Project files outside `docs/`

| File | Question it answers |
| --- | --- |
| [../.github/SECURITY.md](../.github/SECURITY.md) | How do I report a vulnerability, and what is the current security policy? |
| [../.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md) | How do I set up a development copy, run the tests and send a change? |
| [../.github/CHANGELOG.md](../.github/CHANGELOG.md) | What changed in each release? |
| [../.github/CODE_OF_CONDUCT.md](../.github/CODE_OF_CONDUCT.md) | What standards apply to the community? |
| [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) | Which licenses cover adapted source and dependencies? |

New here? Read [../README.md](../README.md), then [install.md](install.md).

## Maintenance rules

- A change that alters behavior, a command, a limit, a tool contract, a
  dependency or the package layout updates the page that owns it in the same
  commit.
- Every number or claim must be verifiable from code or tests. Date
  observations that a reader cannot re-run from the repository.
- Keep private material (keys, identifiers, message content, account paths,
  hashes of private files) out of every tracked document.
- Correct or remove stale statements instead of appending contradicting ones.
