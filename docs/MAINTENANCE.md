# Maintenance Mode

`theVoid maintenance on` enables a reversible, server-wide read-only mode:

- Saves an exact snapshot of every channel's `permission_overwrites` to `~/.local/state/thevoid/<slug>/maintenance_snapshot.json` (or `$XDG_STATE_HOME/thevoid/<slug>/maintenance_snapshot.json`), using a `0700` directory and `0600` file. Never stored inside the repository.
- Denies `SEND_MESSAGES`, `SEND_MESSAGES_IN_THREADS`, `CREATE_PUBLIC_THREADS`, `CREATE_PRIVATE_THREADS` and `ADD_REACTIONS` for `@everyone` and manifest rank roles on text, voice, category and forum channels, excluding the dedicated Admin role (`--admin-role`) and preserving the bot overwrite (ADR-0001).
- Ensures a top-level text channel named `#notices` for locale `en` or `#avisos` for locale `es`, with an `[OOC]` descriptive topic and read-only permissions, then publishes the localized maintenance notice there.
- `theVoid maintenance off` restores every channel's exact saved `permission_overwrites`, announces the end in the same `#notices`/`#avisos` channel, and deletes the snapshot only after every restore succeeds.
- Existing `#server-status` channels are left untouched: `theVoid` does not delete them or migrate/archive their message history. Deleting a legacy `#server-status` channel is a manual operator action.
- Channel unification reference: `f50d7be8-99a7-416f-a818-5b100d34322b`.

`--dry-run` plans the operation without writing/deleting the snapshot or mutating Discord. `--state-dir` overrides the local state directory for tests/overrides.

## Known Discord Limitations

1. Denying `SEND_MESSAGES` blocks new messages, thread replies and thread creation, but Discord does not prevent users from editing messages they already sent.
2. Discord does not expose per-user read receipts or ACK events, so `#notices`/`#avisos` remains a visible top-level channel that is read-only for `@everyone` and rank roles rather than privately hidden.
3. Maintenance mode does not pin messages: the maintenance state is communicated through the `#notices`/`#avisos` topic/description (the current `LEAST_PRIVILEGE` bitmask is `2815145239768080`, per the addenda in `docs/adr/0001-least-privilege-discord-control-plane.md`).
