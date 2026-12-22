# theVoid

Reusable CLI and Antigravity Skill (Ecosystem **Executors** layer) to operate multiple Roleplay Discord servers as a **Control Room** over **Discord REST API v10** (direct HTTPS, zero persistent WebSockets/daemons).

## Architecture

- **CLI:** `theVoid` (Python `>=3.11`, stdlib-only, `dependencies = []`)
- **Skill:** `skill/theVoid/SKILL.md`
- **Multi-server by design:** Public per-server manifest `.thevoid.json` (no secrets), credentials stored in `~/.config/thevoid/<server-slug>.env` (`0600`), local CLI state in `~/.local/state/thevoid/`.
- **3-Layer Data Model:** Live Discord Server -> `[IC]` Roleplay Mirror (`JerbilX/rp-mirror--<server-slug>`, public by default) -> Public Web/RP Repo.

## Installation

```bash
pip install -e .
theVoid --version
```

## Quick Start

1. Follow `docs/DISCORD_BOT_SETUP.md` to configure the bot in the Discord Developer Portal (`Public Bot = OFF`, Privileged Intents ON, `scopes: ["bot", "applications.commands"]`, Least-Privilege bitmask `292393413648`).
2. Run `theVoid status --json` to inspect existing manifests, credentials, and mirror status.
3. Bootstrap a server with `theVoid init`, verify with `theVoid doctor`, and manage bot identity with `theVoid bot-profile`.
4. Operate channels, restricted room access, and `[IC]` mirrors via `theVoid channel`, `theVoid access`, `theVoid sync`, and `theVoid mirror-sync`.

## Documentation

- [docs/ROADMAP.md](docs/ROADMAP.md) — Product vision and milestones (`v0.1.0`–`v0.5.0`).
- [docs/DISCORD_BOT_SETUP.md](docs/DISCORD_BOT_SETUP.md) — Official Discord Developer Portal checklist.
- [docs/adr/](docs/adr/) — Architecture Decision Records (`0001`–`0003`).
- [CHANGELOG.md](CHANGELOG.md) — Release history (Keep a Changelog / SemVer).

## Status

`v0.1.0` released (`main` + `dev`). Next milestone: `v0.2.0` (see [docs/ROADMAP.md](docs/ROADMAP.md)).
