<p align="center">
  <img src="assets/thevoid-logo-512.png" alt="theVoid logo" width="160" />
</p>

# theVoid

Reusable CLI and Antigravity Skill (Ecosystem **Executors** layer) to operate multiple Roleplay Discord servers as a **Control Room** over **Discord REST API v10**, with an optional lightweight Gateway v10 daemon (`theVoid daemon`) for live Slash Commands and server events.

## Architecture

- **Core CLI:** `theVoid` (Python `>=3.11`, stdlib-only, `dependencies = []`)
- **Optional daemon runtime:** `theVoid daemon` (`pip install 'theVoid[daemon]'`, WebSocket transport via `websockets`) implements the lightweight outbound-only Discord Gateway v10 loop from `docs/adr/0004-lightweight-gateway-daemon-runtime.md` while keeping the base CLI dependency-free.
- **Skill:** `skill/theVoid/SKILL.md`
- **Multi-server by design:** Public per-server manifest `.thevoid.json` (no secrets), credentials stored in `~/.config/thevoid/<server-slug>.env` (`0600`), local CLI state in `~/.local/state/thevoid/`.
- **3-Layer Data Model:** Live Discord Server -> `[IC]` Roleplay Mirror (`JerbilX/rp-mirror--<server-slug>`, public by default) -> Public Web/RP Repo.

## Installation

```bash
pip install -e .
theVoid --version
# Optional daemon runtime (Gateway v10):
pip install -e '.[daemon]'
```

## Quick Start

1. Follow `docs/DISCORD_BOT_SETUP.md` to configure the bot in the Discord Developer Portal (`Public Bot = OFF`, Privileged Intents ON, `scopes: ["bot", "applications.commands"]`, Least-Privilege bitmask `2815145239768080`).
2. Run `theVoid status --json` to inspect existing manifests, credentials, and mirror status.
3. Bootstrap a server with `theVoid init`, verify with `theVoid doctor`, and manage bot identity with `theVoid bot-profile`.
4. Operate channels, restricted room access, and `[IC]` mirrors via `theVoid channel`, `theVoid access`, `theVoid sync`, and `theVoid mirror-sync`.
5. Register guild-scoped `/create`, `/invite`, and `/profile claim` Slash Commands (localized from the manifest `locale`, `en`/`es`) with `theVoid commands sync [--client-id <application-id>]` (bulk overwrite, safe to re-run).
6. Run the optional live Gateway runtime (requires `theVoid[daemon]`) with `theVoid daemon`; it reuses the same manifest and `0600` credential file and traps `SIGTERM`/`SIGINT` for a clean shutdown.

## Documentation

- [docs/ROADMAP.md](docs/ROADMAP.md) — Product vision and milestones (`v0.1.0`–`v0.6.0`).
- [docs/DISCORD_BOT_SETUP.md](docs/DISCORD_BOT_SETUP.md) — Official Discord Developer Portal checklist.
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md) — Reversible maintenance mode (`theVoid maintenance on|off`) and known Discord limitations.
- [docs/REFERENCES.md](docs/REFERENCES.md) — Evaluated external Discord frameworks/bots kept for future reference.
- [docs/adr/](docs/adr/) — Architecture Decision Records (`0001`–`0005`).
- [CHANGELOG.md](CHANGELOG.md) — Release history (Keep a Changelog / SemVer).

## Status

`v0.3.0` released (`main` + `dev`). Next milestone: `v0.4.0` (see [docs/ROADMAP.md](docs/ROADMAP.md)).
