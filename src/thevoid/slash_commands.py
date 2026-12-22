# Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
from __future__ import annotations

from typing import Any, Sequence

CHAT_INPUT = 1
STRING = 3
BOOLEAN = 5
USER = 6
CHANNEL = 7
CHANNEL_MESSAGE_WITH_SOURCE = 4
DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE = 5
EPHEMERAL_FLAG = 64
GUILD_TEXT_CHANNEL_TYPE = 0

SUPPORTED_LOCALES = ("en", "es")
DEFAULT_TEMPLATE_KEYS = ("scene", "tavern", "plot")


class SlashCommandError(Exception):
    pass


_COMMAND_TEXT = {
    "en": {
        "create": {
            "description": "Create a managed [IC] roleplay channel",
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
            "description": "Invite a player to a restricted [IC] channel",
            "user": "Member to grant access",
            "channel": "Restricted [IC] channel (defaults to this channel)",
        },
    },
    "es": {
        "create": {
            "description": "Crea un canal de rol [IC] gestionado",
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
            "description": "Invita a un jugador a un canal [IC] restringido",
            "user": "Miembro al que otorgar acceso",
            "channel": "Canal [IC] restringido (por defecto, este canal)",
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


def build_command_schemas(
    locale: str,
    *,
    template_keys: Sequence[str] = DEFAULT_TEMPLATE_KEYS,
) -> list[dict[str, Any]]:
    locale = _require_locale(locale)
    create = _COMMAND_TEXT[locale]["create"]
    invite = _COMMAND_TEXT[locale]["invite"]
    return [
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
    ]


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
    schemas = build_command_schemas(getattr(manifest, "locale", None))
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
