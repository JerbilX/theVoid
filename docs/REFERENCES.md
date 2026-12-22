# External Discord References

Evaluated third-party Discord frameworks and bots recorded for future architectural or feature reference. None of these are adopted in `theVoid` today: per [ADR-0004](adr/0004-lightweight-gateway-daemon-runtime.md), `theVoid` uses a `stdlib-only` REST v10 CLI plus an optional lightweight Gateway v10 daemon (`websockets`) with `intents = 0`.

> Last reviewed: `2026-12-22` (baseline `theVoid v0.1.0` / `ADR-0004`). Re-verify upstream versions, dependencies, and Discord API compatibility before adopting or referencing any implementation detail.

| Project | Type / Stack | Current Decision | Why Not Adopted Now | When to Revisit / Reference |
| --- | --- | --- | --- | --- |
| [Pycord](https://github.com/Pycord-Development/pycord) | Full Discord bot library (Python, `discord.py` fork) | Not adopted | Same class as rejected *Option 4* in `ADR-0004`: heavy transitive dependencies, voice/cache subsystems we do not need, duplicates `discord_client.py`/`channels.py`/`gateway.py`, and obscures explicit Least-Privilege (`ADR-0001`) and `[OOC]` non-retention (`ADR-0002`) guarantees. | If `theVoid` ever needs **voice/audio**, sharding at large scale, or complex stateful UI components (buttons/modals/paginators) that justify superseding `ADR-0004`. First Python candidate to inspect. |
| [discord.js](https://discord.js.org/) | Full Discord bot library (Node.js / TypeScript) | Not adopted | Would introduce a second runtime (Node.js/npm), splitting or duplicating a Python `>=3.11` control plane with no benefit for the current roadmap. | Only as a reference for Discord API/Gateway design patterns, or if a standalone Node.js/TypeScript Discord project is started outside `theVoid`. |
| [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) | Complete self-hosted multipurpose bot (Python, `discord.py`-based, cog ecosystem) | Not adopted | Monolithic application with its own config, storage, command system, and third-party cogs; conflicts with `theVoid`'s minimal Executor role, `.thevoid.json` / `0600` secret model, and `ADR-0001`/`ADR-0002`/`ADR-0004`. | Never as a base for `theVoid`, but useful as a **separate standalone bot** if generic community features (music, classic moderation, trivia, economy) are wanted without writing or maintaining custom code. Also useful to browse cog ideas for inspiration. |

## Governance Rule

Adopting any of the above inside `theVoid` is an architectural change that must be evaluated by superseding or amending [ADR-0004](adr/0004-lightweight-gateway-daemon-runtime.md) before introducing new dependencies or runtimes.
