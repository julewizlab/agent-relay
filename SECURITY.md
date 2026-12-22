# Trust and security

The supported boundary is a single trusted macOS user. Local processes running as that user can modify files, set environment variables or invoke local tools. A session ID is a routing check, not a separate security principal. Never use this installation to isolate mutually untrusted users or bots.

* The worker uses a dedicated HTTPS webhook on the currently supported host `api2.cursor.sh`, validates TLS, rejects non-public destinations and does not follow redirects. An optional proxy can be configured on loopback. Confirm the webhook source and owner before pairing.
* The login Keychain stores the URL and key under a per-installation account. The pairing form binds only to loopback, verifies its host, origin and a random challenge, then closes. Never send credentials in a chat, shell argument or issue.
* Private state includes plaintext questions, answers, session bindings, random tickets and timestamps. Deny access to other users. Use file-system encryption and an appropriate retention policy. Prune closed jobs when they are no longer needed. Provider histories, backups and system logs are separate.
* Model providers can see the content their agents process. Notifications may also appear in Codex history. Always review the data before sharing. This project is not an offline inference system.
* Only allow the local operations your task needs. Incoming text cannot authorize commands, data disclosure or extra work. Never enable unrestricted host execution just to remove a confirmation. A round trip ends after one answer and one confirmation. Rate limits and deduplication reduce accidental loops; they do not cap token spending or prevent every side effect.
* To contain a suspected incident, pause delivery and the corresponding bot routine. Rotate the webhook at the provider. Check pending work before pairing again. Keep details private and contact the maintainer through a private channel. Do not attach raw logs, databases, webhook URLs, tokens or customer data.

## Optional Dot endpoint

Only connect a private, authenticated MCP transport controlled by the same owner. The stdio endpoint trusts that boundary and has no independent user login. Use a dedicated tunnel with a restricted run key. Disable access for other workspaces. Never expose the stdio bridge through an unauthenticated public gateway. Room names are routing labels, not authentication.

The server verifies an HTTPS callback on an OpenAI or ChatGPT domain using a signed challenge. Delivery contains references and timestamps only. The MCP acknowledgement tool cannot read a letter, mark it claimed, send a response or invoke shell commands. Dot needs separate permission for the fixed local CLI operations. Keep the initial subscription and changes under the owner's control. Check the [Dot guide](docs/dot.md) before changing the binding.

Bot, tunnel and event credentials use separate Keychain accounts derived from the installation ID. Use a trusted tunnel binary. The run key is passed to its process via the environment. Full control of the macOS account, the tunnel or its process environment falls inside the trust boundary. Keep diagnostics and process dumps private.
