# 0001 — Least-Privilege Discord Control Plane

- **Status:** Accepted
- **Date:** 2026-12-21
- **Deciders:** Project Architect, Staff Engineer

## Context and Problem Statement

`theVoid` administers multiple Roleplay Discord servers over Discord REST API v10. Granting the bot `Administrator` is the simplest way to bootstrap channels, roles, and messages, but it violates the product principle of Least-Privilege and turns any credential leak into total server compromise. At the same time, the control plane needs a clear human authority and an anti-lockout protocol so that removing `Administrator` never leaves the server unmanageable.

How should human authority and bot permissions be modeled so the bot can operate channels, roles, messages, and threads without ever holding `Administrator`?

## Decision Drivers

- Least-Privilege as a hard security invariant.
- Zero lockout risk during setup and permission changes.
- Predictable, auditable permission bitmask built from named constants.
- Compatibility with future Slash Commands (`v0.2.0`) without a later re-authorization.

## Considered Options

1. Grant the bot `Administrator`.
2. Grant the bot a named high role with an explicit Least-Privilege bitmask.
3. Use per-channel overrides only, with no server-level role.

## Decision Outcome

Chosen option 2, because it preserves a single auditable role for the bot, keeps permission checks explicit, and supports automatic per-channel injection where access must be guaranteed.

### Human Authority

- The server has a single human administrator identity, `owner_id`, used as a break-glass account.
- Human operators do **not** hold `Administrator`; they operate the server exclusively through `theVoid`.
- `owner_id` is the only human allowed to grant or revoke `Administrator` and to approve the final removal of the human `Administrator` path after `doctor` certification.

### Bot Role Permissions (Least-Privilege Bitmask)

The bot uses a dedicated server role without `Administrator`. The bitmask is computed from named constants, never magic numbers, and includes thread/forum support via the thread permissions.

| Constant | Bit | Value |
| --- | --- | --- |
| `MANAGE_CHANNELS` | 4 | `16` |
| `VIEW_CHANNEL` | 10 | `1024` |
| `SEND_MESSAGES` | 11 | `2048` |
| `MANAGE_MESSAGES` | 13 | `8192` |
| `EMBED_LINKS` | 14 | `16384` |
| `READ_MESSAGE_HISTORY` | 16 | `65536` |
| `CHANGE_NICKNAME` | 26 | `67108864` |
| `MANAGE_ROLES` | 28 | `268435456` |
| `MANAGE_THREADS` | 34 | `17179869184` |
| `SEND_MESSAGES_IN_THREADS` | 38 | `274877906944` |

Aggregate Least-Privilege mask: `292393413648`.

### Auto-Injection of Bot Overwrites

When creating a restricted category or channel, the bot automatically injects its own member overwrite into `permission_overwrites` (`VIEW_CHANNEL`, `SEND_MESSAGES`, `READ_MESSAGE_HISTORY`, and thread equivalents as applicable). This guarantees the control plane never loses access to rooms it manages, even when `@everyone` is denied.

### Discord Developer Portal Contract

- `bot_public == false` (private bot, installed only by the owner).
- Privileged Gateway Intents enabled:
  - `Message Content Intent` — required to inspect `[IC]`/`[OOC]` text and prefixes.
  - `Server Members Intent` — required for REST member auditing of roles such as `Administrator`.
- `install_params`:
  - `scopes: ["bot", "applications.commands"]` — `applications.commands` anticipates the Slash Commands of `v0.2.0` to avoid a later re-authorization.
  - `permissions`: the Least-Privilege bitmask above.

### Anti-Lockout Protocol

1. The bot role must be positioned **above** every role it manages and **below** the `owner_id` role in the hierarchy.
2. `theVoid doctor` certifies permissions, intents, scan capability, and role hierarchy before any human `Administrator` permission is removed.
3. Operators are onboarded under `theVoid` and the `owner_id` break-glass account is verified reachable before retiring the human `Administrator` path.
4. If `doctor` reports a failing check, removal is blocked and the remediation steps in `docs/DISCORD_BOT_SETUP.md` apply.

## Consequences

### Positive

- Compromise of bot credentials is bounded to explicit channel/role/message/thread operations.
- Permission intent is readable in code through named constants.
- Role hierarchy and `doctor` certification make lockout recoverable and predictable.
- Slash Commands can ship in `v0.2.0` without re-inviting the bot.

### Negative

- The bot cannot perform operations outside its granted bitmask (e.g., deleting roles above it); those remain break-glass actions.
- Role hierarchy must be maintained manually in Discord Server Settings.
- Enabling Privileged Intents requires manual confirmation in the Developer Portal.

## Addendum — 2026-12-26 (Issue #63)

During staging rollout on `theVoidServerDev`, Discord rejected `PUT /channels/{id}/pins/{msg_id}` with HTTP `403` (`discord_code=50013`) because Discord migrated pinning permissions out of `MANAGE_MESSAGES` (`1 << 13`) to `PIN_MESSAGES` (`1 << 51`, enabled by `PIN_PERMISSION_MIGRATION_COMPLETE`). In addition, the Architect approved `ATTACH_FILES` (`1 << 15`) and `SEND_POLLS` (`1 << 49`) for both users and the bot.

`LEAST_PRIVILEGE` is expanded with the following named constants while `ADMINISTRATOR` (`1 << 3`) remains strictly forbidden:

| Constant | Bit | Value |
| --- | --- | --- |
| `ATTACH_FILES` | 15 | `32768` |
| `SEND_POLLS` | 49 | `562949953421312` |
| `PIN_MESSAGES` | 51 | `2251799813685248` |

Updated aggregate Least-Privilege mask: `2815042160552976` (`292393413648 | 32768 | 562949953421312 | 2251799813685248`).

## Addendum — 2026-12-27 (Issue #74)

With `Public Bot = OFF` (`bot_public == false`), Discord rejects setting **Install Link** to **Discord Provided Link** ("Private application cannot have a default authorization link") and omits `install_params` from `GET /applications/@me`.

- **Install Link** remains `None` for private bots; installation and in-place re-authorization use the **OAuth2 URL Generator** (`scopes=bot applications.commands`, `permissions=2815042160552976`).
- `theVoid doctor` treats absent `install_params` on `bot_public == false` as `N/A` (`[PASS]` informational), deferring effective permission certification to `bot_role_permissions`.
- If `install_params` is present on a private bot (legacy config) or absent when `bot_public` is not `false`, `doctor` continues enforcing the full `scopes` and `LEAST_PRIVILEGE` validation.

## Addendum — 2026-12-27 (Issue #76)

Onboarding remains **zero-touch** for permissions via the OAuth2 install URL, with one irreducible Discord platform constraint on servers with pre-existing roles:

- Discord always creates or leaves the bot's managed role at the bottom of the hierarchy (just above `@everyone`), and the API forbids any bot from raising its own role or editing roles above it (even with `Administrator`).
- On pre-existing servers, the single unavoidable manual post-install step is dragging the bot's managed role **once** above every manageable role and below the `owner_id` role. On new/empty servers, installing first and creating roles afterward places them beneath the bot automatically.
- Kicking and re-inviting the bot does **not** fix role position and risks destroying per-member bot overwrites on restricted channels.
- `theVoid doctor` (`role_hierarchy`) lists any non-owner-top roles sitting above the bot so operators can spot manageable roles blocked by hierarchy without breaking the `owner_id` check.

## Addendum — 2026-12-28 (Live SBC Rollout)

During the live restructuring rollout on Sentinel Black Candle (`@everyone` has thread creation disabled), Discord rejected creating `#changelog` and applying `READ_ONLY_DENY` overwrites with HTTP `403` (`discord_code=50013`) because `CREATE_PUBLIC_THREADS` (`1 << 35`) and `CREATE_PRIVATE_THREADS` (`1 << 36`) were absent from both `@everyone` and `LEAST_PRIVILEGE`.

`LEAST_PRIVILEGE` is expanded with those two named constants while `ADMINISTRATOR` (`1 << 3`) remains strictly forbidden and `@everyone` remains closed:

| Constant | Bit | Value |
| --- | --- | --- |
| `CREATE_PUBLIC_THREADS` | 35 | `34359738368` |
| `CREATE_PRIVATE_THREADS` | 36 | `68719476736` |

Updated aggregate Least-Privilege mask: `2815145239768080` (`2815042160552976 | 34359738368 | 68719476736`).
