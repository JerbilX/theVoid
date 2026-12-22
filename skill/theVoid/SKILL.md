---
name: thevoid
description: >-
  Operate Roleplay Discord servers as a Control Room using the `theVoid` CLI
  (REST API v10, stdlib-only base, Least-Privilege) and its optional
  `theVoid daemon` Gateway runtime (`theVoid[daemon]`). ACTIVATE when
  bootstrapping, auditing, managing channels/access, syncing `[IC]` roleplay
  logs into an `rp-mirror--<server-slug>` repository, or operating live events.
---

# `theVoid` — Discord Roleplay Control Room

Operate multiple Roleplay Discord servers over **Discord REST API v10** with strict Least-Privilege (`docs/adr/0001`), binary `[IC]`/`[OOC]` separation (`docs/adr/0002`), inspection-first self-bootstrap (`docs/adr/0003`), and an optional lightweight Gateway v10 daemon (`docs/adr/0004`). The base CLI remains 100% stdlib-only (`dependencies = []`); the daemon runtime is installed separately via `pip install 'theVoid[daemon]'` (`websockets`) and runs outbound-only with `intents = 0` by default.

> [!IMPORTANT]
> Never print, log, or commit `DISCORD_BOT_TOKEN` or any credential value. All secrets live exclusively in `~/.config/thevoid/<server-slug>.env` with mode `0600`.

## 1. Self-Bootstrap Flow (`docs/adr/0003`)

1. **Inspect current state (read-only):**
   ```bash
   theVoid status --json
   ```
   Check whether `.thevoid.json`, `~/.config/thevoid/<slug>.env` (mode `0600`), and the local mirror repository exist and are valid.
2. **Detect and migrate legacy `.env` safely (if present):**
   Pass `--migrate-env <path>` to `theVoid init`. Never `cat` or echo secret values into the transcript.
3. **Ask only minimal missing questions:**
   - Server slug (if no `.thevoid.json` exists).
   - Guild ID, Application/Client ID, and `owner_id` (break-glass human admin).
   - Mirror visibility: `public` (default) or `private`.
   - Server locale: `en` or `es`.
4. **Run bootstrap:**
   ```bash
   theVoid init --slug <slug> --guild-id <id> --client-id <id> --owner-id <id> --locale <en|es> [--mirror-visibility public|private] [--migrate-env <path>]
   ```
   `init` writes `.thevoid.json` (no secrets), ensures `~/.config/thevoid/<slug>.env` (`0600`), creates/clones `rp-mirror--<slug>` on `main` (`--public` by default), and runs `doctor` + `bot-profile`.
5. **Gate on `doctor` and Portal Setup:**
   If `theVoid doctor` reports missing Developer Portal settings (`bot_public`, `Message Content Intent`, `Server Members Intent`, `install_params` with `scopes: ["bot", "applications.commands"]`) or role hierarchy/permissions issues:
   - Run `theVoid invite-url` (prints the Least-Privilege OAuth2 URL, `292393413648`, including `applications.commands` to avoid future re-authorization for `v0.2.0` Slash Commands).
   - Guide the user step by step using `docs/DISCORD_BOT_SETUP.md`.
   - Re-run `theVoid doctor` before retiring any human `Administrator` role.

## 2. Daily Operations

- **Audit server & Portal:**
  ```bash
  theVoid doctor
  ```
- **Inspect or sync bot identity (3 surfaces: username, app name, guild nick):**
  ```bash
  theVoid bot-profile
  ```
- **Create/mark categories and channels (`[IC]` or `[OOC]`):**
  Applies dual marking (`topic` prefix + localized `en`/`es` pinned notice) and auto-injects the bot overwrite so it never loses access.
  ```bash
  theVoid channel --help
  ```
- **Manage nominal visibility on restricted rooms:**
  Denies `VIEW_CHANNEL` to `@everyone` and grants explicit allow overwrites to the bot and invited users.
  ```bash
  theVoid access grant --help
  theVoid access revoke --help
  ```
- **Selective `[IC]` sync & mirror push:**
  - `theVoid sync`: ignores `[OOC]` channels completely (zero HTTP calls), fetches `[IC]` channels incrementally (`after=<last_message_id>`), discards any `[OOC]`-prefixed lines in memory, and stores cursors exclusively under `~/.local/state/thevoid/`.
  - `theVoid mirror-sync`: commits and pushes directly to `main` in `rp-mirror--<server-slug>` only when new `[IC]` changes exist.
  ```bash
  theVoid sync && theVoid mirror-sync
  ```
- **Optional live Gateway daemon (`docs/adr/0004`):**
  Install `pip install 'theVoid[daemon]'`, then register the guild-scoped Slash Commands with `theVoid commands sync [--client-id <application-id>]` (bulk overwrite, localized via manifest `en`/`es`), and run `theVoid daemon` from the server directory using the same `.thevoid.json` and `0600` credential file. It requires no inbound ports, does not accept token flags, redacts secrets from errors, and shuts down cleanly on `SIGTERM`/`SIGINT`.
