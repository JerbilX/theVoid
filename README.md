# theVoid

Reusable CLI and Antigravity Skill (Ecosystem **Executors** layer) to operate multiple Roleplay Discord servers as a **Control Room** over **Discord REST API v10** (direct HTTPS, zero persistent WebSockets/daemons).

## Architecture

- **CLI:** `theVoid` (Python `>=3.11`, stdlib-only, `dependencies = []`)
- **Skill:** `skill/theVoid/SKILL.md`
- **Multi-server by design:** Public per-server manifest `.thevoid.json` (no secrets), credentials stored in `~/.config/thevoid/<server-slug>.env` (`0600`), local CLI state in `~/.local/state/thevoid/`.
- **3-Layer Data Model:** Live Discord Server -> `[IC]` Roleplay Mirror (`JerbilX/rp-mirror--<server-slug>`, public by default) -> Public Web/RP Repo.

## Status

Repository initialized (`main` + `dev`). Implementation of `v0.1.0` is tracked via GitHub Issues.
