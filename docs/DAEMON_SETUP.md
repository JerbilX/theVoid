# Daemon Hosting Guide (`theVoid daemon`)

This guide explains how to build, configure, and run the optional `theVoid` Gateway v10 daemon (`ADR-0004`) to serve live player-facing Slash Commands (`/create`, `/invite`, `/profile claim`).

> **Deployment boundary (`ADR-0004`):** This repository ships a portable, host-agnostic container image and generic configuration examples. Host-specific stacks, volume paths, and supervision live in your infrastructure repository (for example, `homelab-infra`), never in `theVoid`.

## Prerequisites

- A server already bootstrapped with `theVoid` (`v0.1.0` or later).
  - **No Developer Portal changes or OAuth2 re-authorization are required** if your bot was installed with `theVoid invite-url` (which already includes `bot` + `applications.commands` and the Least-Privilege bitmask `2815145239768080`).
- Either:
  - Docker / Podman (recommended for always-on hosting), or
  - Python `>=3.11` with `pip install '.[daemon]'` (`websockets`).
- Outbound HTTPS/WSS (`443`) connectivity only. **No inbound ports, reverse proxies, or public TLS certificates are required.**

## Required Files & Environment Variables

The daemon reuses the exact same configuration contract as the CLI (`ADR-0003`):

| Variable | Purpose |
| --- | --- |
| `THEVOID_MANIFEST` | Path to the public server manifest (`.thevoid.json`, **no secrets**). |
| `THEVOID_CONFIG_DIR` | Directory containing `<server-slug>.env` with `DISCORD_BOT_TOKEN`. |
| `THEVOID_SKIP_COMMAND_SYNC` | Optional debug opt-out (`1`/`true`/`yes`/`on`) that skips the one-time startup Slash Command sync. |

### Credential File Permissions (`0600`)

`<server-slug>.env` **must** be a regular file with strict mode `0600` readable only by the process owner (UID `1000` inside the default container image):

```bash
chmod 600 /path/to/config/<server-slug>.env
chown 1000:1000 /path/to/config/<server-slug>.env
```

Never pass `DISCORD_BOT_TOKEN` as a CLI flag, bake it into a Docker image, or place it in `.thevoid.json`.

### Optional Manifest Settings for Slash Commands

Slash Commands are **disabled by default (fail-closed)**. To enable `/create`, `/invite`, and/or `/profile claim` for a specific guild, declare them explicitly in `enabled_commands` (defaults to `[]`). To place channels created by `/create` inside a specific Discord category, set `category_id` (or `rp_category_id`) in `.thevoid.json`:

```json
{
  "slug": "my-rp-server",
  "guild_id": "<GUILD_ID>",
  "client_id": "<APPLICATION_ID>",
  "owner_id": "<OWNER_USER_ID>",
  "locale": "en",
  "category_id": "<RP_CATEGORY_ID>",
  "enabled_commands": ["create", "invite", "profile"],
  "commands_guide_channel_id": "<FORUM_CHANNEL_ID>"
}
```

`commands_guide_channel_id` is optional. When omitted, `theVoid` looks for an existing `slash-commands` forum in the guild or creates one; when the manifest file is writable, `commands sync` and the daemon startup sync persist the resolved forum ID there so later runs reuse it directly.

When `enabled_commands` is omitted or `[]`, `theVoid daemon` startup sync and `theVoid commands sync` send `[]` to clear previously registered guild commands (fail-closed, no implicit commands), and the daemon rejects incoming `/create`, `/invite`, or `/profile claim` interactions with an ephemeral response (`flags: 64`) without modifying channels or permissions. Allowed command names are `"create"`, `"invite"`, and `"profile"`; invalid types or unknown names fail loudly when loading `.thevoid.json` or syncing.

## Step 1: Register Slash Commands (Declarative Sync)

`theVoid` registers only the commands listed in `manifest.enabled_commands` (default `[]`, fail-closed) **per guild** via bulk overwrite (`PUT /applications/{application_id}/guilds/{guild_id}/commands`) and localizes descriptions from `manifest.locale` (`en` or `es`).

`theVoid daemon` performs this sync **once at process startup**, before opening its first Gateway connection. It **never** re-runs the sync on Gateway `READY` or `RESUME` reconnections. Startup sync failures (invalid manifest configuration, missing `guild_id`, Discord `401` authentication errors or API failures) are fail-loud: the daemon exits non-zero before connecting, does not enter a reconnection loop, and redacts `DISCORD_BOT_TOKEN` from errors.

You can still run the sync explicitly on demand (for example after changing commands without restarting the daemon):

```bash
theVoid commands sync
# Or override the application ID if omitted from .thevoid.json / <slug>.env:
theVoid commands sync --client-id <APPLICATION_ID>
```

The command is idempotent and safe to re-run. To disable the one-time startup sync for debugging, pass `--skip-command-sync` or set `THEVOID_SKIP_COMMAND_SYNC=1`.

### Slash Commands Guide Forum

Both `theVoid commands sync` and the daemon startup sync also maintain a localized guide forum:

- **Forum channel:** creates or reuses the `[OOC] slash-commands` forum (type `15`) from `commands_guide_channel_id` or by name. It is visible to `@everyone` and read-only for members; the bot keeps its explicit write overwrite (`ADR-0001`) and the channel carries the `[OOC]` taxonomy mark (`ADR-0002`).
- **One thread per enabled command:** generates/updates a forum thread for each command in `manifest.enabled_commands`, localized to `manifest.locale` (`en`/`es`), including description, parameters, who can use it, and usage examples.
- **Idempotent updates:** re-runs update the existing thread's starter message via `PATCH` instead of creating duplicates. Threads for commands no longer enabled are archived automatically.
- **Skipped with debug opt-out:** `--skip-command-sync` / `THEVOID_SKIP_COMMAND_SYNC=1` skips both command registration and guide forum synchronization at daemon startup.

## Step 2: Build the Container Image

From the root of the `theVoid` repository:

```bash
docker build -t thevoid-daemon:latest .
```

The `Dockerfile`:
- Targets Python `>=3.11` (`python:3.12-slim`).
- Installs only `.[daemon]` (`pip install --no-cache-dir ".[daemon]"`).
- Runs as non-root user `thevoid` (UID/GID `1000`).
- Uses `ENTRYPOINT ["theVoid", "daemon"]` and `STOPSIGNAL SIGTERM`.
- Excludes `.env`, `*.env`, `.thevoid.json`, `.git`, and secrets via `.dockerignore`.

## Step 3: Run the Daemon

### Generic `docker run` Example

```bash
docker run -d \
  --name thevoid-daemon \
  --restart unless-stopped \
  -e THEVOID_MANIFEST=/srv/thevoid/.thevoid.json \
  -e THEVOID_CONFIG_DIR=/run/thevoid-config \
  -v /path/to/server-dir/.thevoid.json:/srv/thevoid/.thevoid.json:ro \
  -v /path/to/config:/run/thevoid-config:ro \
  thevoid-daemon:latest
```

### Generic `docker-compose.yml` Example

```yaml
services:
  thevoid-daemon:
    image: thevoid-daemon:latest
    container_name: thevoid-daemon
    restart: unless-stopped
    environment:
      THEVOID_MANIFEST: /srv/thevoid/.thevoid.json
      THEVOID_CONFIG_DIR: /run/thevoid-config
    volumes:
      - /path/to/server-dir/.thevoid.json:/srv/thevoid/.thevoid.json:ro
      - /path/to/config:/run/thevoid-config:ro
    read_only: true
    security_opt:
      - no-new-privileges:true
```

To run `commands sync` using the same container image:

```bash
docker run --rm \
  -e THEVOID_MANIFEST=/srv/thevoid/.thevoid.json \
  -e THEVOID_CONFIG_DIR=/run/thevoid-config \
  -v /path/to/server-dir/.thevoid.json:/srv/thevoid/.thevoid.json:ro \
  -v /path/to/config:/run/thevoid-config:ro \
  --entrypoint theVoid \
  thevoid-daemon:latest commands sync
```

## Runtime Behavior & Privacy

- **Startup Command Sync:** Runs once at process start with only the explicit `manifest.enabled_commands` allowlist (fail-closed); never re-runs on `READY`/`RESUME`. It also synchronizes the `[OOC] slash-commands` guide forum and its per-command threads. Opt out with `--skip-command-sync` or `THEVOID_SKIP_COMMAND_SYNC=1`.
- **Gateway Intents:** Connects with `intents = 0`. Discord delivers `READY` and `INTERACTION_CREATE` without subscribing to `GUILD_MESSAGES` or `MESSAGE_CONTENT`, keeping `[OOC]` traffic out of daemon memory (`ADR-0002`).
- **Ephemeral Responses:** All Slash Command confirmations and errors use `EPHEMERAL` (`flags: 64`) so bot output never pollutes `[IC]` transcripts or `rp-mirror--<server-slug>`.
- **Least-Privilege:** Every restricted room created or updated by `/create` or `/invite` preserves the bot's explicit overwrite (`ADR-0001`).

## Clean Shutdown

The daemon traps `SIGTERM` and `SIGINT`:

1. Stops accepting new dispatches.
2. Drains in-flight interaction handlers up to `5 seconds` (fitting comfortably inside Docker's default `10s` stop timeout).
3. Sends a normal WebSocket close frame (`code = 1000`).
4. Exits with status `0`.

```bash
docker stop thevoid-daemon
```

## Troubleshooting

- **`credential file ... has mode XXXX; expected 0600 strictly`**: Run `chmod 600` on `<server-slug>.env` and ensure the file is readable by UID `1000` inside the container.
- **Startup Slash Command sync failed (daemon exits `1` before connecting)**: Check `.thevoid.json` (`guild_id`, `enabled_commands`, `locale`, optional `commands_guide_channel_id` pointing to a type `15` forum in the same guild) and `DISCORD_BOT_TOKEN` / `applications.commands` scope. Invalid configuration or Discord `401`/API errors fail loud without reconnection loops; tokens are never printed.
- **`requires the optional 'websockets' dependency`**: Reinstall with `pip install '.[daemon]'` or rebuild using the provided `Dockerfile`.
- **Fatal Gateway close codes (daemon exits non-zero immediately without retrying)**:
  - `4004`: Authentication failed — verify `DISCORD_BOT_TOKEN` in `<server-slug>.env`.
  - `4010`–`4014`: Invalid shard, sharding required, unsupported API version, or invalid/disallowed intents.
- **HTTP `401` crash-loop under `restart: unless-stopped`**: Per `ADR-0004`, the daemon fails loud immediately (`exit 1`) on HTTP `401` and never retries auth errors internally. Because Docker's `restart: unless-stopped` restarts on any exit code, pause the container (`docker update --restart=no <container> && docker stop <container>`), verify/rotate `DISCORD_BOT_TOKEN` in `<server-slug>.env` (`docs/DISCORD_BOT_SETUP.md §1 Application Basics`), confirm a clean connection, and then restore `restart: unless-stopped`.
- **Transient DNS / network errors during `GET /gateway/bot` at boot**: Retried internally with truncated exponential backoff and full jitter (`1s` base, `60s` cap) while respecting `SIGTERM`/`SIGINT`, instead of exiting and forcing a container restart.
- **Transient disconnects (`op: 7`, network drop)**: Automatically resumed/retried with truncated exponential backoff and full jitter (`1s` base, `60s` cap).
