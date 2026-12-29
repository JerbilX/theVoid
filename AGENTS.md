# AGENTS.md — `theVoid`

Producto público (control plane para servidores Discord de rol `[IC]`/`[OOC]`: CLI stdlib-only REST API v10, daemon opcional, ADRs y skill).

## Flujo Git

- Ramas `dev` (integración) y `main` (releases estables).
- Todo cambio requiere Issue + rama efímera desde `origin/dev` (`feat/issue-<id>-<slug>` o `fix/issue-<id>-<slug>`) + PR a `dev` con **Squash Merge**.
- `main` solo recibe *Release PR* (`dev -> main`, Merge Commit) + Tag SemVer bajo orden explícita.

## Frontera de Datos (`ADR-0005`)

# Ref: `docs/adr/0005-rank-visibility-guided-messages-and-private-config.md`

- Prohibido copiar IDs reales (guild/channel/role/message), nombres de servidores, manifiestos `.thevoid.json` o snapshots desde `theVoid-config` hacia código, tests o documentación de `theVoid`.
- Usar siempre placeholders y fixtures sintéticos.

## Referencias Externas

- **Configuración operativa no secreta:** `theVoid-config` (repo privado; manifiestos `servers/<slug>/.thevoid.json`, snapshots estructurales, planes y `ROLLOUT_POLICY.md`).
- **Secretos locales:** `~/.config/thevoid/<slug>.env` (permisos `0600`, estrictamente fuera de Git).
