# ews-gate

One MCP URL for every Wick denizen's Exchange mailbox. Each caller reaches only their own.

Built on [viartemev/outlook-ews-mcp](https://github.com/viartemev/outlook-ews-mcp) (MIT), pinned by commit
in the Dockerfile and used as a library, not forked:

- **Identity:** the caller's bearer token is hashed and matched to one `[[denizen]]` in `gate.toml`.
  The config holds only sha256 hashes, never tokens or passwords.
- **Isolation:** one upstream MCP server object per denizen in one process: their own Exchange client
  and NTLM login, their own concurrency gate, MCP sessions and attachment root. No impersonation role;
  Exchange itself enforces what each login may see. A session id from one denizen 404s for another.
- **Attachments as bytes:** upstream's tools take server-side paths, which a remote caller can't use and
  which would let one denizen attach another's files. Every path argument becomes
  `{filename, content_base64}` (send, reply, forward, drafts, add_attachment), and `get_attachment` returns
  bytes. The gate refuses to start if any tool still takes a path.
- **Lockout guard:** one rejected login closes the gate for that denizen until restart, so a stale password
  costs AD one failed attempt, not one per tool call. Other denizens are unaffected.
- **Cost:** ~80 MiB for the whole gate (measured with 2 denizens), not ~80 MiB per denizen.

- **Trusted front (optional):** behind an identity-aware proxy (Pomerium), the gate takes identity from its signed
  `X-Pomerium-Jwt-Assertion` (ES256, audience + expiry checked against the front's public key in `[front]`) and maps the
  email to a denizen. A present assertion must verify; it never falls back to a token. Direct callers still use tokens.

- **Send allow-list:** a denizen with `send_allow = ["a@b.net", "@b.net"]` can only make mail leave toward those
  addresses or domains. Each tool that puts mail on the wire is checked against the recipients it would really reach:
  send (to/cc/bcc/reply_to/mentions, no send-as), reply (the original's From and Reply-To, plus To/Cc on reply-all),
  forward, send_draft (the draft's recipients), invites, updates and cancellations (attendees), invite responses
  (organizer), forwarding rules, and out-of-office (external replies refused). Drafts may name anyone; nothing leaves
  until send_draft. A new upstream write tool that isn't classified as sending or quiet stops the gate from starting.
  Denizens without `send_allow` (humans) are unrestricted. Each send is logged with its recipient domains.
- **Sender verdict:** `get_email` adds `sender_auth`, Exchange's `X-MS-Exchange-Organization-AuthAs`: `Internal`
  (a mailbox on this server that logged in) or `Anonymous` (from outside; the From line proves nothing).
- **Two doors:** `/mcp` for MCP clients; `/tools` for scripts (`GET /tools`, `POST /tools/<name>` with a JSON
  object, 200 with the result or 422 with `{error, message}`). Same tools, policy, guard and queue behind both.

## Run
    ews-gate token            # prints {"token": ..., "token_sha256": ...}; token to the denizen, hash to gate.toml
    EWS_GATE_CONFIG=/etc/ews-gate/gate.toml ews-gate    # serves /mcp, /tools and /healthz on :8080
    curl -H "Authorization: Bearer $T" -d '{"unread_only": true}' http://gate:8080/tools/list_emails

Config format: see `ews_gate/config.py`. Passwords come from `password_file` (a mounted secret).

## Test
`tests/e2e_client.py` covers: bad/missing token → 401; tool list and bytes-only schema; mailbox info and folders;
attachment round trip through a draft (byte-identical, filename stripped of `../`); a ghost denizen gets
an auth error and none of the real data; a session hijack across tokens → 404.
`tests/task_cases.py` (offline) covers the task tools: specs, policy classification, error mapping without cause cycles, partial updates.
`tests/e2e_tasks.py lichen|heron` (live, dev gate) creates, lists, changes, completes and hard-deletes one task.
`tests/calendar_cases.py` (offline, canned Exchange answers) covers another mailbox's calendar; with `upstream` it runs without
our fix (`ews_gate/shared_calendar.py`), to see whether a new upstream pin still needs it.
`tests/fresh_folder_cases.py` (offline) covers folders made, renamed or deleted outside the gate; `--red` runs it without the re-read.
`tests/policy_cases.py` (offline, fake client) covers the send allow-list on every sending tool and the verdict.
`tests/check_cases.py` (offline) covers `mcp-check`, the second entry point: the same OAuth check as a forwardAuth verifier
for MCP servers with no caller auth of their own (`ews_gate/check.py`).

## Later
Authelia OIDC: accept Authelia-issued access tokens next to static ones, mapping a claim to a denizen,
and serve OAuth protected-resource metadata so claude.ai and mobile clients can sign in.
