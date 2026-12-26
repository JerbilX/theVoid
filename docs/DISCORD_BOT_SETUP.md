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

## 3. Default Install Settings (`install_params`)

Under **OAuth2 -> URL Generator** / **Installation -> Default Install Settings**:

- **Scopes:** `bot` and `applications.commands`.
  - `applications.commands` anticipates the Slash Commands planned for `v0.2.0`; including it now avoids a later re-authorization and re-install cycle.
- **Bot Permissions (Least-Privilege bitmask):** select exactly:
  - Manage Channels
  - Manage Roles
  - Manage Messages
  - Manage Threads
  - View Channels
  - Send Messages
  - Send Messages in Threads
  - Embed Links
  - Attach Files
  - Read Message History
  - Change Nickname
  - Send Polls
  - Pin Messages

Equivalent permission integer: `2815042160552976` (computed from named constants in code; see ADR-0001). Do **not** grant `Administrator`.

Save the Default Install Settings so future installs use this contract.

## 4. Install / Re-Authorize the Bot

### First install

1. Generate the install URL from the Developer Portal with the scopes and permissions above.
2. Install the bot into the target server.
3. In Discord **Server Settings -> Roles**, move the bot's role **above** every role it must manage and **below** the owner role.

### Updating permissions later (OAuth2 in-place)

1. Update the permissions in the Portal (or regenerate the URL with the new permission integer) while keeping the same scopes.
2. Open the OAuth2 authorization URL again for the same server and approve. Discord updates the bot's permissions **in place** without removing the bot from the server.
3. If Discord does not apply the update (for example after a role reset), remove the bot and re-install it with the updated URL, then re-check its role position.

## 5. Role Hierarchy and Anti-Lockout

- The bot role must sit above the roles it needs to manage (`Manage Roles` cannot grant or edit roles positioned above itself).
- Keep the `owner_id` break-glass account as the sole human `Administrator`.
- Operators use `theVoid` and do not hold `Administrator`.
- Run `theVoid doctor` after any Portal or role change. Only proceed to remove the human `Administrator` path once `doctor` certifies permissions, intents, REST member audit, and hierarchy.
- Run `theVoid bot-profile` to persist/verify the bot profile expected by the control plane.

## 6. Reference

- ADR-0001: `docs/adr/0001-least-privilege-discord-control-plane.md`
- ADR-0002: `docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md`
- ADR-0003: `docs/adr/0003-skill-cli-self-bootstrap.md`
