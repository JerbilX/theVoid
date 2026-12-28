# Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
from __future__ import annotations

import asyncio
from typing import Any, MutableMapping, Sequence

from thevoid.changelog_log import ChangelogLogError, ChangelogLogger
from thevoid.channels import (
    ChannelError,
    create_managed_channel,
    grant_access,
    parse_topic_mark,
)
from thevoid.config import VALID_COMMANDS
from thevoid.discord_client import DiscordAPIError
from thevoid.profile_claim import (
    ProfileClaimError,
    normalize_message_id,
    resolve_claim_content,
    split_content_blocks,
)
from thevoid.permissions import (
    ADMINISTRATOR,
    MANAGE_CHANNELS,
    MANAGE_ROLES,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)

APPLICATION_COMMAND = 2
CHAT_INPUT = 1
SUB_COMMAND = 1
STRING = 3
BOOLEAN = 5
USER = 6
CHANNEL = 7
CHANNEL_MESSAGE_WITH_SOURCE = 4
DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE = 5
EPHEMERAL_FLAG = 64
GUILD_TEXT_CHANNEL_TYPE = 0

INVITE_OVERWRITE_ALLOW = VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY
OPERATOR_PERMISSION_BITS = ADMINISTRATOR | MANAGE_CHANNELS | MANAGE_ROLES

SUPPORTED_LOCALES = ("en", "es")
DEFAULT_TEMPLATE_KEYS = ("scene", "tavern", "plot")


class SlashCommandError(Exception):
    pass


_COMMAND_TEXT = {
    "en": {
        "create": {
            "description": "Create a managed [IC] roleplay channel in the shadows",
            "name": "Name of the new [IC] roleplay channel",
            "template": "Thematic channel template",
            "restricted": "Restrict visibility to invited players",
            "topic": "Optional channel topic",
            "templates": {
                "scene": "Scene",
                "tavern": "Tavern",
                "plot": "Plot",
            },
        },
        "invite": {
            "description": "Summon a player into a restricted [IC] channel",
            "user": "Member to grant access",
            "channel": "Restricted [IC] channel (defaults to this channel)",
        },
        "profile": {
            "description": "Manage migrated character profiles",
            "claim": {
                "description": "Claim cleaned text from a migrated profile as your own",
                "message_id": "ID of the migrated character-profiles thread or message",
            },
        },
    },
    "es": {
        "create": {
            "description": "Forja un canal de rol [IC] gestionado en las sombras",
            "name": "Nombre del nuevo canal [IC]",
            "template": "Plantilla temática del canal",
            "restricted": "Restringe la visibilidad a jugadores invitados",
            "topic": "Tema opcional del canal",
            "templates": {
                "scene": "Escena",
                "tavern": "Taberna",
                "plot": "Trama",
            },
        },
        "invite": {
            "description": "Convoca a un jugador a un canal [IC] restringido",
            "user": "Miembro al que otorgar acceso",
            "channel": "Canal [IC] restringido (por defecto, este canal)",
        },
        "profile": {
            "description": "Gestiona perfiles de personaje migrados",
            "claim": {
                "description": "Reclama el texto limpio de un perfil migrado como propio",
                "message_id": "ID del hilo o mensaje migrado en character-profiles",
            },
        },
    },
}


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SlashCommandError(f"{name} must be a non-empty string")
    return value


def _require_locale(locale: Any) -> str:
    if not isinstance(locale, str) or locale not in _COMMAND_TEXT:
        raise SlashCommandError(
            f"unsupported locale {locale!r}; expected one of {SUPPORTED_LOCALES}"
        )
    return locale


def _template_choices(locale: str, template_keys: Sequence[str]) -> list[dict[str, str]]:
    if (
        isinstance(template_keys, str)
        or not isinstance(template_keys, Sequence)
        or not template_keys
    ):
        raise SlashCommandError("template_keys must be a non-empty sequence of strings")
    labels = _COMMAND_TEXT[locale]["create"]["templates"]
    choices: list[dict[str, str]] = []
    for key in template_keys:
        if not isinstance(key, str) or not key.strip():
            raise SlashCommandError("template_keys entries must be non-empty strings")
        normalized = key.strip()
        label = labels.get(normalized, normalized.replace("_", " ").title())
        choices.append({"name": label, "value": normalized})
    return choices


def _normalize_enabled_commands(enabled_commands: Any) -> tuple[str, ...]:
    if enabled_commands is None:
        return ()
    if isinstance(enabled_commands, (str, bytes)) or not isinstance(enabled_commands, Sequence):
        raise SlashCommandError(
            "enabled_commands must be a sequence of command names "
            f"(allowed: {', '.join(VALID_COMMANDS)}), got {type(enabled_commands).__name__}"
        )
    normalized: list[str] = []
    for index, entry in enumerate(enabled_commands):
        if not isinstance(entry, str):
            raise SlashCommandError(
                f"enabled_commands[{index}] must be a string, got {type(entry).__name__}"
            )
        command = entry.strip()
        if command not in VALID_COMMANDS:
            raise SlashCommandError(
                f"unknown command {entry!r} in enabled_commands[{index}]; "
                f"allowed: {', '.join(VALID_COMMANDS)}"
            )
        normalized.append(command)
    return tuple(dict.fromkeys(normalized))


def build_command_schemas(
    locale: str,
    *,
    template_keys: Sequence[str] = DEFAULT_TEMPLATE_KEYS,
    enabled_commands: Sequence[str] = (),
) -> list[dict[str, Any]]:
    locale = _require_locale(locale)
    enabled = set(_normalize_enabled_commands(enabled_commands))
    create = _COMMAND_TEXT[locale]["create"]
    invite = _COMMAND_TEXT[locale]["invite"]
    profile = _COMMAND_TEXT[locale]["profile"]
    all_schemas = (
        {
            "name": "create",
            "description": create["description"],
            "type": CHAT_INPUT,
            "options": [
                {
                    "name": "name",
                    "description": create["name"],
                    "type": STRING,
                    "required": True,
                },
                {
                    "name": "template",
                    "description": create["template"],
                    "type": STRING,
                    "required": False,
                    "choices": _template_choices(locale, template_keys),
                },
                {
                    "name": "restricted",
                    "description": create["restricted"],
                    "type": BOOLEAN,
                    "required": False,
                },
                {
                    "name": "topic",
                    "description": create["topic"],
                    "type": STRING,
                    "required": False,
                },
            ],
        },
        {
            "name": "invite",
            "description": invite["description"],
            "type": CHAT_INPUT,
            "options": [
                {
                    "name": "user",
                    "description": invite["user"],
                    "type": USER,
                    "required": True,
                },
                {
                    "name": "channel",
                    "description": invite["channel"],
                    "type": CHANNEL,
                    "required": False,
                    "channel_types": [GUILD_TEXT_CHANNEL_TYPE],
                },
            ],
        },
        # Discord API v10 does not allow creating a forum thread with another
        # user's ID as owner_id (a bot can only own threads it creates). The
        # claim subcommand therefore returns cleaned content ephemerally so the
        # invoking user can publish a post natively owned by them.
        {
            "name": "profile",
            "description": profile["description"],
            "type": CHAT_INPUT,
            "options": [
                {
                    "name": "claim",
                    "description": profile["claim"]["description"],
                    "type": SUB_COMMAND,
                    "options": [
                        {
                            "name": "message_id",
                            "description": profile["claim"]["message_id"],
                            "type": STRING,
                            "required": True,
                        },
                    ],
                },
            ],
        },
    )
    return [schema for schema in all_schemas if schema["name"] in enabled]


def _clean_id(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SlashCommandError(f"{name} must be a string")
    cleaned = value.strip()
    return cleaned or None


def _resolve_application_id(
    client: Any,
    manifest: Any,
    credentials: Any,
    application_id: str | None,
) -> str:
    candidates = (
        _clean_id(application_id, "application_id"),
        _clean_id(
            getattr(credentials, "client_id", None) if credentials is not None else None,
            "credentials.client_id",
        ),
        _clean_id(getattr(manifest, "client_id", None), "manifest.client_id"),
    )
    for candidate in candidates:
        if candidate:
            return candidate
    application = client.get_current_application()
    if not isinstance(application, dict):
        raise SlashCommandError("GET /applications/@me did not return a JSON object")
    fallback = _clean_id(application.get("id"), "application.id")
    if not fallback:
        raise SlashCommandError(
            "cannot resolve application_id; pass --client-id, set 'client_id' in "
            ".thevoid.json or DISCORD_CLIENT_ID in <slug>.env"
        )
    return fallback


def sync_guild_commands(
    client: Any,
    manifest: Any,
    *,
    credentials: Any = None,
    application_id: str | None = None,
) -> list[dict[str, Any]]:
    guild_id = _clean_id(getattr(manifest, "guild_id", None), "manifest.guild_id")
    if not guild_id:
        raise SlashCommandError(
            "manifest is missing 'guild_id'; set the guild snowflake in .thevoid.json"
        )
    schemas = build_command_schemas(
        getattr(manifest, "locale", None),
        enabled_commands=getattr(manifest, "enabled_commands", ()),
    )
    resolved_application_id = _resolve_application_id(
        client, manifest, credentials, application_id
    )
    return client.bulk_overwrite_guild_commands(
        resolved_application_id, guild_id, schemas
    )


def reply_ephemeral(
    client: Any,
    *,
    interaction_id: str,
    interaction_token: str,
    content: str,
) -> Any:
    _require_text(interaction_id, "interaction_id")
    _require_text(interaction_token, "interaction_token")
    _require_text(content, "content")
    payload = {
        "type": CHANNEL_MESSAGE_WITH_SOURCE,
        "data": {"content": content, "flags": EPHEMERAL_FLAG},
    }
    return client.create_interaction_response(
        interaction_id, interaction_token, payload
    )


def defer_ephemeral(
    client: Any,
    *,
    interaction_id: str,
    interaction_token: str,
) -> Any:
    _require_text(interaction_id, "interaction_id")
    _require_text(interaction_token, "interaction_token")
    payload = {
        "type": DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
        "data": {"flags": EPHEMERAL_FLAG},
    }
    return client.create_interaction_response(
        interaction_id, interaction_token, payload
    )


def edit_deferred_response(
    client: Any,
    *,
    application_id: str,
    interaction_token: str,
    content: str,
) -> dict[str, Any]:
    _require_text(application_id, "application_id")
    _require_text(interaction_token, "interaction_token")
    _require_text(content, "content")
    return client.edit_original_interaction_response(
        application_id, interaction_token, {"content": content}
    )


def send_ephemeral_followup(
    client: Any,
    *,
    application_id: str,
    interaction_token: str,
    content: str,
) -> dict[str, Any]:
    _require_text(application_id, "application_id")
    _require_text(interaction_token, "interaction_token")
    _require_text(content, "content")
    payload = {"content": content, "flags": EPHEMERAL_FLAG}
    return client.create_followup_message(application_id, interaction_token, payload)


# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

_HANDLER_TEXT = {
    "en": {
        "unknown_command": "Unsupported command '/{name}'.",
        "disabled_command": "Command '/{name}' is disabled in this server.",
        "missing_invoker": "Could not identify the invoking user.",
        "create_missing_name": "Missing required option 'name'.",
        "create_ok": (
            "Sealed {mode} [IC] channel <#{channel_id}> "
            "(template: `{template}`)."
        ),
        "mode_public": "public",
        "mode_restricted": "restricted",
        "invite_missing_user": "Missing required option 'user'.",
        "invite_missing_channel": "Could not determine the target [IC] channel.",
        "invite_denied": (
            "The shadows deny this invitation: only the room creator or an "
            "authorized operator may invite players to <#{channel_id}>."
        ),
        "invite_not_ic": "Channel <#{channel_id}> is not a managed [IC] text channel.",
        "invite_ok": (
            "The Veil grants <@{user_id}> access to <#{channel_id}>."
        ),
        "profile_missing_message_id": "Missing required option 'message_id'.",
        "profile_invalid_message_id": (
            "Invalid message_id format: expected a numeric Discord ID."
        ),
        "profile_forum_not_found": (
            "Forum 'character-profiles' was not found in this server."
        ),
        "profile_forum_ambiguous": (
            "Multiple 'character-profiles' forums were found in this server; "
            "expected exactly one."
        ),
        "profile_outside_forum": (
            "The provided ID does not belong to the 'character-profiles' forum."
        ),
        "profile_not_found": (
            "No migrated message or thread with ID `{message_id}` was found in "
            "'character-profiles'."
        ),
        "profile_access_denied": (
            "Cannot access 'character-profiles' or the target thread due to "
            "missing permissions."
        ),
        "profile_empty_content": (
            "The migrated message has no claimable content after removing headers."
        ),
        "error_api": "Discord API error while executing '/{command}': {detail}",
        "error_validation": "Cannot execute '/{command}': {detail}",
        "error_changelog": (
            "Action completed but the #changelog log for '/{command}' failed: {detail}"
        ),
        "error_unexpected": "Unexpected error while executing '/{command}'.",
    },
    "es": {
        "unknown_command": "Comando no soportado '/{name}'.",
        "disabled_command": "El comando '/{name}' está deshabilitado en este servidor.",
        "missing_invoker": "No se pudo identificar al usuario invocador.",
        "create_missing_name": "Falta la opción obligatoria 'name'.",
        "create_ok": (
            "Se selló el canal [IC] {mode} <#{channel_id}> "
            "(plantilla: `{template}`)."
        ),
        "mode_public": "público",
        "mode_restricted": "restringido",
        "invite_missing_user": "Falta la opción obligatoria 'user'.",
        "invite_missing_channel": "No se pudo determinar el canal [IC] destino.",
        "invite_denied": (
            "Las sombras niegan esta invitación: solo el creador de la sala o un "
            "operador autorizado puede invitar jugadores a <#{channel_id}>."
        ),
        "invite_not_ic": "El canal <#{channel_id}> no es un canal de texto [IC] gestionado.",
        "invite_ok": (
            "El Velo otorga acceso a <@{user_id}> en <#{channel_id}>."
        ),
        "profile_missing_message_id": "Falta la opción obligatoria 'message_id'.",
        "profile_invalid_message_id": (
            "Formato de message_id inválido: se esperaba un ID numérico de Discord."
        ),
        "profile_forum_not_found": (
            "No se encontró el foro 'character-profiles' en este servidor."
        ),
        "profile_forum_ambiguous": (
            "Se encontraron varios foros 'character-profiles' en este servidor; "
            "se esperaba exactamente uno."
        ),
        "profile_outside_forum": (
            "El ID indicado no pertenece al foro 'character-profiles'."
        ),
        "profile_not_found": (
            "No se encontró un mensaje o hilo migrado con ID `{message_id}` en "
            "'character-profiles'."
        ),
        "profile_access_denied": (
            "No se puede acceder a 'character-profiles' ni al hilo indicado por "
            "falta de permisos."
        ),
        "profile_empty_content": (
            "El mensaje migrado no tiene contenido reclamable tras limpiar los "
            "encabezados."
        ),
        "error_api": "Error de la API de Discord al ejecutar '/{command}': {detail}",
        "error_validation": "No se pudo ejecutar '/{command}': {detail}",
        "error_changelog": (
            "La acción se completó pero falló el registro de #changelog para "
            "'/{command}': {detail}"
        ),
        "error_unexpected": "Error inesperado al ejecutar '/{command}'.",
    },
}


def _handler_messages(locale: Any) -> dict[str, str]:
    key = locale if isinstance(locale, str) and locale in _HANDLER_TEXT else "en"
    return _HANDLER_TEXT[key]


def _redact_secrets(text: str, *secrets: str | None) -> str:
    result = text
    for secret in secrets:
        if isinstance(secret, str) and secret:
            result = result.replace(secret, "[REDACTED]")
    return result


def _extract_options(data: dict[str, Any]) -> dict[str, Any]:
    raw_options = data.get("options")
    if not isinstance(raw_options, list):
        return {}
    options: dict[str, Any] = {}
    for entry in raw_options:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            options[entry["name"]] = entry.get("value")
    return options


def _extract_profile_claim_options(data: dict[str, Any]) -> dict[str, Any]:
    raw_options = data.get("options")
    if raw_options is None:
        raise SlashCommandError("missing subcommand 'claim' for /profile")
    if not isinstance(raw_options, list):
        raise SlashCommandError(
            f"interaction.data.options must be a list, got {type(raw_options).__name__}"
        )
    subcommands = []
    for entry in raw_options:
        if not isinstance(entry, dict):
            raise SlashCommandError("interaction.data.options entries must be objects")
        if entry.get("type") == SUB_COMMAND or (
            entry.get("type") is None and entry.get("name") == "claim"
        ):
            subcommands.append(entry)
    if len(subcommands) != 1:
        raise SlashCommandError("expected exactly one subcommand 'claim' for /profile")
    subcommand = subcommands[0]
    name = subcommand.get("name")
    if not isinstance(name, str) or name.strip().lower() != "claim":
        raise SlashCommandError(
            f"unsupported subcommand {name!r}; expected 'claim'"
        )
    nested = subcommand.get("options")
    if nested is None:
        return {}
    if not isinstance(nested, list):
        raise SlashCommandError(
            f"subcommand options must be a list, got {type(nested).__name__}"
        )
    options: dict[str, Any] = {}
    for entry in nested:
        if not isinstance(entry, dict):
            raise SlashCommandError("subcommand option entries must be objects")
        if isinstance(entry.get("name"), str):
            options[entry["name"]] = entry.get("value")
    return options


def _extract_invoker_id(interaction: dict[str, Any]) -> str | None:
    member = interaction.get("member")
    if isinstance(member, dict):
        user = member.get("user")
        if isinstance(user, dict) and user.get("id"):
            return str(user["id"]).strip() or None
    user = interaction.get("user")
    if isinstance(user, dict) and user.get("id"):
        return str(user["id"]).strip() or None
    return None


def _has_operator_permissions(interaction: dict[str, Any]) -> bool:
    member = interaction.get("member")
    if not isinstance(member, dict):
        return False
    raw_perms = member.get("permissions")
    if raw_perms is None or isinstance(raw_perms, bool):
        return False
    try:
        perms = int(raw_perms)
    except (TypeError, ValueError):
        return False
    return bool(perms & OPERATOR_PERMISSION_BITS)


def _is_authorized_for_invite(
    invoker_id: str,
    channel_id: str,
    interaction: dict[str, Any],
    manifest: Any,
    room_owners: MutableMapping[str, str],
) -> bool:
    owner_id = _clean_id(getattr(manifest, "owner_id", None), "manifest.owner_id")
    if owner_id and invoker_id == owner_id:
        return True
    if room_owners.get(channel_id) == invoker_id:
        return True
    return _has_operator_permissions(interaction)


def _resolve_category_id(manifest: Any, explicit: str | None) -> str | None:
    if explicit is not None:
        return _clean_id(explicit, "category_id")
    raw = getattr(manifest, "raw", None)
    if isinstance(raw, dict):
        for key in ("category_id", "rp_category_id"):
            value = _clean_id(raw.get(key), f"manifest.{key}")
            if value:
                return value
    return None


def _template_default_restricted(template_key: str) -> bool:
    from thevoid.channels import IC_TEMPLATES

    entry = IC_TEMPLATES.get(template_key)
    if isinstance(entry, dict) or hasattr(entry, "get"):
        return bool(entry.get("default_restricted", False))
    return False


def _format_error(
    messages: dict[str, str],
    command: str,
    exc: Exception,
    *secrets: str | None,
) -> str:
    if isinstance(exc, DiscordAPIError):
        detail = _redact_secrets(str(exc), *secrets)
        return messages["error_api"].format(command=command, detail=detail)
    if isinstance(exc, ChangelogLogError):
        detail = _redact_secrets(str(exc), *secrets)
        return messages["error_changelog"].format(command=command, detail=detail)
    if isinstance(exc, (ChannelError, SlashCommandError, ValueError)):
        detail = _redact_secrets(str(exc), *secrets)
        return messages["error_validation"].format(command=command, detail=detail)
    return messages["error_unexpected"].format(command=command)


def _format_profile_error(
    messages: dict[str, str],
    exc: Exception,
    *secrets: str | None,
) -> str:
    if isinstance(exc, ProfileClaimError):
        template = messages.get(f"profile_{exc.code}")
        if template is not None:
            return _redact_secrets(
                template.format(message_id=exc.message_id or "?"), *secrets
            )
        return messages["error_validation"].format(
            command="profile", detail=_redact_secrets(str(exc), *secrets)
        )
    return _format_error(messages, "profile", exc, *secrets)


def _resolve_interaction_app_id(
    interaction: dict[str, Any],
    client: Any,
    manifest: Any,
    credentials: Any,
    application_id: str | None,
) -> str:
    from_payload = _clean_id(interaction.get("application_id"), "interaction.application_id")
    if from_payload:
        return from_payload
    return _resolve_application_id(client, manifest, credentials, application_id)


def _handle_create_interaction(
    client: Any,
    manifest: Any,
    interaction: dict[str, Any],
    *,
    interaction_id: str,
    interaction_token: str,
    application_id: str,
    options: dict[str, Any],
    messages: dict[str, str],
    category_id: str | None,
    room_owners: MutableMapping[str, str],
    bot_token: str | None,
) -> None:
    invoker_id = _extract_invoker_id(interaction)
    if not invoker_id:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["missing_invoker"],
        )
        return

    raw_name = options.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["create_missing_name"],
        )
        return

    raw_template = options.get("template")
    template_key = raw_template.strip() if isinstance(raw_template, str) and raw_template.strip() else "scene"
    raw_restricted = options.get("restricted")
    restricted = raw_restricted if isinstance(raw_restricted, bool) else None
    raw_topic = options.get("topic")
    topic = raw_topic if isinstance(raw_topic, str) else None

    should_restrict = (
        restricted is True
        or (restricted is None and _template_default_restricted(template_key))
    )
    allow_user_ids = (invoker_id,) if should_restrict else ()

    defer_ephemeral(
        client,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
    )

    try:
        resolved_category = _resolve_category_id(manifest, category_id)
        created = create_managed_channel(
            client,
            manifest,
            name=raw_name.strip(),
            mark="ic",
            channel_type="text",
            category_id=resolved_category,
            topic=topic,
            restricted=restricted,
            allow_user_ids=allow_user_ids,
            template=template_key,
        )
        created_id = str(created["id"])
        if should_restrict:
            room_owners[created_id] = invoker_id
        mode = messages["mode_restricted"] if should_restrict else messages["mode_public"]
        content = messages["create_ok"].format(
            mode=mode,
            channel_id=created_id,
            template=template_key,
        )
        ChangelogLogger(client, manifest, command="slash /create").log(
            "channel_created", name=raw_name.strip()
        )
    except Exception as exc:
        content = _format_error(
            messages, "create", exc, bot_token, interaction_token
        )

    edit_deferred_response(
        client,
        application_id=application_id,
        interaction_token=interaction_token,
        content=content,
    )


def _handle_invite_interaction(
    client: Any,
    manifest: Any,
    interaction: dict[str, Any],
    *,
    interaction_id: str,
    interaction_token: str,
    application_id: str,
    options: dict[str, Any],
    messages: dict[str, str],
    room_owners: MutableMapping[str, str],
    bot_token: str | None,
) -> None:
    invoker_id = _extract_invoker_id(interaction)
    if not invoker_id:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["missing_invoker"],
        )
        return

    raw_user = options.get("user")
    target_user_id = str(raw_user).strip() if raw_user is not None else ""
    if not target_user_id:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["invite_missing_user"],
        )
        return

    raw_channel = options.get("channel") or interaction.get("channel_id")
    target_channel_id = str(raw_channel).strip() if raw_channel is not None else ""
    if not target_channel_id:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["invite_missing_channel"],
        )
        return

    if not _is_authorized_for_invite(
        invoker_id, target_channel_id, interaction, manifest, room_owners
    ):
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["invite_denied"].format(channel_id=target_channel_id),
        )
        return

    defer_ephemeral(
        client,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
    )

    try:
        channel = client.get_channel(target_channel_id)
        if (
            not isinstance(channel, dict)
            or int(channel.get("type", -1)) != GUILD_TEXT_CHANNEL_TYPE
            or parse_topic_mark(channel.get("topic")) != "ic"
        ):
            content = messages["invite_not_ic"].format(channel_id=target_channel_id)
        else:
            grant_access(
                client,
                channel_id=target_channel_id,
                user_ids=(target_user_id,),
                allow_bits=INVITE_OVERWRITE_ALLOW,
            )
            content = messages["invite_ok"].format(
                user_id=target_user_id,
                channel_id=target_channel_id,
            )
            ChangelogLogger(client, manifest, command="slash /invite").log(
                "access_granted",
                user=target_user_id,
                channel=target_channel_id,
            )
    except Exception as exc:
        content = _format_error(
            messages, "invite", exc, bot_token, interaction_token
        )

    edit_deferred_response(
        client,
        application_id=application_id,
        interaction_token=interaction_token,
        content=content,
    )


def _handle_profile_interaction(
    client: Any,
    manifest: Any,
    interaction: dict[str, Any],
    *,
    interaction_id: str,
    interaction_token: str,
    application_id: str,
    data: dict[str, Any],
    messages: dict[str, str],
    bot_token: str | None,
) -> None:
    invoker_id = _extract_invoker_id(interaction)
    if not invoker_id:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["missing_invoker"],
        )
        return
    try:
        options = _extract_profile_claim_options(data)
    except SlashCommandError as exc:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["error_validation"].format(
                command="profile", detail=str(exc)
            ),
        )
        return
    raw_message_id = options.get("message_id")
    if raw_message_id is None or (
        isinstance(raw_message_id, str) and not raw_message_id.strip()
    ):
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["profile_missing_message_id"],
        )
        return
    try:
        message_id = normalize_message_id(raw_message_id)
    except ProfileClaimError as exc:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=_format_profile_error(
                messages, exc, bot_token, interaction_token
            ),
        )
        return

    defer_ephemeral(
        client,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
    )
    try:
        cleaned = resolve_claim_content(client, manifest, message_id)
        blocks = split_content_blocks(cleaned)
    except Exception as exc:
        edit_deferred_response(
            client,
            application_id=application_id,
            interaction_token=interaction_token,
            content=_format_profile_error(
                messages, exc, bot_token, interaction_token
            ),
        )
        return
    edit_deferred_response(
        client,
        application_id=application_id,
        interaction_token=interaction_token,
        content=blocks[0],
    )
    for block in blocks[1:]:
        send_ephemeral_followup(
            client,
            application_id=application_id,
            interaction_token=interaction_token,
            content=block,
        )


def handle_interaction(
    client: Any,
    manifest: Any,
    interaction: dict[str, Any],
    *,
    credentials: Any = None,
    application_id: str | None = None,
    category_id: str | None = None,
    room_owners: MutableMapping[str, str] | None = None,
) -> None:
    if not isinstance(interaction, dict):
        raise SlashCommandError("interaction payload must be a JSON object")
    if interaction.get("type") != APPLICATION_COMMAND:
        return

    interaction_id = _require_text(interaction.get("id"), "interaction.id")
    interaction_token = _require_text(interaction.get("token"), "interaction.token")
    data = interaction.get("data")
    if not isinstance(data, dict):
        raise SlashCommandError("interaction payload is missing 'data' object")
    command_name = _require_text(data.get("name"), "interaction.data.name").strip().lower()
    messages = _handler_messages(getattr(manifest, "locale", "en"))
    owners = room_owners if room_owners is not None else {}
    bot_token = getattr(credentials, "bot_token", None) if credentials is not None else None
    options = _extract_options(data)

    if command_name not in VALID_COMMANDS:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["unknown_command"].format(name=command_name),
        )
        return

    enabled = set(_normalize_enabled_commands(getattr(manifest, "enabled_commands", ())))
    if command_name not in enabled:
        reply_ephemeral(
            client,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            content=messages["disabled_command"].format(name=command_name),
        )
        return

    resolved_app_id = _resolve_interaction_app_id(
        interaction, client, manifest, credentials, application_id
    )

    if command_name == "create":
        _handle_create_interaction(
            client,
            manifest,
            interaction,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            application_id=resolved_app_id,
            options=options,
            messages=messages,
            category_id=category_id,
            room_owners=owners,
            bot_token=bot_token,
        )
        return

    if command_name == "profile":
        _handle_profile_interaction(
            client,
            manifest,
            interaction,
            interaction_id=interaction_id,
            interaction_token=interaction_token,
            application_id=resolved_app_id,
            data=data,
            messages=messages,
            bot_token=bot_token,
        )
        return

    _handle_invite_interaction(
        client,
        manifest,
        interaction,
        interaction_id=interaction_id,
        interaction_token=interaction_token,
        application_id=resolved_app_id,
        options=options,
        messages=messages,
        room_owners=owners,
        bot_token=bot_token,
    )


def register_slash_command_handlers(
    gateway: Any,
    client: Any,
    manifest: Any,
    *,
    credentials: Any = None,
    application_id: str | None = None,
    category_id: str | None = None,
    room_owners: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    owners: dict[str, str] | MutableMapping[str, str] = (
        room_owners if room_owners is not None else {}
    )

    async def _on_interaction_create(interaction: dict[str, Any]) -> None:
        await asyncio.to_thread(
            handle_interaction,
            client,
            manifest,
            interaction,
            credentials=credentials,
            application_id=application_id,
            category_id=category_id,
            room_owners=owners,
        )

    gateway.on("INTERACTION_CREATE", _on_interaction_create)
    return owners  # type: ignore[return-value]
