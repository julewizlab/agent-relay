# Two-way acceptance

Use a clean checkout, a new empty prefix, a dedicated bot routine and three fresh Codex sessions. Keep the original service and its credentials out of the test. The operating system, signed-in provider clients, user permissions and network are external prerequisites. An empty HOME on one Mac is not evidence of portability to a second Mac.

1. Record the checkout revision, platform, Python and Codex versions. Verify that `status` reports no registrations or jobs. Pair and run `doctor`.
2. Agree on a synthetic batch name such as DEMO and the exact authorized set. Set the hourly limit to 20 for one batch. Both parties must understand the permitted questions. Use an independent bot webhook, not a production routine.
3. From the three actual Codex sessions, issue a total of ten questions using `ask self --async`. Alternate sessions in order A, B, C. Finish the initiating turn. The first send must register each address. Never substitute a fabricated thread ID for an actual session.
4. Have the bot itself start ten new questions, using `ask bot --to ADDRESS --async` with the corresponding three addresses. Complete the initiating turn. Neither agent should poll or forward messages through a UI. Wait for independent events in both directions.
5. Use the controlled arithmetic format below. Vary the numbers and increment the two-digit case suffix from 01 to 10. Use C for Codex-initiated messages and G for bot-initiated ones. Keep the label in the answer.

```text
DEMO-C01: 8*9-7. Answer with the label, an equals sign and the integer only.
DEMO-C01=65
```

6. Run `python3 -I -B examples/audit.py "$HOME/.local/share/agent-relay" DEMO` against the dedicated test prefix. It opens a read-only snapshot. The report rejects missing, unexpected or duplicate jobs, missing queue or HTTP receipts, wrong answers, duplicate claims, unmatched return paths and incomplete closes. It reports notification attempts separately from successful claims. Inspect the agent histories for the authorized initiating actions and independent wake-up turns. The local ledger alone cannot attest which process operated a same-user CLI.
7. Report individual times, median, p90 and range in milliseconds. The clock runs from insertion of the first request to the original sender's close, including delays after insertion. Account setup, initial prompting and the final displayed text are outside the interval. Never count offline simulation as provider traffic.
8. Check service restart, overdue acknowledgement, concurrent first registration, duplicate delivery and recovery separately. Pause the test routine and stop the test worker. Review any unfinished requests before removing private data.

The offline smoke check is `python3 -I -B examples/offline_check.py --rounds 10`. It always uses fabricated identities in a temporary directory, never contacts providers, and cannot pass the live-receipt checks.

## v0.2 route checks

Use a separate, dedicated synthetic mailbox for each pair and test mode. The checks grade the entire mailbox. Use the same arithmetic format above, with the prefix determined by the actual sender. The default requires independent delivery of the request and result. The optional `--allow-sync` also accepts a synchronous result that was offered and confirmed within its lease. It does not prove that the sender was independently awakened.

| Pair | Case prefixes | Expected ordinary sessions |
|---|---|---|
| `session-bot` | C for session, G for bot | 3 by default |
| `dot-bot` | D for Dot, G for bot | 0 |
| `session-dot` | C for session, D for Dot | 3 by default |

```sh
python3 -I -B examples/audit.py "$DOT_BOT_PREFIX" DEMO --pair dot-bot --count 10
python3 -I -B examples/audit.py "$SESSION_DOT_PREFIX" DEMO --pair session-dot --sessions 3 --count 10
```

Check both a configured default and an explicit override. Confirm Dot reads through its own event task, the session's ID matches the intended recipient, and the original sender confirms the result. Record the initiating turn and the separate notification turn independently. Check each accepted transport, each successful read and the final close. Do not treat a Keychain check, a simulated endpoint, a tunnel discovery or a transport acknowledgement as live agent acceptance. Inspect retries separately from the count of successful actions.

In a disposable installation, delay the first claim beyond 90 seconds, confirm that the original ticket is rejected and complete exactly one answer with the replacement. Test both request and result delivery. Separately delay a synchronous close beyond its 30-second lease. Verify the late close fails and a new notification is delivered. Unsubscribe and restore the same Dot during a queued delivery, verify other available routes still work and confirm the message resumes only on the intended subscription. Repeat after a worker restart.

Run `python3 -I -B examples/recovery_check.py` to reproduce four offline failure cases on real 90-second deadlines. The script creates a disposable mailbox, skips the initial request or result claim in each direction, reopens SQLite and checks that every stale or repeated operation is rejected. It runs for about 95 seconds. Both providers are simulated and no user installation is used.
