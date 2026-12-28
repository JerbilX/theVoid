# Maintenance Mode

`theVoid maintenance on` enables a reversible, server-wide read-only mode:

- Saves an exact snapshot of every channel's `permission_overwrites` to `~/.local/state/thevoid/<slug>/maintenance_snapshot.json` (or `$XDG_STATE_HOME/thevoid/<slug>/maintenance_snapshot.json`), using a `0700` directory and `0600` file. Never stored inside the repository.
- Denies `SEND_MESSAGES`, `SEND_MESSAGES_IN_THREADS`, `CREATE_PUBLIC_THREADS`, `CREATE_PRIVATE_THREADS` and `ADD_REACTIONS` for `@everyone` and manifest rank roles on text, voice, category and forum channels, excluding the dedicated Admin role (`--admin-role`) and preserving the bot overwrite (ADR-0001).
- Ensures a top-level `#server-status` text channel with an `[OOC]` descriptive topic and read-only permissions, then publishes a localized (en/es) maintenance notice.
- `theVoid maintenance off` restores every channel's exact saved `permission_overwrites`, announces the end in `#server-status`, and deletes the snapshot only after every restore succeeds.

`--dry-run` plans the operation without writing/deleting the snapshot or mutating Discord. `--state-dir` overrides the local state directory for tests/overrides.

## Known Discord Limitations

1. Denying `SEND_MESSAGES` blocks new messages, thread replies and thread creation, but Discord does not prevent users from editing messages they already sent.
2. Discord does not expose per-user read receipts or ACK events, so `#server-status` remains a visible top-level channel that is read-only for `@everyone` and rank roles rather than privately hidden.
3. `PIN_MESSAGES` is not required or requested: the maintenance state is communicated through the `#server-status` topic/description, keeping `LEAST_PRIVILEGE` at `292393413648` without expanding ADR-0001. No message pinning is performed.
