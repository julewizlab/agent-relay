# Operations

Install from a reviewed local checkout. Keep the source directory for upgrades and removal. The installer copies the runtime into a separate private prefix. It does not install global dependencies or change your shell configuration.

Use `python3 -I -B install.py move-skill --prefix "$HOME/.local/share/agent-relay" --skill-root "$HOME/.codex/skills"` to promote a staged skill to your normal skills directory on the same volume. The destination must be free. Use the staging directory again to roll back.

## Locations and isolation

| Option | Default or purpose |
|---|---|
| `--prefix` | A new directory at `~/.local/share/agent-relay` |
| `--dot-name` | Optional display name. Enables the [Dot adapter](dot.md) on install or upgrade |
| `--tunnel-client` | Optional path for a managed private Dot tunnel |
| `--room` | A random namespace. Choose a unique lowercase name for each routine. |
| `--name` | Display name used by the generated Codex skill |
| `--skill-root` | Skills directory under CODEX_HOME, normally `~/.codex/skills` |
| `--codex` | CLI executable. The installer checks queue flags before installation. |
| `--codex-home` | Existing Codex account directory for the worker when using a custom environment |
| `--proxy-port` | Optional HTTP CONNECT proxy on 127.0.0.1. Omit for direct TLS. |
| `--hourly-limit` | Limit new questions per installation in a rolling hour. Default 120, maximum 500. |
| `--no-start` | Install files without loading the service now |

Each installation has a separate launchd label, Keychain account, skill directory, SQLite file and socket directory. The plist goes under the installing user's `~/Library/LaunchAgents`. Do not move the prefix, copy a live mailbox, reassign sessions or reuse a webhook across instances. Keep the installed Python executable available. If replacing Python, run upgrade from a supported interpreter.

## Command reference

Use `AR="$HOME/.local/share/agent-relay/bin/agent-relay"` or the path printed by setup. Commands output JSON except for the printed instructions, MCP stdio protocol and interactive setup. Text enters through stdin. Use a quoted heredoc with a delimiter absent from the body. Read and reply only within the authorized task.

| Command after `"$AR"` | Meaning |
|---|---|
| `routine`, `pair`, `pair --form` | Print the bot instructions or configure its dedicated webhook |
| `dot-routine`, `pair-tunnel [--form]` | Print Dot instructions or configure the dedicated tunnel |
| `dot-runtime plain`, `dot-runtime uuid8` | Use the default identity guard or reserve canonical UUIDv8 for a verified Dot environment. Check session formats first. |
| `retry-unclaimed JOB` | Request a fresh ticket after an unclaimed review, within the original delivery budget |
| `mcp` | Run private MCP Events over stdio for a trusted tunnel client |
| `routes`, `set-default ROLE TARGET` | Inspect local names and addresses or set a recipient for new requests. Use `none` to require explicit addressing. |
| `import-sessions SOURCE [--apply]` | [Preview or import session bindings](migration.md) from a drained local mailbox |
| `doctor`, `status` | Check local readiness or print counts without bodies |
| `sessions` | List enabled and disabled addresses, excluding the underlying thread IDs |
| `ask self` | Register this Codex session atomically on first send, then address the configured default (initially the bot) |
| `ask bot [--to ADDRESS]` | Address a registered session or Dot. A fresh installation requires a target until a default is set. |
| `ask dot [--to ADDRESS]` | Send to the bot or an enabled session. Initially defaults to the bot. |
| `read ROLE T` | Claim the current notification once. ROLE is self, bot or dot. |
| `reply ROLE T` | Reply exactly once to a claimed request through stdin |
| `close ROLE T` | Confirm a claimed or synchronously offered result |
| `history [--job ID]` | Show milestone timestamps in Unix milliseconds, no tickets or bodies |
| `pause`, `resume` | Suspend new requests and processing or continue them |
| `disable`, `enable` | Change registration in the original thread. Finish pending jobs first. |
| `start`, `stop`, `restart` | Manage this user's LaunchAgent instance |
| `prune --older-than-days 30` | Remove completed jobs, bodies and events older than the cutoff |

Use `ask ... --async` to return immediately or `--wait N` for 0 to 30 seconds. The default is 30. A synchronous result has a separate 30-second lease. Check the answer and close with the returned ticket. After expiry wait for a new notification. Sessions cannot claim each other's tickets through the CLI. A duplicate pending question with the same endpoints and text reuses its original job. A new request after close counts as a new job.

## Delivery and failures

SQLite commits happen before wake-up. The worker sends the bot a room, a ticket and a message kind. Dot receives those fields inside a signed event envelope with an event ID, name and timestamp. A Codex notification queues a fixed command template and a ticket for the original thread. A notification is a hint to read the private mailbox. An HTTP 200 or a queue receipt alone does not prove that a peer ran.

* A missing notification acknowledgement causes bounded retries with the same ticket. A 4xx rejection other than 408, 425 or 429 enters review. A 429 may signal a provider rate limit.
* An accepted but unclaimed message can receive two fresh tickets after 90 and 180 seconds. The next 300-second timeout requires review. There are at most eight delivery attempts per letter and a one-day automatic delivery window.
* Once claimed, work is never assigned again automatically. If a process stops after claiming, check the owning agent's progress before taking further action. External side effects need their own idempotency. Never replay a payment, publication or message based on a timeout.
* A resume warning can leave an unloaded session queued until the client is available. Check `status`, bring that session back into the desktop app, then inspect `history`. Pausing cannot recall an event already accepted by a provider.
* An unavailable login Keychain, missing bot execution permission, sleeping Mac or inaccessible CLI can interrupt a job. Fix the dependency before attempting new work. For a letter in `review` with reason `unclaimed`, fix the receiver and run `retry-unclaimed JOB` manually to rotate the ticket for that letter only. The command preserves the original job, attempt budget, age and last timeout. Claimed work cannot be replayed this way.

## Upgrade and removal

Use the original HOME, prefix, and a reviewed release. For the default location run one of these commands in the checkout.

```sh
python3 -I -B install.py upgrade
python3 -I -B install.py uninstall
```

Upgrade preserves room, bot name, skill path, mailbox and Keychain identity. A changed Keychain helper requires fresh pairing in a new installation. Normal uninstall stops the service and removes the CLI, skill and plist. Private state and the Keychain helper stay available for a later upgrade. To also remove this installation's private data and Keychain items, finish all jobs and explicitly choose `python3 -I -B install.py uninstall --purge`. Add the original `--prefix PATH` when using a custom installation. Unsubscribe the Dot task before removal. Pause or delete the dedicated routine in Grok Bot separately. No other routine should be changed.
