# 0003 — Skill/CLI Self-Bootstrap Flow

- **Status:** Accepted
- **Date:** 2026-12-21
- **Deciders:** Project Architect, Staff Engineer

## Context and Problem Statement

A new server must be onboarded by an operator with minimal back-and-forth and without leaking credentials. The Skill and CLI must inspect the current state, migrate any pre-existing `.env` safely, ask only the minimum questions, and produce a verifiable configuration that respects the Least-Privilege and `[IC]`/`[OOC]` ADRs.

How should the bootstrap flow be structured so it is safe, deterministic, and recoverable when manual Developer Portal steps are still pending?

## Decision Drivers

- Never print or log secrets during inspection or migration.
- Minimum operator interaction; reuse detected state.
- Clear separation between automatable CLI steps and manual Discord Developer Portal steps.
- Verifiable end state through `theVoid doctor`.

## Considered Options

1. Free-form interactive wizard that asks for every value.
2. Inspection-first flow driven by `status --json`, then minimal questions, then automated commands.
3. Manual setup instructions only, no CLI automation.

## Decision Outcome

Chosen option 2: an inspection-first, self-bootstrapping flow split between the Skill orchestration and CLI commands.

### Flow

1. **Inspect:** run `theVoid status --json` to detect existing manifests, credentials, servers, and pending checks without mutating state.
2. **Migrate safely:** if a legacy `.env` exists, migrate it to the per-server credential location (`~/.config/thevoid/<server-slug>.env`, mode `0600`) without printing secret values to stdout, logs, or the Skill transcript.
3. **Ask minimal questions:** only request values not inferable from inspection. Include mirror visibility (`public` | `private`) with default `public`.
4. **Execute bootstrap:** run `theVoid init`, then `theVoid doctor`, then `theVoid bot-profile`.
5. **Gate on `doctor`:** `doctor` must pass before the operator proceeds to retire human `Administrator` access (ADR-0001). When `doctor` detects pending Developer Portal requirements (Public Bot, intents, install scopes/permissions, role hierarchy), the Skill directs the operator to `docs/DISCORD_BOT_SETUP.md` for the exact manual steps.

### Secret Handling

- Secret values are never echoed, interpolated into command lines visible in logs, or committed.
- Manifests (`.thevoid.json`) remain public and contain no secrets.
- `status --json` exposes only non-sensitive metadata and check statuses.

## Consequences

### Positive

- Idempotent reruns: inspection drives decisions instead of fixed prompts.
- Secrets stay out of transcripts and logs.
- Manual Portal work is explicitly deferred to a single authoritative checklist.
- Bootstrap ends with verified state, not assumed state.

### Negative

- The Skill depends on stable `status --json` and `doctor` output schemas.
- Legacy `.env` migration must be maintained while legacy layouts exist.
- First-time setup still requires manual actions in the Discord Developer Portal for privileged settings.
