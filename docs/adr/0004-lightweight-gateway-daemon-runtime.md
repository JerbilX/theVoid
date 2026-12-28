---
status: accepted
date: 2026-12-22
decision-makers: [JerbilX, Antigravity]
supersedes: []
superseded-by: []
---

# 0004 — Lightweight Gateway Daemon Runtime for Live Slash Commands and Events

## Context and Problem Statement

`theVoid v0.1.0` operates strictly as an on-demand Control Room CLI over Discord REST API v10 (`urllib.request`, `dependencies = []`), maintaining zero persistent connections. Milestone `v0.2.0` introduces live player-facing Slash Commands (`/create`, `/invite`) so roleplayers can provision thematic `[IC]` rooms and grant nominal access without human administrator intervention. Subsequent milestones also require reacting to passive server events that are not initiated by Slash Commands, such as `GUILD_MEMBER_ADD` (`v0.4.0` automatic character room and journal onboarding) and `GUILD_SCHEDULED_EVENT_CREATE` (`v0.6.0` community event announcements).

How should `theVoid` receive and respond to live Discord interactions and future server events while preserving the security invariants of `ADR-0001` (Least-Privilege), the `[IC]`/`[OOC]` privacy guarantees of `ADR-0002`, the secret-handling rules of `ADR-0003`, a minimal dependency footprint, and a clean separation between portable application code and private host infrastructure?

## Decision Drivers

* **Zero inbound network exposure:** Self-hosting on a private Linux/Debian host behind NAT must not require opening inbound ports, managing public TLS certificates, or operating webhook tunnels.
* **Forward compatibility with passive Discord events:** The runtime chosen for `v0.2.0` Slash Commands must also support `v0.4.0` (`GUILD_MEMBER_ADD`) and `v0.6.0` (`GUILD_SCHEDULED_EVENT_CREATE`) without migrating architectures or running two separate processes.
* **Preservation of `stdlib-only` Control Room CLI:** Existing administrative commands (`status`, `init`, `doctor`, `invite-url`, `bot-profile`, `channel`, `access`, `sync`, `mirror-sync`), the new declarative `commands sync`, and the offline `unittest` suite must keep working on bare Python `>=3.11` with `dependencies = []`.
* **Strict compliance with `ADR-0001`, `ADR-0002`, and `ADR-0003`:** Never require `Administrator`, never leak `[OOC]` messages into mirrors or unnecessary runtime memory, never clutter `[IC]` logs with bot command noise, and never expose `DISCORD_BOT_TOKEN` outside `0600` credential files.
* **Portable deployment boundary:** `theVoid` must remain free of private IPs, hostnames, and personal paths; host-specific orchestration belongs exclusively to the infrastructure repository.

## Considered Options

* **Option 1: HTTP Interactions Endpoint (Public Webhook + Ed25519 Verification)**
  * *Pro:* Stateless request/response model; no persistent WebSocket session, heartbeating, or reconnection loop to manage.
  * *Con:* Requires a publicly reachable HTTPS ingress (reverse proxy or tunnel) and Ed25519 cryptographic signature verification (`X-Signature-Ed25519`, pulling in `PyNaCl`/`cryptography`). Crucially, Discord HTTP Interactions Endpoints **only** deliver user interactions and **cannot** deliver passive Gateway events (`GUILD_MEMBER_ADD`, `GUILD_SCHEDULED_EVENT_CREATE`), forcing a second Gateway runtime in `v0.4.0`.
* **Option 2: Lightweight Discord Gateway v10 WebSocket Daemon + Optional `[daemon]` Transport Extra**
  * *Pro:* Outbound-only TLS (`wss://` + `https://`) with zero inbound ports; single unified runtime for `INTERACTION_CREATE` (`v0.2.0`) and future passive Gateway events (`v0.4.0`/`v0.6.0`); reuses 100% of `DiscordClient`, `channels.py`, `permissions.py`, and `config.py`; keeps `project.dependencies = []` for the CLI while isolating RFC 6455 WebSocket framing behind a single zero-transitive-dependency extra (`websockets`).
  * *Con:* Requires maintaining a persistent daemon process with Discord Gateway v10 lifecycle handling (`HELLO`, jittered `HEARTBEAT`, `IDENTIFY`, `RESUME`, close-code classification, and signal draining) and installs one third-party package (`websockets`) in the daemon container/environment.
* **Option 3: Pure `stdlib-only` Gateway v10 Daemon (Custom RFC 6455 Client over `ssl`/`asyncio`)**
  * *Pro:* Preserves `dependencies = []` even for `theVoid daemon`, with zero external packages in any environment.
  * *Con:* Python's standard library lacks a WebSocket client; rolling a custom RFC 6455 layer requires owning HTTP `Upgrade` validation, CSPRNG client frame masking, fragmented continuation frame reassembly, interleaved control frames (`PING`/`PONG`/`CLOSE`), and concurrent TLS socket read/write scheduling—high protocol maintenance risk for no domain differentiation.
* **Option 4: Full Third-Party Discord Framework (`discord.py` / `hikari`)**
  * *Pro:* Batteries-included Gateway, caching, and Slash Command abstractions.
  * *Con:* Heavy transitive dependency tree (`aiohttp`, `yarl`, `multidict`, voice/cache subsystems), duplicates `theVoid`'s audited REST client and channel/overwrite logic, and obscures explicit Least-Privilege bitmask and `[OOC]` non-retention guarantees.

## Decision Outcome

Chosen option: **"Option 2: Lightweight Discord Gateway v10 WebSocket Daemon + Optional `[daemon]` Transport Extra"**, because it avoids public inbound attack surface, serves both `v0.2.0` Slash Commands and `v0.4.0`+ passive events in one minimal process, preserves the `stdlib-only` guarantee for the Control Room CLI and offline test suite, and delegates low-level RFC 6455 framing to a single audited library without adopting a monolithic bot framework.

### 1. Transport and Packaging Strategy (`pyproject.toml`)

* **Core CLI (`dependencies = []`):** Remains 100% `stdlib-only` (`Python >=3.11`). All REST v10 operations—including `theVoid commands sync` and interaction REST callbacks via `DiscordClient`—use `urllib.request`.
* **Daemon extra (`[project.optional-dependencies]`):**
  * `daemon = ["websockets>=13.0,<17.0"]` (`websockets` is pure-Python/C-accelerated with zero transitive runtime dependencies).
  * `src/thevoid/gateway.py` defines an injectable `GatewayTransport` protocol (`connect`, `recv`, `send`, `close`) and imports `websockets` lazily only when creating a live production transport.
  * Invoking `theVoid daemon` without `websockets` installed fails loud immediately with exit code `1` and an actionable message (`pip install 'theVoid[daemon]'`).
  * `tests/test_gateway.py` injects deterministic in-memory transports so `python3 -m unittest discover -s tests` runs offline with zero third-party packages installed.
* **Wire encoding:** Connect to `?v=10&encoding=json` without transport compression (`compress` disabled) for predictable memory usage and straightforward frame inspection.

### 2. Gateway v10 State Machine and Signal Lifecycle (`src/thevoid/gateway.py`)

* **Endpoint Discovery:** Query `GET /gateway/bot` via `DiscordClient` before initial connection to retrieve the canonical `wss://` URL and inspect `session_start_limit.remaining` (fail loud if `remaining == 0`).
* **Heartbeat Loop (`op: 10 HELLO`, `op: 1 HEARTBEAT`, `op: 11 HEARTBEAT_ACK`):**
  * Extract `heartbeat_interval` from `HELLO`.
  * Wait `heartbeat_interval * jitter` (`jitter` uniform in `[0.0, 1.0)`) before the first `HEARTBEAT`, then send `{"op": 1, "d": last_seq}` every `heartbeat_interval`.
  * Answer server-solicited `op: 1 HEARTBEAT` frames immediately with an `op: 1 HEARTBEAT`.
  * If no `HEARTBEAT_ACK` (`op: 11`) is received between two consecutive scheduled heartbeats (zombified connection), close the transport and transition to `RESUME`.
* **Least-Privilege Gateway Intents (`op: 2 IDENTIFY`):**
  * In `v0.2.0`, `IDENTIFY` sends **`intents = 0`**. Discord delivers `READY` and `INTERACTION_CREATE` regardless of Gateway intents.
  * Even though `Message Content Intent` and `Server Members Intent` remain enabled in the Developer Portal for on-demand REST audits (`doctor`) and selective `[IC]` extraction (`sync`), **the daemon does not subscribe to `GUILD_MESSAGES` or `MESSAGE_CONTENT` over the Gateway**. This prevents `[OOC]` traffic from streaming into long-lived daemon memory (`ADR-0002`).
  * Future milestones add only the minimum bit required by their handlers (`GUILD_MEMBERS = 1 << 1` in `v0.4.0`; `GUILD_SCHEDULED_EVENTS = 1 << 16` in `v0.6.0`).
* **Session Continuity and Reconnection (`READY`, `op: 6 RESUME`, `op: 7 RECONNECT`, `op: 9 INVALID_SESSION`):**
  * Capture `session_id` and `resume_gateway_url` from `READY`, updating `last_seq` (`s`) on every `op: 0 DISPATCH`.
  * On `op: 7 RECONNECT`, transient socket loss, or resumable close codes, reconnect to `resume_gateway_url` using `op: 6 RESUME`.
  * On `op: 9 INVALID_SESSION` (or close codes `4007` invalid `seq` / `4009` session timed out), clear `session_id`/`last_seq` when non-resumable (`d == false`), wait `1–5s` jitter, and `IDENTIFY` against the primary Gateway URL.
  * **Close-code classification:**
    * *Fatal (exit non-zero immediately, no retry loop):* `4004` (Authentication failed), `4010` (Invalid shard), `4011` (Sharding required), `4012` (Invalid API version), `4013` (Invalid intent), `4014` (Disallowed intent).
    * *Recoverable:* transient network errors and other close codes retry with truncated exponential backoff and full jitter (`1s` base, `60s` cap).
* **Graceful Shutdown (`SIGTERM` / `SIGINT`):**
  * `theVoid daemon` traps `SIGTERM` and `SIGINT`, stops reading new dispatches, drains in-flight interaction handlers up to a bounded timeout (`<= 5s`, fitting inside Docker's default `10s` stop grace period), sends a normal WebSocket `CLOSE` frame (`code = 1000`) so Discord immediately marks the session closed, and exits `0`.

### 3. Slash Command Registration and Interaction Response Contract (`src/thevoid/slash_commands.py`)

* **Guild-Scoped Declarative Sync (`theVoid commands sync`):**
  * Commands are registered **per guild** via bulk overwrite: `PUT /applications/{application_id}/guilds/{guild_id}/commands`.
  * Guild-scoped registration propagates instantaneously in Discord (avoiding the up to 1-hour global command cache), isolates command localization (`manifest.locale` `en`/`es`) per `.thevoid.json`, and keeps multi-server setups independent.
  * Command registration runs **once at `theVoid daemon` process startup** (before the first Gateway connection) and **explicitly via `theVoid commands sync`** (on deploy or manifest change). It **never** re-runs on Gateway `READY`/`RESUME` reconnections, avoiding unnecessary REST command-write rate limits during reconnects.
  * Startup sync uses only the explicit `manifest.enabled_commands` allowlist from `.thevoid.json` (fail-closed: omitted or empty sends `[]` and enables no commands implicitly).
  * Startup sync failures (invalid manifest configuration, missing `guild_id`, Discord authentication/API errors) are **fail-loud**: the daemon exits non-zero before opening a Gateway session, never enters a reconnection loop, and redacts `DISCORD_BOT_TOKEN` from errors.
  * Startup sync can be explicitly bypassed for debugging via `theVoid daemon --skip-command-sync` or `THEVOID_SKIP_COMMAND_SYNC=1`.
* **Canonical `v0.2.0` Command Surface:**
  * `/create`: creates a managed `[IC]` channel inside the configured roleplay category using a thematic template, public or restricted mode, bot overwrite auto-injection (`ADR-0001`), dual `[IC]` mark (`ADR-0002`), and nominal creator access. Duplicate alias `/new` is omitted by default (YAGNI) to keep the guild autocomplete palette unambiguous.
  * `/invite`: grants nominal access (`VIEW_CHANNEL`, `SEND_MESSAGES`, `READ_MESSAGE_HISTORY`) to a target member on a restricted `[IC]` room when invoked by the room creator or an authorized operator, preserving the bot's own overwrite.
* **3-Second ACK Window, Deferred Mutations, and Ephemeral Privacy:**
  * Discord invalidates interactions if not acknowledged within `3 seconds` via `POST /interactions/{interaction_id}/{interaction_token}/callback`.
  * Fast validation failures (unauthorized caller, invalid target channel, malformed options) reply immediately with `CHANNEL_MESSAGE_WITH_SOURCE` (`type: 4`) and `EPHEMERAL` (`flags: 64`).
  * Multi-step REST mutations (`/create`, `/invite`, which chain channel creation/modification, message posting, pinning, and potential `429` retry-after waits) acknowledge immediately with **`DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE` (`type: 5`) + `EPHEMERAL` (`flags: 64`)**, execute the domain operation through `src/thevoid/channels.py`, and publish the final localized confirmation or actionable error via `PATCH /webhooks/{application_id}/{interaction_token}/messages/@original`.
  * All player interaction responses are **ephemeral (`flags: 64`)** so command confirmations and errors never pollute `[IC]` roleplay transcripts or `rp-mirror--<server-slug>`.

### 4. Compatibility with Existing ADRs

* **`ADR-0001` (Least-Privilege):**
  * Existing `install_params` already include `scopes: ["bot", "applications.commands"]`, requiring **zero OAuth2 re-authorization** for servers bootstrapped in `v0.1.0`.
  * Existing `LEAST_PRIVILEGE` bitmask (`292393413648`) already grants `MANAGE_CHANNELS`, `MANAGE_ROLES`, `MANAGE_MESSAGES`, `VIEW_CHANNEL`, `SEND_MESSAGES`, and `READ_MESSAGE_HISTORY`, covering all `/create` and `/invite` mutations without `Administrator`.
  * Every restricted room mutation routes through `ensure_bot_overwrite` (`BOT_OVERWRITE_ALLOW`).
* **`ADR-0002` (`[IC]`/`[OOC]` Taxonomy and Mirror):**
  * `/create` reuses `channels.py` to enforce the dual `[IC]` mark (`topic` prefix + localized `en`/`es` pinned notice).
  * Ephemeral responses + Gateway `intents = 0` ensure zero command noise in `[IC]` mirrors and zero `[OOC]` message ingestion in the daemon.
* **`ADR-0003` (Self-Bootstrap and Secret Hygiene):**
  * `theVoid daemon` loads `.thevoid.json` (`THEVOID_MANIFEST`) and `~/.config/thevoid/<slug>.env` (`THEVOID_CONFIG_DIR`, verified mode `0600`) via `src/thevoid/config.py`. Tokens are never accepted via CLI flags and are redacted from all logs and error messages.

### 5. Deployment Boundary (`theVoid` vs Infrastructure Repository)

* **`theVoid` repository (public, portable Executor):** Provides `theVoid daemon`, `theVoid commands sync`, a minimal non-root `Dockerfile` (`pip install --no-cache-dir ".[daemon]"`, `ENTRYPOINT ["theVoid", "daemon"]`), `.dockerignore`, and generic operator documentation (`docs/DAEMON_SETUP.md`) parameterized solely through `THEVOID_MANIFEST` and `THEVOID_CONFIG_DIR` mounts—with **zero** private IPs, Tailscale addresses, hostnames, or personal filesystem paths.
* **Infrastructure repository (`homelab-infra`):** Owns concrete container placement, `docker-compose.yml` service definitions, host volume paths, restart supervision (`unless-stopped`), and host runbooks.

### 6. Amendment (2026-12-28): Daemon Startup Slash Command Sync

`theVoid daemon` performs the guild-scoped Slash Command sync **once at process start**, before opening its first Gateway connection. It **never** re-syncs on Gateway `READY` or `RESUME` reconnections, so transient disconnects cannot trigger repeated REST command-write traffic.

* The startup sync sends only the explicit `manifest.enabled_commands` allowlist (fail-closed: omitted or `[]` sends `[]` and enables no commands implicitly).
* Startup sync failures—invalid manifest configuration, missing `guild_id`, Discord authentication (`401`) or API errors—fail loud with a non-zero exit before any Gateway connection, never retry in a reconnection loop, and redact `DISCORD_BOT_TOKEN` from errors.
* Debug opt-out: `theVoid daemon --skip-command-sync` or `THEVOID_SKIP_COMMAND_SYNC=1` skips the one-time startup sync without altering Gateway behavior.

## Consequences

### Positive

* **No public attack surface:** The daemon operates strictly via outbound TLS (`443`) behind NAT without reverse proxies, tunnels, or webhook signature keys.
* **Single evolutionary runtime:** `v0.2.0` Slash Commands, `v0.4.0` member onboarding, and `v0.6.0` scheduled-event announcements share the same lightweight Gateway v10 loop.
* **Zero regression on `stdlib-only` ergonomics:** Operators, CI, and `unittest` run the full CLI and test suite on standard Python `>=3.11` without installing third-party packages.
* **Guaranteed `[IC]` cleanliness and `[OOC]` privacy:** Ephemeral interaction responses keep roleplay channels clean, and `intents = 0` keeps message streams out of the daemon.

### Negative / Trade-offs

* **Always-on process supervision:** Unlike a serverless webhook, Slash Commands only respond while `theVoid daemon` is connected; host container supervision (`restart: unless-stopped`) and Gateway `RESUME`/backoff mitigate transient outages.
* **Optional runtime dependency for daemon mode:** Running `theVoid daemon` in production requires installing the `[daemon]` extra (`websockets`), introducing one external package in the container image while keeping the base package dependency-free.
* **Startup command sync step:** Because commands are guild-scoped and synced once at daemon startup (or explicitly via `theVoid commands sync`) rather than on every `READY`/`RESUME`, command schema or allowlist changes take effect on the next daemon restart unless `theVoid commands sync` is run as part of the deployment checklist (`docs/DAEMON_SETUP.md`).
