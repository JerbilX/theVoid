from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from thevoid.config import Manifest

# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md

MESSAGE_CONTENT_LIMIT = 2000
VALID_LOCALES = ("en", "es")
MESSAGE_TYPES = ("welcome", "area_guide", "notice")

DEFAULT_RANK_SUMMARIES = MappingProxyType(
    {
        "en": (
            "Rank roles and requirements are published by the server staff; the "
            "guild does not grant them lightly."
        ),
        "es": (
            "Los rangos y sus requisitos son publicados por el staff del servidor; "
            "el gremio no los concede a la ligera."
        ),
    }
)

MESSAGE_TEMPLATES = MappingProxyType(
    {
        "en": MappingProxyType(
            {
                "welcome": (
                    "## Welcome to {server_name}\n\n"
                    "{intro}\n\n"
                    "### Rank overview\n"
                    "{ranks}\n\n"
                    "### Channel tags\n"
                    "- `[IC]` channels are in-character spaces: keep roleplay in "
                    "character under the Veil.\n"
                    "- `[OOC]` channels are for out-of-character coordination.\n\n"
                    "Read the pinned guide in each channel before posting."
                ),
                "area_guide": (
                    "## Area guide: {area}\n\n"
                    "{purpose}\n\n"
                    "### Tags and etiquette\n"
                    "- `[IC]` (In-Character): stay in character; every scene is watched "
                    "from the shadows.\n"
                    "- `[OOC]` (Out-Of-Character): coordination, questions and meta discussion.\n\n"
                    "Follow the pinned rules for this area."
                ),
                "notice": "### {title}\n\n{body}",
            }
        ),
        "es": MappingProxyType(
            {
                "welcome": (
                    "## Bienvenido/a a {server_name}\n\n"
                    "{intro}\n\n"
                    "### Resumen de rangos\n"
                    "{ranks}\n\n"
                    "### Etiquetas de canal\n"
                    "- Los canales `[IC]` son espacios en personaje: mantené el roleplay "
                    "en personaje bajo el velo.\n"
                    "- Los canales `[OOC]` son para coordinación fuera de personaje.\n\n"
                    "Leé la guía fijada en cada canal antes de publicar."
                ),
                "area_guide": (
                    "## Guía de área: {area}\n\n"
                    "{purpose}\n\n"
                    "### Etiquetas y convivencia\n"
                    "- `[IC]` (In-Character): mantenete en personaje; cada escena se "
                    "observa desde las sombras.\n"
                    "- `[OOC]` (Out-Of-Character): coordinación, preguntas y charla meta.\n\n"
                    "Seguí las reglas fijadas para esta área."
                ),
                "notice": "### {title}\n\n{body}",
            }
        ),
    }
)


class MessageError(Exception):
    pass


def _optional_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise MessageError(f"{name} must be a non-empty string")
    return value.strip()


def _require_nonempty_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MessageError(f"{name} must be a non-empty string")
    return value.strip()


def validate_message_content(content: Any) -> str:
    if not isinstance(content, str):
        raise MessageError(
            f"message content must be a string, got {type(content).__name__}"
        )
    if not content.strip():
        raise MessageError("message content must be a non-empty string")
    if len(content) > MESSAGE_CONTENT_LIMIT:
        raise MessageError(
            f"message content exceeds Discord's {MESSAGE_CONTENT_LIMIT}-character "
            f"limit ({len(content)} chars)"
        )
    return content


def _validate_message_type(message_type: Any) -> str:
    if not isinstance(message_type, str) or not message_type.strip():
        raise MessageError("message type must be a non-empty string")
    normalized = message_type.strip().lower()
    if normalized not in MESSAGE_TYPES:
        raise MessageError(
            f"unknown message type {message_type!r}; expected one of "
            f"{', '.join(MESSAGE_TYPES)}"
        )
    return normalized


def _validate_locale(locale: Any) -> str:
    if not isinstance(locale, str) or locale not in MESSAGE_TEMPLATES:
        raise MessageError(
            f"unsupported locale {locale!r}; expected one of {', '.join(VALID_LOCALES)}"
        )
    return locale


def _format_ranks(ranks: Any, locale: str) -> str:
    if ranks is None:
        return DEFAULT_RANK_SUMMARIES[locale]
    if isinstance(ranks, str):
        text = ranks.strip()
        if not text:
            raise MessageError("ranks summary must be non-empty when provided")
        return text
    if isinstance(ranks, Mapping):
        entries: list[str] = []
        for raw_key, raw_value in ranks.items():
            if not isinstance(raw_key, str) or not raw_key.strip():
                raise MessageError("rank summary keys must be non-empty strings")
            key = raw_key.strip()
            if raw_value is None:
                entries.append(f"- **{key}**")
                continue
            if not isinstance(raw_value, str):
                raise MessageError(
                    f"rank summary value for {key!r} must be a string"
                )
            description = raw_value.strip()
            entries.append(
                f"- **{key}**: {description}" if description else f"- **{key}**"
            )
        if not entries:
            return DEFAULT_RANK_SUMMARIES[locale]
        return "\n".join(entries)
    if isinstance(ranks, Iterable) and not isinstance(ranks, (bytes, bytearray)):
        entries = []
        for item in ranks:
            if not isinstance(item, str) or not item.strip():
                raise MessageError("rank entries must be non-empty strings")
            entries.append(f"- {item.strip()}")
        if not entries:
            return DEFAULT_RANK_SUMMARIES[locale]
        return "\n".join(entries)
    raise MessageError("ranks must be a string, a mapping or a list of strings")


def render_message(
    message_type: str,
    locale: str,
    *,
    server_name: str | None = None,
    intro: str | None = None,
    ranks: Any = None,
    area: str | None = None,
    purpose: str | None = None,
    title: str | None = None,
    body: str | None = None,
    text: str | None = None,
) -> str:
    kind = _validate_message_type(message_type)
    normalized_locale = _validate_locale(locale)
    if body is not None and text is not None:
        raise MessageError("pass either body or text, not both")

    template = MESSAGE_TEMPLATES[normalized_locale][kind]
    values: dict[str, str] = {}
    if kind == "welcome":
        values["server_name"] = (
            _optional_text(server_name, "server_name")
            or ("este servidor" if normalized_locale == "es" else "this server")
        )
        values["intro"] = _optional_text(intro, "intro") or (
            "Has cruzado el umbral del Vacío. Mantené tu juramento y revisá las "
            "etiquetas de canal y las guías fijadas antes de participar."
            if normalized_locale == "es"
            else "You have crossed into the Void. Keep your oath and review the "
            "channel tags and pinned guides before participating."
        )
        values["ranks"] = _format_ranks(ranks, normalized_locale)
    elif kind == "area_guide":
        values["area"] = (
            _optional_text(area, "area")
            or ("esta área" if normalized_locale == "es" else "this area")
        )
        values["purpose"] = _optional_text(purpose, "purpose") or (
            "Usá esta área según el propósito de su categoría y las reglas fijadas "
            "del gremio."
            if normalized_locale == "es"
            else "Use this area according to its category purpose and the guild's "
            "pinned rules."
        )
    else:
        values["title"] = _optional_text(title, "title") or (
            "Aviso de las sombras" if normalized_locale == "es" else "Notice from the shadows"
        )
        raw_body = body if body is not None else text
        if not isinstance(raw_body, str) or not raw_body.strip():
            raise MessageError("notice message requires a non-empty body")
        values["body"] = raw_body

    rendered = template.format(**values)
    return validate_message_content(rendered)


def _require_channel_for_manifest(
    client: Any, manifest: Manifest, channel_id: str
) -> tuple[dict[str, Any], str]:
    guild_id = str(manifest.guild_id or "").strip()
    if not guild_id:
        raise MessageError(
            f"manifest {manifest.path} is missing 'guild_id'; set it in .thevoid.json "
            "before managing messages"
        )
    channel = client.get_channel(channel_id)
    if not isinstance(channel, dict):
        raise MessageError(f"channel {channel_id} response is not an object")
    channel_guild_id = str(channel.get("guild_id") or "").strip()
    if not channel_guild_id:
        raise MessageError(f"channel {channel_id} response is missing guild_id")
    if channel_guild_id != guild_id:
        raise MessageError(
            f"channel {channel_id} belongs to guild {channel_guild_id}, but manifest "
            f"{manifest.path} declares guild_id {guild_id}"
        )
    return channel, guild_id


def publish_managed_message(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    message_type: str,
    locale: str | None = None,
    message_id: str | None = None,
    dry_run: bool = False,
    server_name: str | None = None,
    intro: str | None = None,
    ranks: Any = None,
    area: str | None = None,
    purpose: str | None = None,
    title: str | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    resolved_locale = manifest.locale if locale is None else locale
    content = render_message(
        message_type,
        resolved_locale,
        server_name=server_name,
        intro=intro,
        ranks=ranks,
        area=area,
        purpose=purpose,
        title=title,
        body=body,
    )
    normalized_channel_id = _require_nonempty_id(channel_id, "channel_id")
    normalized_message_id = (
        _require_nonempty_id(message_id, "message_id")
        if message_id is not None
        else None
    )
    _, guild_id = _require_channel_for_manifest(
        client, manifest, normalized_channel_id
    )

    if normalized_message_id is not None:
        if dry_run:
            action = "would_update"
            updated = False
        else:
            response = client.edit_message(
                normalized_channel_id, normalized_message_id, content
            )
            if not isinstance(response, dict):
                raise MessageError(
                    f"PATCH /channels/{normalized_channel_id}/messages/"
                    f"{normalized_message_id} returned {type(response).__name__}, "
                    "expected an object"
                )
            action = "updated"
            updated = True
        return {
            "guild_id": guild_id,
            "channel_id": normalized_channel_id,
            "message_type": _validate_message_type(message_type),
            "locale": resolved_locale,
            "message_id": normalized_message_id,
            "content": content,
            "dry_run": bool(dry_run),
            "action": action,
            "created": False,
            "updated": updated,
        }

    if dry_run:
        action = "would_publish"
        created_message_id = None
        created = False
    else:
        response = client.create_message(normalized_channel_id, content)
        if not isinstance(response, dict) or not response.get("id"):
            raise MessageError(
                f"POST /channels/{normalized_channel_id}/messages returned no "
                f"message id: {response!r}"
            )
        created_message_id = str(response["id"])
        action = "published"
        created = True
    return {
        "guild_id": guild_id,
        "channel_id": normalized_channel_id,
        "message_type": _validate_message_type(message_type),
        "locale": resolved_locale,
        "message_id": created_message_id,
        "content": content,
        "dry_run": bool(dry_run),
        "action": action,
        "created": created,
        "updated": False,
    }


def list_channel_messages(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    limit: int = 100,
    after: str | None = None,
) -> dict[str, Any]:
    normalized_channel_id = _require_nonempty_id(channel_id, "channel_id")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise MessageError(f"limit must be an integer between 1 and 100, got {limit!r}")
    normalized_after = (
        _require_nonempty_id(after, "after") if after is not None else None
    )
    _, guild_id = _require_channel_for_manifest(
        client, manifest, normalized_channel_id
    )
    raw_messages = client.get_messages(
        normalized_channel_id, after=normalized_after, limit=limit
    )
    if not isinstance(raw_messages, list):
        raise MessageError(
            f"GET /channels/{normalized_channel_id}/messages returned "
            f"{type(raw_messages).__name__}, expected a list"
        )
    messages: list[dict[str, Any]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            raise MessageError(
                f"GET /channels/{normalized_channel_id}/messages returned a "
                "non-object entry"
            )
        message_id = str(item.get("id") or "").strip()
        if not message_id:
            raise MessageError(
                f"GET /channels/{normalized_channel_id}/messages returned a "
                "message without id"
            )
        content = item.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise MessageError(
                f"message {message_id} content must be a string, got "
                f"{type(content).__name__}"
            )
        author = item.get("author")
        if isinstance(author, dict):
            author_info = {
                "id": str(author.get("id") or ""),
                "username": str(author.get("username") or ""),
            }
        else:
            author_info = {"id": "", "username": ""}
        messages.append(
            {
                "id": message_id,
                "content": content,
                "timestamp": item.get("timestamp"),
                "author": author_info,
            }
        )
    return {
        "guild_id": guild_id,
        "channel_id": normalized_channel_id,
        "messages": messages,
        "count": len(messages),
    }


def _normalize_message_ids(message_ids: Any) -> list[str]:
    if message_ids is None:
        raw_ids: list[Any] = []
    elif isinstance(message_ids, str):
        raw_ids = [message_ids]
    else:
        try:
            raw_ids = list(message_ids)
        except TypeError as exc:
            raise MessageError(
                "message_ids must be an iterable of explicit message ID strings"
            ) from exc
    if not raw_ids:
        raise MessageError(
            "delete requires explicit message IDs; blind bulk message deletion is "
            "forbidden (ADR-0005)"
        )
    normalized: list[str] = []
    for raw_id in raw_ids:
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise MessageError(
                "message ID must be a non-empty string; delete requires explicit "
                "message IDs and blind bulk deletion is forbidden (ADR-0005)"
            )
        value = raw_id.strip()
        if value not in normalized:
            normalized.append(value)
    return normalized


def delete_managed_messages(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    message_ids: Any,
    confirm: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    if confirm and dry_run:
        raise MessageError("pass either --confirm or --dry-run, not both")
    if not confirm and not dry_run:
        raise MessageError(
            "refusing to delete messages without confirmation; pass --confirm to "
            "delete or --dry-run to preview"
        )
    normalized_channel_id = _require_nonempty_id(channel_id, "channel_id")
    ids = _normalize_message_ids(message_ids)
    _, guild_id = _require_channel_for_manifest(
        client, manifest, normalized_channel_id
    )
    deleted: list[str] = []
    if not dry_run:
        for message_id in ids:
            client.delete_message(normalized_channel_id, message_id)
            deleted.append(message_id)
    return {
        "guild_id": guild_id,
        "channel_id": normalized_channel_id,
        "message_ids": ids,
        "dry_run": bool(dry_run),
        "confirmed": bool(confirm),
        "would_delete": list(ids) if dry_run else [],
        "deleted": deleted,
    }
