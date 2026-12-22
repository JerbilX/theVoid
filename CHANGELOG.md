# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

[0.1.0]: https://github.com/JerbilX/theVoid/releases/tag/v0.1.0
