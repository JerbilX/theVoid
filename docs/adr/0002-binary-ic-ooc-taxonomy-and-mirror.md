# 0002 — Binary `[IC]`/`[OOC]` Channel Taxonomy and RP Mirror

- **Status:** Accepted
- **Date:** 2026-12-21
- **Deciders:** Project Architect, Staff Engineer

## Context and Problem Statement

Discord servers mix in-character roleplay with out-of-character coordination in the same workspace. The system must extract only `[IC]` content into a public roleplay mirror while guaranteeing that `[OOC]` content is never stored, and must make channel intent unambiguous for both humans and the CLI, including across English and Spanish server locales.

How are channels classified, how does `sync` filter content, and what visibility does the mirror have?

## Decision Drivers

- Absolute exclusion of `[OOC]` content from persisted mirrors.
- Clear, redundant marking visible to humans and machine-readable by `theVoid`.
- Locale-aware notices (`en`/`es`).
- Public mirror by default, with an explicit opt-out for private servers.
- Restricted Discord rooms that invite players nominally without exposing content to `@everyone`.

## Considered Options

1. Single signal: `topic` prefix only.
2. Single signal: pinned notice only.
3. Dual mark: `topic` prefix plus pinned notice in the server locale.

## Decision Outcome

Chosen option 3: every managed channel carries a **dual mark** — a machine-readable prefix in `topic` and a human-readable pinned notice localized to the server locale (`en` or `es`).

### Channel Marking

- `topic` starts with `[IC]` or `[OOC]`.
- A pinned notice announces the channel type in the server's `locale` (`en`/`es`).
- `theVoid` validates that both marks agree; mismatches are reported by `doctor` instead of guessed.

### `[IC]` Channels

- Read by `theVoid sync` using incremental pagination with `after=<last_message_id>`.
- Any message line starting with the `[OOC]` prefix is **discarded in memory** before persistence; it is never written to the mirror.
- Only surviving `[IC]` content is persisted in the mirror repository.

### `[OOC]` Channels

- Ignored 100% by `sync`: the CLI does not fetch or download messages from `[OOC]` channels.
- They remain coordination spaces inside Discord only.

### Mirror Repository

- Naming: `rp-mirror--<server-slug>`.
- Visibility: controlled by manifest field `mirror_visibility: "public" | "private"`, defaulting to `"public"`.
- Public by default matches the 3-layer data model (Discord Server -> RP Mirror -> Public Web/RP Repo) while allowing private servers to opt out.

### Restricted Rooms

Restricted and private rooms are scoped inside Discord with:

- `deny VIEW_CHANNEL` for `@everyone`.
- Explicit allow overwrites for the bot and for each invited guest by member/role.
- Bot overwrite auto-injection per ADR-0001 so the control plane retains access.

## Consequences

### Positive

- `[OOC]` leakage into mirrors is prevented at two layers: channel selection and in-memory line filtering.
- Channel intent is unambiguous for humans (pinned notice) and tooling (`topic` prefix).
- Public mirror default supports discoverability; `private` is a single manifest flag.
- Restricted rooms stay isolated inside Discord.

### Negative

- Mixed `[IC]`/`[OOC]` conversation inside an `[IC]` channel requires users to prefix `[OOC]` lines, which are dropped rather than redirected.
- Pinned notices consume one pinned message per managed channel.
- Locale support is limited to `en` and `es` until additional translations are added.
