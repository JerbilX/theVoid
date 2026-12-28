---
status: accepted
date: 2026-12-24
decision-makers: [JerbilX, Antigravity]
supersedes: []
superseded-by: []
---

# 0005 — Rank-Based Visibility, Guided Messages, and Private Config Model

## Context and Problem Statement

As `theVoid` transitions from bootstrapping individual channels to restructuring active roleplay servers, three operational and governance needs emerge:

1. **Privilege separation:** Discord server administration (the single break-glass human `Admin` role and the Least-Privilege bot role defined in `ADR-0001`) must remain strictly separated from in-character guild ranks (e.g., `#ranks` roles).
2. **Explicit rank-based visibility:** Channels and categories need a declarative, auditable visibility matrix where restricted areas explicitly deny `VIEW_CHANNEL` to `@everyone`, allow only designated rank roles (or nominal grants), and preserve automatic bot access injection (`ADR-0001`).
3. **Guided messaging and lifecycle hygiene:** Servers need localized (`en`/`es`), idempotent managed messages (welcome messages, area guides, notices) that can be updated without creating duplicates, plus explicit/dry-run cleanup of misplaced messages in read-only channels.
4. **Configuration privacy boundary:** Server-specific layouts, role mappings, and `.thevoid.json` manifests cannot live in the public `theVoid` repository, and secrets (`*.env`, bot tokens) must never enter any Git repository.

Meanwhile, simple event registration/RSVP previously considered for `v0.3.0` would overlap with native Discord Scheduled Events and automatic `#events` announcements planned for `v0.6.0`.

## Decision Drivers

- **Least-Privilege (`ADR-0001`):** Bot never holds `Administrator`; every permission overwrite preserves explicit bot access.
- **Privacy and `[IC]`/`[OOC]` separation (`ADR-0002`):** Restructuring preserves history and `[IC]`/`[OOC]` semantics; `[OOC]` never leaks into public mirrors.
- **Secret isolation (`ADR-0003`):** Tokens and credentials remain strictly outside Git (`~/.config/thevoid/<slug>.env`, mode `0600`).
- **Backward compatibility:** Existing `.thevoid.json` manifests without rank mappings continue to work unchanged.
- **Idempotency and safety:** Message updates do not duplicate posts; destructive operations (channel deletion, message deletion) require explicit IDs/targets or `--dry-run`.
- **Single event flow:** Avoid duplicating RSVP logic across `v0.3.0` and `v0.6.0`.

## Considered Options

1. **Store server configs inside `theVoid` repository.**
   - *Rejected:* Mixes reusable control-plane code with private guild structure and risks leaking server-specific operational metadata in a public repository.
2. **Manage rank visibility purely ad-hoc via CLI flags without manifest schema.**
   - *Rejected:* Loses reproducibility, makes audits difficult, and increases the risk of omitting `-VIEW` on `@everyone` or accidentally removing bot overwrites.
3. **External private config repository (`theVoid-config`) + optional `ranks` manifest schema + explicit visibility/message primitives (chosen).**
   - *Pros:* Clean separation of code, non-secret guild config, and local secrets; reproducible and auditable; backward-compatible; safe idempotent operations.
   - *Cons:* Operators maintain an extra private repository checkout alongside `~/.config/thevoid/<slug>.env`.

## Decision Outcome

Chosen option **3**, establishing the following contracts:

### 1. Configuration & Secret Boundary (`theVoid-config`)

| Artifact | Storage Location | Git Allowed | Mode / Visibility |
| --- | --- | --- | --- |
| Reusable CLI, daemon, ADRs, skills | `JerbilX/theVoid` | Yes | Public / product repo |
| Server-specific `.thevoid.json` manifests, channel layouts, rank mappings, message templates/IDs | `JerbilX/theVoid-config` (external private repo) | Yes | Private repo, **zero secrets** |
| Bot tokens, credentials, runtime env vars | `~/.config/thevoid/<slug>.env` | **No** | Local file, chmod `0600` |

`theVoid` must never hardcode specific guild IDs, server names, channel IDs, or private role IDs in source code, tests, or documentation.

### 2. Optional `ranks` Schema and Privilege Separation

`.thevoid.json` accepts an optional, backward-compatible `ranks` mapping of logical rank keys to Discord role IDs:

```json
{
  "ranks": {
    "initiate": "123456789012345678",
    "member": "234567890123456789",
    "officer": "345678901234567890"
  }
}
```

- **Human `Admin` vs. IC ranks:** The server owner's break-glass `Admin` role remains separate from IC rank roles (`#ranks`). Rank management commands must never grant `Administrator` or elevate roles above the bot/owner hierarchy invariants enforced by `ADR-0001`.
- **Validation:** Keys must be non-empty strings; values must be valid Discord snowflake strings (or empty/unset during initial provisioning). Existing manifests without `ranks` remain valid.

### 3. Explicit Rank-Based Channel Visibility Matrix

- Restricted categories and channels apply an explicit `VIEW_CHANNEL` deny overwrite (`-VIEW`) to `@everyone` (`id == guild_id`).
- Allowed rank roles receive explicit `VIEW_CHANNEL` allow overwrites (and optional read-only posture denying `SEND_MESSAGES` / thread creation where appropriate).
- **Bot anti-lockout invariant (`ADR-0001`):** Every visibility mutation or channel overwrite operation automatically preserves and injects the bot role/member overwrite with the required Least-Privilege permissions. The bot must never remove its own access overwrite.
- **Lifecycle safety (`ADR-0002`):** Channel rename, move, read-only, merge/copy, and delete operations preserve `[IC]`/`[OOC]` taxonomy and message history. Merging channels copies messages in chronological order before retiring the source channel. Channel deletion requires explicit confirmation or `--dry-run`.

### 4. Managed Guided Messages (`en`/`es`) and Safe Cleanup

- Managed messages live in `src/thevoid/messages.py` with structured templates supporting `en` and `es` locales for:
  - `welcome` (onboarding and rank overview)
  - `area_guide` (category/channel purpose and `[IC]`/`[OOC]` etiquette)
  - `notice` (contextual operational notices)
- **Idempotent publishing/updating:** When an existing `message_id` is supplied, the CLI updates that message in place via Discord REST `PATCH` instead of posting a duplicate. New posts return the created `message_id` so the operator can record it in the private `theVoid-config` repo.
- **Safe cleanup:** Removing misplaced or outdated messages (e.g., stale alerts in read-only rules channels) requires explicit message IDs or `--dry-run` preview. Blind bulk-deletion of arbitrary channel history is forbidden.

### 5. Event Registration / RSVP Consolidation

Simple event registration and RSVP functionality previously noted under `v0.3.0` is **consolidated into `v0.6.0`** alongside native Discord Scheduled Events, Gateway listeners, and automated announcements in `#events`. No `/register` command or RSVP state is introduced in `v0.3.0`.

## Affected Modules in `theVoid`

- `src/thevoid/config.py` — optional `ranks` validation in `.thevoid.json` manifest loader.
- `src/thevoid/channels.py` — rank role management, visibility matrix overwrites (with `-VIEW` on `@everyone` and bot overwrite injection), channel rename/move/read-only/delete/copy operations.
- `src/thevoid/messages.py` — localized (`en`/`es`) guided message templates (`welcome`, `area_guide`, `notice`), idempotent post/update, explicit ID/dry-run cleanup.
- `src/thevoid/discord_client.py` — message list/edit/delete and channel/role REST helpers as needed.
- `src/thevoid/cli.py` — CLI subcommands exposing roles, visibility, channel lifecycle, and managed messages with structured `--json` output and actionable errors.
- `docs/ROADMAP.md` & `skill/theVoid/SKILL.md` — alignment of `v0.3.0`–`v0.6.0` scope, commands, and `theVoid-config` workflow.

## Consequences

### Positive
- Clear, auditable separation between product code (`theVoid`), non-secret guild config (`theVoid-config`), and local credentials (`~/.config/thevoid/<slug>.env`).
- Reproducible rank-based access control that eliminates accidental `@everyone` visibility leaks without ever granting `Administrator` to the bot.
- Zero message duplication when updating onboarding guides, and safe history preservation during channel restructuring.
- Single unified event/RSVP architecture in `v0.6.0`.

### Negative / Trade-offs
- Operators must keep `theVoid-config` synchronized separately from `theVoid` and track managed `message_id` values outside the public repository.
- Explicit ID/dry-run requirements add one deliberate confirmation step for destructive channel or message cleanup operations, trading convenience for safety.
