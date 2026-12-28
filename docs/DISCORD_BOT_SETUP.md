# Discord Bot Setup

Manual checklist for the Discord Developer Portal and server settings required by `theVoid` (see ADR-0001). Complete these steps when `theVoid doctor` reports pending requirements; `doctor` certifies the result before any human `Administrator` access is retired.

## 1. Application Basics

1. Open the Discord Developer Portal and select the `theVoid` application.
2. Obtain the credentials required by `theVoid` and store them in the per-server credential file (never commit them, never paste real values into docs):
   - **Bot Token:** under **Bot -> Reset Token**, copy the token and store it as `DISCORD_BOT_TOKEN`. `theVoid` authenticates to Discord REST API v10 with this Bot Token.
   - **Application/Client ID:** under **OAuth2** (or **General Information**), copy the Application ID. It identifies the application and builds the OAuth2 install URL; the Client Secret is not required for the REST control-plane flow.
3. Under **Bot**:
   - **Public Bot:** `OFF` (`bot_public == false`). Only the owner may install the bot.

## 2. Privileged Gateway Intents

Under **Bot -> Privileged Gateway Intents**, enable:

- **Message Content Intent = ON** — required to read `[IC]`/`[OOC]` channel text and prefixes (ADR-0002).
- **Server Members Intent = ON** — required for the REST member audit that lists members holding `Administrator` (ADR-0001 anti-lockout).

Save changes after toggling.

## 3. Install Settings (`OAuth2 URL Generator` / `install_params`)

With **Public Bot = OFF** (`bot_public == false`), Discord leaves **Installation -> Install Link** set to **None** ("Private application cannot have a default authorization link") and hides **Default Install Settings**, so `install_params` is absent in `GET /applications/@me`.

Use **OAuth2 -> URL Generator** with:

- **Scopes:** `bot` and `applications.commands`.
  - `applications.commands` anticipates the Slash Commands planned for `v0.2.0`; including it now avoids a later re-authorization and re-install cycle.
- **Bot Permissions (Least-Privilege bitmask):** select exactly:
  - Manage Channels
  - Manage Roles
  - Manage Messages
  - Manage Threads
  - Create Public Threads
  - Create Private Threads
  - View Channels
  - Send Messages
  - Send Messages in Threads
  - Embed Links
  - Attach Files
  - Read Message History
  - Change Nickname
  - Send Polls
  - Pin Messages

Equivalent permission integer: `2815145239768080` (computed from named constants in code; see ADR-0001). Do **not** grant `Administrator`.

When `bot_public == false` and `install_params` is absent, `theVoid doctor` marks `install_scopes` and `install_permissions` as `N/A` (`[PASS]`) and certifies effective permissions via `bot_role_permissions`. If `install_params` is present (legacy config), `doctor` still validates it against the contract above.

## 4. Install / Re-Authorize the Bot

`theVoid` follows a **zero-touch** onboarding principle: installing the bot via OAuth2 (`scopes=bot applications.commands`, `permissions=2815145239768080`) grants every required permission with no further permission setup.

The **single unavoidable manual step on servers with pre-existing roles** is positioning the bot's role in Discord's role hierarchy. This is a hard Discord platform limit:

- On a server with pre-existing roles (including when re-authorizing), Discord always creates or leaves the bot's managed role at the bottom of the hierarchy (just above `@everyone`).
- No bot can raise its own role position or edit roles positioned above it through the Discord API — not even with `Administrator`.
- On a brand-new/empty server, installing the bot first and letting it create roles afterward makes those roles spawn beneath the bot automatically.

### First install

1. Keep **Installation -> Install Link** set to **None** for private bots.
2. Generate the install URL from **OAuth2 -> URL Generator** with `scopes=bot applications.commands` and `permissions=2815145239768080`.
3. Install the bot into the target server.
4. *(Only manual step on servers with pre-existing roles)* In Discord **Server Settings -> Roles**, drag the bot's managed role **once** **above** every role it must manage and **below** the owner role.

> **Do not kick and re-invite the bot to fix role position.** Re-inviting never places the bot role higher in the hierarchy (it always lands just above `@everyone`), and removing the bot can destroy per-member bot overwrites on restricted channels (`ADR-0001`).

### Updating permissions later (OAuth2 in-place)

1. Regenerate the URL in **OAuth2 -> URL Generator** with the updated permission integer while keeping the same scopes (`bot`, `applications.commands`).
2. Open the OAuth2 authorization URL again for the same server and approve. Discord updates the bot's permissions **in place** without removing the bot from the server.
3. Only remove and re-install the bot if Discord fails to apply the permission update (for example after a role reset). Re-installing will **not** raise the role position and may drop per-member overwrites on restricted channels — always drag the bot's role back into place and re-run `theVoid doctor` afterward.

## 5. Role Hierarchy and Anti-Lockout

- The bot role must sit above the roles it needs to manage (`Manage Roles` cannot grant or edit roles positioned above itself).
- Keep the `owner_id` break-glass account as the sole human `Administrator`.
- Operators use `theVoid` and do not hold `Administrator`.
- Run `theVoid doctor` after any Portal or role change. When other roles still sit above the bot role, `role_hierarchy` lists them so you can verify whether they should be dragged below the bot. Only proceed to remove the human `Administrator` path once `doctor` certifies permissions, intents, REST member audit, and hierarchy.
- Run `theVoid bot-profile` to persist/verify the bot profile expected by the control plane.

## 6. Reference

- ADR-0001: `docs/adr/0001-least-privilege-discord-control-plane.md`
- ADR-0002: `docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md`
- ADR-0003: `docs/adr/0003-skill-cli-self-bootstrap.md`
