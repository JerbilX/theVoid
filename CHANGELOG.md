# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Expanded `LEAST_PRIVILEGE` permissions bitmask with `CREATE_PUBLIC_THREADS` and `CREATE_PRIVATE_THREADS` (`2815145239768080`) so `READ_ONLY_DENY` and `#changelog` overwrites succeed even when `@everyone` disables thread creation (`ADR-0001`).

## [0.3.0] - 2026-12-27

Consolidates milestones `v0.2.0` and `v0.3.0` from `dev` into a single stable release on `main`.

### Added

- Lightweight Discord Gateway v10 daemon runtime (`theVoid daemon`, optional `theVoid[daemon]` extra), portable `Dockerfile`, and `docs/DAEMON_SETUP.md` (`ADR-0004`).
- Slash Commands (`/create`, `/invite`) with guild-scoped REST sync, localized schemas (`en`/`es`), and fail-closed per-guild `enabled_commands` allowlist.
- Thematic `[IC]` channel templates.
- Governance updates: `ADR-0005` (rank-based visibility, guided messages, and private config model), `docs/REFERENCES.md`, `docs/MAINTENANCE.md`, branding assets, and Discord role hierarchy documentation.
- Rank roles management (`roles ensure`, persisting created/resolved IDs to `.thevoid.json`, `roles list --all`) and rank-based channel visibility matrix.
- Channel restructuring operations (rename, move, read-only, delete, content copy), including Guild Forum (`type=15`) support and `migrate-forum` for `#character-profiles`.
- Managed guided messages (`en`/`es`) and safe message cleanup helpers.
- Reversible maintenance mode (`maintenance on|off`) with overwrite snapshots.
- Private `[OOC]` `#changelog` channel management and automatic logging of mutating bot actions.
- Read-only structural `snapshot` command and `doctor --json` output flag.
- `bot-profile --avatar` flag to update the bot avatar via Discord REST API v10.
- Expanded `LEAST_PRIVILEGE` permissions bitmask with `ATTACH_FILES`, `SEND_POLLS`, and `PIN_MESSAGES` (`2815042160552976`).
- CI workflows (`check.yml` with concurrency guard and `close-issues-on-dev.yml`).

### Fixed

- Resolved `bot_user_id` before querying guild member in `doctor` and `bot-profile`.
- Allowed missing `install_params` in `doctor` for private bots and surfaced roles blocked by Discord's role hierarchy.
- Hardened role fallback to fail loud, rejected bot role mapping, detected stale rank overwrites, and preserved non-`VIEW_CHANNEL` bits on cleanup.
- Updated and unpinned previous bot notices when channel rename changes taxonomy marks.

## [0.1.0] - 2026-12-21

### Added

- Governance documentation for the `v0.1.0` foundation:
  - `docs/adr/0001-least-privilege-discord-control-plane.md`: Least-Privilege bot role, named-constant bitmask, overwrite auto-injection, Developer Portal contract (anticipating `applications.commands`), and anti-lockout protocol.
  - `docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md`: dual `[IC]`/`[OOC]` marking, `sync` filtering, mirror visibility contract, and restricted room overwrites.
  - `docs/adr/0003-skill-cli-self-bootstrap.md`: inspection-first bootstrap flow with safe `.env` migration and `doctor` gating.
- `docs/DISCORD_BOT_SETUP.md`: step-by-step Discord Developer Portal checklist, OAuth2 in-place permission update procedure, and manual role hierarchy positioning.
- `docs/ROADMAP.md`: product vision and milestones (`v0.1.0`–`v0.5.0`).
- Stdlib-only `theVoid` CLI (`pyproject.toml`, `src/thevoid/`, `tests/`): `status`, `invite-url`, `doctor`, `bot-profile`, `channel`, `access`, `init`, `sync`, and `mirror-sync`.
- Global Antigravity skill `skill/theVoid/SKILL.md` (`name: thevoid`).

[0.3.0]: https://github.com/JerbilX/theVoid/releases/tag/v0.3.0
[0.1.0]: https://github.com/JerbilX/theVoid/releases/tag/v0.1.0
