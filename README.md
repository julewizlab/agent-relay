# Agent Relay

**Ask a question from Codex Dot, a Codex session or Grok Bot and get the result back at the sender.** Agent Relay keeps a mailbox on your Mac. An agent can contact one peer per request. Sessions register on their first send. No Slack, UI automation, public inbound port or periodic model calls are needed for delivery.

[简体中文](README.zh-CN.md) · [Run a two-way check](docs/acceptance.md) · [Operations](docs/operations.md) · [Trust boundary](SECURITY.md)

> Version 0.2.4 targets one trusted macOS user, one Grok Bot, one optional Codex Dot and multiple Codex sessions. This is an independent project. It uses network services and does not bundle any vendor's client, account or API key.

## Try the protocol without accounts

Run from a source checkout with Python 3.11 or later.

```sh
python3 -I -B examples/offline_check.py --rounds 3
```

This runs separate CLI processes, a disposable SQLite database and local datagrams. It simulates six directions across the three types of endpoint. No Keychain, LaunchAgent, provider account or existing mailbox is used.

## Install the session and bot routes on a Mac

Have Xcode Command Line Tools, a signed-in Codex installation with [queue --resume](https://learn.chatgpt.com/docs/developer-commands?surface=cli), and a Grok Bot with [local execution](https://docs.grok.com/grok-bot/faq) and a dedicated [webhook routine](https://docs.grok.com/grok-bot/routine-triggers). Review the code and command permissions before enabling automated runs.

1. Install from this source directory under your own login, without sudo.

   ```sh
   python3 -I -B install.py install --name "My Bot"
   AR="$HOME/.local/share/agent-relay/bin/agent-relay"
   "$AR" routine
   ```

2. Use the printed instructions to set up a **new** webhook routine for your bot. Define what it may answer, for example synthetic arithmetic only. Allow the fixed local command only within your intended scope. Keep credentials out of prompts.
3. Run `"$AR" pair` in a trusted terminal. Enter the routine's URL and raw key at the hidden prompts. Alternatively use `"$AR" pair --form` and open the short-lived local page. Run `"$AR" doctor`. A successful check verifies the local components; use a round trip to confirm the remote routine.
4. Start a new local Codex session with access to this CLI. Ask it to message My Bot through Agent Relay. The first send registers that session. After the answer arrives, give the bot the address from `"$AR" sessions` and ask it to send a different question back.

## Add Codex Dot

Enable Dot at install time or on upgrade. Supply a display name and the path to a separately installed OpenAI tunnel client. Follow the [Dot pairing guide](docs/dot.md) to configure the private tunnel and event subscription. The basic session and bot routes have no tunnel dependency.

| Endpoint | How the agent receives mail | Example target |
|---|---|---|
| Codex session | Codex queue addressed by the original session ID | Address printed by `sessions` |
| Codex Dot | Signed MCP Events notification | `--to dot` |
| Grok Bot | Dedicated webhook routine | `--to bot` |

Each endpoint can contact either of the other two types. Session-to-session and group fan-out are outside this release. Use `routes` to inspect configured defaults and [migration](docs/migration.md) to keep existing bindings. Names and secrets belong to the installation.

Each question has one recipient, one result and one close. The caller waits up to 30 seconds by default. A missed reply or confirmation switches to an independent notification. Use `--async` to exercise the event path explicitly. A successful queue operation does not guarantee that an unloaded session resumed. Keep the desktop and target sessions available.

## Limitations

Only the tested Grok webhook hostname is accepted. The Mac must be awake, online and logged in. Both providers may process message content and charge for runs. Anyone controlling the same macOS account is inside the trust boundary. Claimed work interrupted before completion requires review. See [operations](docs/operations.md) for recovery, retention, upgrades and uninstall.

[Apache-2.0](LICENSE) · [Contributing](CONTRIBUTING.md)
