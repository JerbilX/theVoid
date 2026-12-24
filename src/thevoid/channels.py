from __future__ import annotations

import json
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from thevoid.config import Manifest
from thevoid.permissions import (
    ADMINISTRATOR,
    BOT_OVERWRITE_ALLOW,
    LEAST_PRIVILEGE,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    VIEW_CHANNEL,
)

# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md

TAG_IC = "[IC]"
TAG_OOC = "[OOC]"
MARK_TAGS = {"ic": TAG_IC, "ooc": TAG_OOC}
CHANNEL_TYPES = {"text": 0, "voice": 2, "category": 4}
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
READ_ONLY_DENY = (
    SEND_MESSAGES
    | SEND_MESSAGES_IN_THREADS
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
)
MESSAGE_CONTENT_LIMIT = 2000
MESSAGES_PAGE_LIMIT = 100

PINNED_NOTICES = {
    "en": {
        "ic": (
            "**[IC] In-Character channel.** Keep roleplay in character. "
            "Lines prefixed with `[OOC]` are discarded from the mirror."
        ),
        "ooc": (
            "**[OOC] Out-Of-Character channel.** Coordination only. "
            "This channel is ignored by the `[IC]` mirror."
        ),
    },
    "es": {
        "ic": (
            "**Canal [IC] (In-Character).** Mantené el roleplay en personaje. "
            "Las líneas con prefijo `[OOC]` se descartan del mirror."
        ),
        "ooc": (
            "**Canal [OOC] (Out-Of-Character).** Solo coordinación. "
            "Este canal es ignorado por el mirror `[IC]`."
        ),
    },
}

IC_TEMPLATE_KEYS = ("scene", "tavern", "plot")
IC_TEMPLATES = MappingProxyType(
    {
        "scene": MappingProxyType(
            {
                "default_restricted": False,
                "topic": MappingProxyType(
                    {
                        "en": "General roleplay scene",
                        "es": "Escena general de rol",
                    }
                ),
                "guide": MappingProxyType(
                    {
                        "en": (
                            "Open scene for shared roleplay; use `[OOC]` for "
                            "out-of-character notes."
                        ),
                        "es": (
                            "Escena abierta para roleplay compartido; usá `[OOC]` "
                            "para notas fuera de personaje."
                        ),
                    }
                ),
            }
        ),
        "tavern": MappingProxyType(
            {
                "default_restricted": False,
                "topic": MappingProxyType(
                    {
                        "en": "Tavern and social meeting point",
                        "es": "Taberna y punto de encuentro social",
                    }
                ),
                "guide": MappingProxyType(
                    {
                        "en": (
                            "Social hub for casual encounters; use `[OOC]` for "
                            "out-of-character coordination."
                        ),
                        "es": (
                            "Punto de encuentro para escenas casuales; usá `[OOC]` "
                            "para coordinación fuera de personaje."
                        ),
                    }
                ),
            }
        ),
        "plot": MappingProxyType(
            {
                "default_restricted": True,
                "topic": MappingProxyType(
                    {
                        "en": "Private plot and closed scene",
                        "es": "Trama privada y escena cerrada",
                    }
                ),
                "guide": MappingProxyType(
                    {
                        "en": (
                            "Closed storyline room for invited players; use `[OOC]` "
                            "for out-of-character coordination."
                        ),
                        "es": (
                            "Sala de trama cerrada para jugadores invitados; usá `[OOC]` "
                            "para coordinación fuera de personaje."
                        ),
                    }
                ),
            }
        ),
    }
)


class ChannelError(Exception):
    pass


def normalize_mark(mark: str) -> str:
    value = mark.strip().lower()
    if value not in MARK_TAGS:
        raise ChannelError(f"invalid mark {mark!r}; expected one of {tuple(MARK_TAGS)}")
    return value


def mark_tag(mark: str) -> str:
    return MARK_TAGS[normalize_mark(mark)]


def apply_mark_to_topic(mark: str, topic: str | None = None) -> str:
    tag = mark_tag(mark)
    base = (topic or "").strip()
    for existing in (TAG_IC, TAG_OOC):
        if base == existing:
            base = ""
            break
        if base.startswith(existing + " "):
            base = base[len(existing):].lstrip()
            break
    marked = f"{tag} {base}".strip() if base else tag
    if len(marked) > 1024:
        raise ChannelError(
            f"marked topic exceeds Discord's 1024-character limit ({len(marked)} chars)"
        )
    return marked


def notice_text(locale: str, mark: str) -> str:
    normalized_mark = normalize_mark(mark)
    if locale not in PINNED_NOTICES:
        raise ChannelError(
            f"unsupported locale {locale!r}; expected one of {tuple(PINNED_NOTICES)}"
        )
    return PINNED_NOTICES[locale][normalized_mark]


def list_ic_templates() -> list[str]:
    return list(IC_TEMPLATES)


def _template_text(
    entry: Mapping[str, Any],
    fields: tuple[str, ...],
    locale: str,
    template_key: str,
) -> str:
    locale_block = entry.get(locale)
    candidates: list[Any] = []
    if isinstance(locale_block, Mapping):
        candidates.extend(
            locale_block[field] for field in fields if field in locale_block
        )
    for field in fields:
        field_block = entry.get(field)
        if isinstance(field_block, Mapping) and locale in field_block:
            candidates.append(field_block[locale])
    for value in candidates:
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ChannelError(
                f"template {template_key!r} field for locale {locale!r} must be a non-empty string"
            )
        return value.strip()
    raise ChannelError(
        f"template {template_key!r} is missing localized content for locale {locale!r}"
    )


def resolve_ic_template(
    template_key: str,
    locale: str,
    *,
    topic: str | None = None,
    templates: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(template_key, str) or not template_key.strip():
        raise ChannelError("template key must be a non-empty string")
    if not isinstance(locale, str) or locale not in PINNED_NOTICES:
        raise ChannelError(
            f"unsupported locale {locale!r}; expected one of {tuple(PINNED_NOTICES)}"
        )
    catalog = IC_TEMPLATES if templates is None else templates
    if not isinstance(catalog, Mapping):
        raise ChannelError("templates must be a mapping of template keys to definitions")
    key = template_key.strip()
    if key not in catalog:
        raise ChannelError(
            f"unknown IC template {template_key!r}; expected one of {tuple(catalog)}"
        )
    entry = catalog[key]
    if not isinstance(entry, Mapping):
        raise ChannelError(f"IC template {key!r} must be a mapping")
    default_restricted = entry.get("default_restricted", False)
    if not isinstance(default_restricted, bool):
        raise ChannelError(
            f"IC template {key!r} default_restricted must be a boolean"
        )
    context = _template_text(entry, ("topic", "context"), locale, key)
    guide = _template_text(entry, ("guide", "notice"), locale, key)
    if topic is not None and not isinstance(topic, str):
        raise ChannelError("channel topic must be a string")
    custom_topic = (topic or "").strip()
    combined_topic = f"{context} — {custom_topic}" if custom_topic else context
    return {
        "topic": apply_mark_to_topic("ic", combined_topic),
        "notice": f"{notice_text(locale, 'ic')} {guide}",
        "default_restricted": default_restricted,
    }


def parse_topic_mark(topic: str | None) -> str | None:
    if not topic:
        return None
    for mark, tag in MARK_TAGS.items():
        if topic == tag or topic.startswith(tag + " "):
            return mark
    return None


def _overwrite_key(overwrite: dict[str, Any]) -> tuple[str, int]:
    try:
        target_id = str(overwrite["id"])
        target_type = int(overwrite.get("type", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise ChannelError(f"malformed permission overwrite: {overwrite!r}") from exc
    return target_id, target_type


def normalize_overwrites(overwrites: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for overwrite in overwrites or []:
        target_id, target_type = _overwrite_key(overwrite)
        try:
            allow = int(overwrite.get("allow", 0) or 0)
            deny = int(overwrite.get("deny", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise ChannelError(
                f"invalid bitmask in permission overwrite for {target_id}: {overwrite!r}"
            ) from exc
        result.append(
            {
                "id": target_id,
                "type": target_type,
                "allow": str(allow),
                "deny": str(deny),
            }
        )
    return result


def upsert_overwrite(
    overwrites: list[dict[str, Any]],
    target_id: str,
    target_type: int,
    *,
    allow_add: int = 0,
    allow_remove: int = 0,
    deny_add: int = 0,
    deny_remove: int = 0,
    remove_if_empty: bool = False,
) -> list[dict[str, Any]]:
    normalized = normalize_overwrites(overwrites)
    key = (str(target_id), int(target_type))
    updated: list[dict[str, Any]] = []
    found = False
    for overwrite in normalized:
        if _overwrite_key(overwrite) != key:
            updated.append(overwrite)
            continue
        found = True
        allow = int(overwrite["allow"])
        deny = int(overwrite["deny"])
        allow = (allow | allow_add) & ~allow_remove
        deny = (deny | deny_add) & ~deny_remove
        if remove_if_empty and allow == 0 and deny == 0:
            continue
        updated.append(
            {
                "id": overwrite["id"],
                "type": overwrite["type"],
                "allow": str(allow),
                "deny": str(deny),
            }
        )
    if not found:
        allow = allow_add & ~allow_remove
        deny = deny_add & ~deny_remove
        if not (remove_if_empty and allow == 0 and deny == 0):
            updated.append(
                {
                    "id": str(target_id),
                    "type": int(target_type),
                    "allow": str(allow),
                    "deny": str(deny),
                }
            )
    return updated


def ensure_bot_overwrite(
    overwrites: list[dict[str, Any]], bot_user_id: str
) -> list[dict[str, Any]]:
    return upsert_overwrite(
        overwrites,
        bot_user_id,
        1,
        allow_add=BOT_OVERWRITE_ALLOW,
        deny_remove=BOT_OVERWRITE_ALLOW,
    )


def _bot_user_id(client: Any) -> str:
    user = client.get_current_user()
    if not isinstance(user, dict) or not user.get("id"):
        raise ChannelError("GET /users/@me returned no bot user id")
    return str(user["id"])


def _channel_id_from_response(channel: dict[str, Any]) -> str:
    if not isinstance(channel, dict) or not channel.get("id"):
        raise ChannelError(f"Discord channel response has no id: {channel!r}")
    return str(channel["id"])


def _publish_pinned_notice(
    client: Any,
    channel_id: str,
    locale: str,
    mark: str,
    *,
    notice: str | None = None,
) -> None:
    text = notice if notice is not None else notice_text(locale, mark)
    message = client.create_message(channel_id, text)
    if not isinstance(message, dict) or not message.get("id"):
        raise ChannelError(
            f"pinned notice creation for channel {channel_id} returned no message id: {message!r}"
        )
    client.pin_message(channel_id, str(message["id"]))


def _tagged_name(name: str, mark: str) -> str:
    if not name or not name.strip():
        raise ChannelError("channel name must be a non-empty string")
    tag = mark_tag(mark)
    base = name.strip()
    for existing in (TAG_IC, TAG_OOC):
        if base == existing:
            base = ""
            break
        if base.startswith(existing + " "):
            base = base[len(existing):].lstrip()
            break
    tagged = f"{tag} {base}".strip() if base else tag
    if len(tagged) > 100:
        raise ChannelError(
            f"marked channel name exceeds Discord's 100-character limit ({len(tagged)} chars)"
        )
    return tagged


def create_managed_channel(
    client: Any,
    manifest: Manifest,
    *,
    name: str,
    mark: str,
    channel_type: str = "text",
    category_id: str | None = None,
    topic: str | None = None,
    restricted: bool | None = None,
    allow_user_ids: Iterable[str] = (),
    template: str | None = None,
    templates: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    guild_id = manifest.guild_id
    if not guild_id:
        raise ChannelError(
            "manifest is missing 'guild_id'; set it in .thevoid.json before creating channels"
        )
    if not name or not name.strip():
        raise ChannelError("channel name must be a non-empty string")
    normalized_mark = normalize_mark(mark)
    normalized_type = channel_type.strip().lower()
    if normalized_type not in CHANNEL_TYPES:
        raise ChannelError(
            f"unsupported channel type {channel_type!r}; expected one of {tuple(CHANNEL_TYPES)}"
        )
    resolved_template: dict[str, Any] | None = None
    if template is not None:
        if normalized_mark != "ic":
            raise ChannelError("channel template requires mark 'ic'")
        if normalized_type != "text":
            raise ChannelError(
                f"channel template requires channel_type 'text'; got {channel_type!r}"
            )
        resolved_template = resolve_ic_template(
            template,
            manifest.locale,
            topic=topic,
            templates=templates,
        )
    invited = [str(user_id).strip() for user_id in allow_user_ids if str(user_id).strip()]
    if restricted is None:
        default_restricted = (
            resolved_template["default_restricted"]
            if resolved_template is not None
            else False
        )
    else:
        default_restricted = restricted
    is_restricted = bool(default_restricted) or bool(invited)
    bot_id = _bot_user_id(client)

    overwrites: list[dict[str, Any]] = []
    if is_restricted:
        overwrites = upsert_overwrite(
            overwrites,
            guild_id,
            0,
            deny_add=VIEW_CHANNEL,
            allow_remove=VIEW_CHANNEL,
        )
        for user_id in invited:
            overwrites = upsert_overwrite(
                overwrites,
                user_id,
                1,
                allow_add=VIEW_CHANNEL,
                deny_remove=VIEW_CHANNEL,
            )
    overwrites = ensure_bot_overwrite(overwrites, bot_id)

    payload: dict[str, Any] = {
        "name": name.strip(),
        "type": CHANNEL_TYPES[normalized_type],
        "permission_overwrites": overwrites,
    }
    if normalized_type == "category":
        payload["name"] = _tagged_name(name, normalized_mark)
    elif normalized_type == "voice":
        payload["name"] = _tagged_name(name, normalized_mark)
    elif resolved_template is not None:
        payload["topic"] = resolved_template["topic"]
    else:
        payload["topic"] = apply_mark_to_topic(normalized_mark, topic)
    if category_id:
        if normalized_type == "category":
            raise ChannelError("a category cannot have a parent category")
        payload["parent_id"] = str(category_id)

    created = client.create_channel(guild_id, payload)
    channel_id = _channel_id_from_response(created)
    if normalized_type == "text":
        _publish_pinned_notice(
            client,
            channel_id,
            manifest.locale,
            normalized_mark,
            notice=resolved_template["notice"] if resolved_template is not None else None,
        )
    return created


def mark_managed_channel(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    mark: str,
) -> dict[str, Any]:
    normalized_mark = normalize_mark(mark)
    channel = client.get_channel(str(channel_id))
    if not isinstance(channel, dict):
        raise ChannelError(f"channel {channel_id} response is not an object")
    try:
        channel_type = int(channel.get("type", 0))
    except (TypeError, ValueError) as exc:
        raise ChannelError(
            f"channel {channel_id} has invalid type {channel.get('type')!r}"
        ) from exc
    bot_id = _bot_user_id(client)
    overwrites = ensure_bot_overwrite(channel.get("permission_overwrites", []), bot_id)

    if channel_type == CHANNEL_TYPES["text"]:
        payload: dict[str, Any] = {
            "topic": apply_mark_to_topic(normalized_mark, channel.get("topic")),
            "permission_overwrites": overwrites,
        }
    elif channel_type in (CHANNEL_TYPES["category"], CHANNEL_TYPES["voice"]):
        payload = {
            "name": _tagged_name(str(channel.get("name", "")), normalized_mark),
            "permission_overwrites": overwrites,
        }
    else:
        raise ChannelError(
            f"unsupported channel type {channel_type} for channel {channel_id}; "
            "supported types are text (0), voice (2) and category (4)"
        )

    updated = client.modify_channel(str(channel_id), payload)
    if channel_type == CHANNEL_TYPES["text"]:
        _publish_pinned_notice(client, str(channel_id), manifest.locale, normalized_mark)
    return updated


def grant_access(
    client: Any,
    *,
    channel_id: str,
    user_ids: Iterable[str],
    allow_bits: int = VIEW_CHANNEL,
) -> dict[str, Any]:
    users = [str(user_id).strip() for user_id in user_ids if str(user_id).strip()]
    if not users:
        raise ChannelError("access grant requires at least one user id")
    channel = client.get_channel(str(channel_id))
    if not isinstance(channel, dict) or not channel.get("guild_id"):
        raise ChannelError(
            f"channel {channel_id} response is missing guild_id or is not an object"
        )
    guild_id = str(channel["guild_id"])
    bot_id = _bot_user_id(client)
    overwrites = normalize_overwrites(channel.get("permission_overwrites", []))
    overwrites = upsert_overwrite(
        overwrites,
        guild_id,
        0,
        deny_add=VIEW_CHANNEL,
        allow_remove=VIEW_CHANNEL,
    )
    overwrites = ensure_bot_overwrite(overwrites, bot_id)
    for user_id in users:
        overwrites = upsert_overwrite(
            overwrites,
            user_id,
            1,
            allow_add=allow_bits,
            deny_remove=allow_bits,
        )
    return client.modify_channel(
        str(channel_id), {"permission_overwrites": overwrites}
    )


def revoke_access(
    client: Any,
    *,
    channel_id: str,
    user_ids: Iterable[str],
) -> dict[str, Any]:
    users = [str(user_id).strip() for user_id in user_ids if str(user_id).strip()]
    if not users:
        raise ChannelError("access revoke requires at least one user id")
    channel = client.get_channel(str(channel_id))
    if not isinstance(channel, dict) or not channel.get("guild_id"):
        raise ChannelError(
            f"channel {channel_id} response is missing guild_id or is not an object"
        )
    guild_id = str(channel["guild_id"])
    bot_id = _bot_user_id(client)
    overwrites = normalize_overwrites(channel.get("permission_overwrites", []))
    overwrites = upsert_overwrite(
        overwrites,
        guild_id,
        0,
        deny_add=VIEW_CHANNEL,
        allow_remove=VIEW_CHANNEL,
    )
    overwrites = ensure_bot_overwrite(overwrites, bot_id)
    for user_id in users:
        overwrites = upsert_overwrite(
            overwrites,
            user_id,
            1,
            allow_remove=VIEW_CHANNEL,
            remove_if_empty=True,
        )
    return client.modify_channel(
        str(channel_id), {"permission_overwrites": overwrites}
    )


# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
def _require_manifest_guild_id(manifest: Manifest) -> str:
    if not manifest.guild_id:
        raise ChannelError(
            f"manifest {manifest.path} is missing 'guild_id'; set it in .thevoid.json "
            "before managing roles or visibility"
        )
    return str(manifest.guild_id)


def _normalize_rank_key(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ChannelError("rank key must be a non-empty string")
    normalized = key.strip()
    if normalized.lower() == "admin":
        raise ChannelError(
            "rank key 'admin' is reserved: the human owner Admin role must remain "
            "separate from IC rank roles"
        )
    return normalized


def _role_permission_bits(role: dict[str, Any], *, key: str) -> int:
    value = role.get("permissions", 0)
    if isinstance(value, bool):
        raise ChannelError(f"rank {key!r} role has invalid permissions value {value!r}")
    try:
        return int(value or 0)
    except (TypeError, ValueError) as exc:
        raise ChannelError(
            f"rank {key!r} role has invalid permissions value {value!r}"
        ) from exc


def _validate_rank_role_permissions(role: dict[str, Any], *, key: str) -> int:
    role_id = str(role.get("id", ""))
    role_name = str(role.get("name", ""))
    bits = _role_permission_bits(role, key=key)
    if bits & ADMINISTRATOR:
        raise ChannelError(
            f"rank {key!r} maps to role {role_name!r} ({role_id}) with ADMINISTRATOR; "
            "IC rank roles must never grant Administrator or replace the owner Admin role"
        )
    outside = bits & ~LEAST_PRIVILEGE
    if outside:
        raise ChannelError(
            f"rank {key!r} maps to role {role_name!r} ({role_id}) with permissions "
            f"{outside} outside ADR-0001 Least-Privilege"
        )
    return bits


def _rank_role_names(roles: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return [
        role
        for role in roles
        if isinstance(role, dict) and str(role.get("name", "")).strip() == key
    ]


def _role_tags_bot_id(role: Mapping[str, Any]) -> str | None:
    tags = role.get("tags")
    if isinstance(tags, Mapping):
        bot_id = tags.get("bot_id")
        if bot_id is not None and str(bot_id).strip():
            return str(bot_id).strip()
    return None


def _bot_managed_role_ids(
    client: Any,
    guild_id: str,
    roles: list[dict[str, Any]],
    bot_user_id: str,
) -> set[str]:
    role_ids = {
        str(role["id"])
        for role in roles
        if isinstance(role, dict)
        and role.get("id")
        and _role_tags_bot_id(role) == bot_user_id
    }
    if role_ids:
        return role_ids
    managed_role_ids = {
        str(role["id"])
        for role in roles
        if isinstance(role, dict) and role.get("id") and role.get("managed")
    }
    if not managed_role_ids:
        return set()
    get_member = getattr(client, "get_guild_member", None)
    if not callable(get_member):
        return set()
    member = get_member(guild_id, bot_user_id)
    if not isinstance(member, dict):
        return set()
    member_role_ids = {
        str(role_id).strip()
        for role_id in (member.get("roles") or [])
        if str(role_id).strip()
    }
    return managed_role_ids & member_role_ids


def _declared_rank_role_ids(manifest: Manifest) -> list[str]:
    role_ids: list[str] = []
    for raw_role_id in manifest.ranks.values():
        role_id = str(raw_role_id or "").strip()
        if role_id and role_id not in role_ids:
            role_ids.append(role_id)
    return role_ids


def list_rank_roles(client: Any, manifest: Manifest) -> list[dict[str, Any]]:
    guild_id = _require_manifest_guild_id(manifest)
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
    bot_id = _bot_user_id(client)
    bot_role_ids = _bot_managed_role_ids(client, guild_id, roles, bot_id)
    roles_by_id = {
        str(role["id"]): role
        for role in roles
        if isinstance(role, dict) and role.get("id")
    }
    entries: list[dict[str, Any]] = []
    for raw_key, configured_id in manifest.ranks.items():
        key = _normalize_rank_key(raw_key)
        role: dict[str, Any] | None = None
        status = "unmapped"
        configured_text = str(configured_id or "").strip()
        if configured_text:
            role = roles_by_id.get(configured_text)
            status = "mapped" if role is not None else "missing"
        else:
            matches = _rank_role_names(roles, key)
            if len(matches) > 1:
                raise ChannelError(
                    f"multiple guild roles are named {key!r}; map one explicitly under "
                    "ranks in .thevoid.json"
                )
            if matches:
                role = matches[0]
                status = "matched-name"
        permissions = None
        issues: list[str] = []
        if role is not None:
            role_id = str(role["id"])
            bits = _role_permission_bits(role, key=key)
            permissions = str(bits)
            if bits & ADMINISTRATOR:
                issues.append(
                    f"role {role_id} has ADMINISTRATOR; IC rank roles stay separate "
                    "from the owner Admin role"
                )
            outside = bits & ~LEAST_PRIVILEGE
            if outside:
                issues.append(
                    f"role {role_id} has permissions {outside} outside ADR-0001 Least-Privilege"
                )
        mapped_role_id = str(role["id"]) if role is not None else configured_text
        if mapped_role_id == guild_id:
            issues.append(
                f"role {guild_id} is @everyone; IC rank roles must be dedicated roles"
            )
        if mapped_role_id and mapped_role_id in bot_role_ids:
            issues.append(
                f"role {mapped_role_id} is the bot's own managed role; IC rank roles "
                "must remain separate from the bot role"
            )
        entries.append(
            {
                "key": key,
                "configured_role_id": configured_text,
                "role_id": str(role["id"]) if role is not None else None,
                "name": str(role.get("name", key)) if role is not None else key,
                "permissions": permissions,
                "present": role is not None,
                "status": status,
                "issues": issues,
            }
        )
    entries_by_role_id: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        role_id = entry["role_id"] or entry["configured_role_id"]
        if role_id:
            entries_by_role_id.setdefault(str(role_id), []).append(entry)
    for role_id, duplicate_entries in entries_by_role_id.items():
        if len(duplicate_entries) < 2:
            continue
        keys = ", ".join(entry["key"] for entry in duplicate_entries)
        issue = (
            f"role {role_id} is duplicated across ranks {keys}; "
            "map a distinct role per rank"
        )
        for entry in duplicate_entries:
            entry["issues"].append(issue)
    return entries


def ensure_rank_roles(
    client: Any, manifest: Manifest, *, dry_run: bool = False
) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
    bot_id = _bot_user_id(client)
    bot_role_ids = _bot_managed_role_ids(client, guild_id, roles, bot_id)
    roles_by_id = {
        str(role["id"]): role
        for role in roles
        if isinstance(role, dict) and role.get("id")
    }
    resolved: dict[str, str | None] = {}
    created: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    existing: list[dict[str, Any]] = []
    assigned_keys: dict[str, str] = {}

    for raw_key, configured_id in manifest.ranks.items():
        key = _normalize_rank_key(raw_key)
        role: dict[str, Any] | None = None
        if configured_id:
            configured_text = str(configured_id).strip()
            if configured_text == guild_id:
                raise ChannelError(
                    f"rank {key!r} maps to @everyone role {guild_id}; assign a dedicated IC rank role"
                )
            role = roles_by_id.get(configured_text)
            if role is None:
                raise ChannelError(
                    f"manifest ranks[{key!r}] references role ID {configured_text}, which is "
                    f"not present in guild {guild_id}; clear it to reprovision by name or fix "
                    "the mapping"
                )
        else:
            matches = _rank_role_names(roles, key)
            if len(matches) > 1:
                raise ChannelError(
                    f"multiple guild roles are named {key!r}; map one explicitly under "
                    "ranks in .thevoid.json"
                )
            role = matches[0] if matches else None
            if role is None:
                if dry_run:
                    created.append(
                        {
                            "key": key,
                            "name": key,
                            "role_id": None,
                            "permissions": "0",
                            "would_create": True,
                        }
                    )
                    resolved[key] = None
                    continue
                created_role = client.create_guild_role(
                    guild_id, {"name": key, "permissions": "0"}
                )
                if not isinstance(created_role, dict) or not created_role.get("id"):
                    raise ChannelError(
                        f"POST /guilds/{guild_id}/roles for rank {key!r} returned no role id: "
                        f"{created_role!r}"
                    )
                _validate_rank_role_permissions(created_role, key=key)
                role_id = str(created_role["id"])
                if role_id == guild_id:
                    raise ChannelError(
                        f"rank {key!r} creation returned @everyone role {guild_id}"
                    )
                if role_id in bot_role_ids:
                    raise ChannelError(
                        f"rank {key!r} creation returned the bot's own managed role "
                        f"{role_id}; IC rank roles must remain separate from the bot role"
                    )
                if role_id in assigned_keys:
                    raise ChannelError(
                        f"ranks {assigned_keys[role_id]!r} and {key!r} both resolve to role "
                        f"{role_id}; map a distinct role per rank"
                    )
                created.append(
                    {
                        "key": key,
                        "name": str(created_role.get("name", key)),
                        "role_id": role_id,
                        "permissions": "0",
                    }
                )
                roles_by_id[role_id] = created_role
                resolved[key] = role_id
                assigned_keys[role_id] = key
                continue

        role_id = str(role["id"])
        if role_id == guild_id:
            raise ChannelError(
                f"rank {key!r} maps to @everyone role {guild_id}; assign a dedicated IC rank role"
            )
        if role_id in bot_role_ids:
            raise ChannelError(
                f"rank {key!r} maps to role {str(role.get('name', key))!r} ({role_id}), "
                "which is the bot's own managed role; IC rank roles must remain separate "
                "from the bot role"
            )
        if role_id in assigned_keys:
            raise ChannelError(
                f"ranks {assigned_keys[role_id]!r} and {key!r} both resolve to role "
                f"{role_id}; map a distinct role per rank"
            )
        bits = _validate_rank_role_permissions(role, key=key)
        role_name = str(role.get("name", key))
        if bits != 0:
            if dry_run:
                updated.append(
                    {
                        "key": key,
                        "name": role_name,
                        "role_id": role_id,
                        "permissions": "0",
                        "would_update": True,
                    }
                )
            else:
                client.modify_guild_role(guild_id, role_id, {"permissions": "0"})
                updated.append(
                    {
                        "key": key,
                        "name": role_name,
                        "role_id": role_id,
                        "permissions": "0",
                    }
                )
        else:
            existing.append(
                {
                    "key": key,
                    "name": role_name,
                    "role_id": role_id,
                    "permissions": "0",
                }
            )
        resolved[key] = role_id
        assigned_keys[role_id] = key

    return {
        "guild_id": guild_id,
        "dry_run": bool(dry_run),
        "ranks": resolved,
        "created": created,
        "updated": updated,
        "existing": existing,
    }


def _resolve_rank_role_ids(
    manifest: Manifest, rank_keys: Iterable[str]
) -> tuple[list[str], list[str]]:
    keys: list[str] = []
    role_ids: list[str] = []
    for raw_key in rank_keys:
        key = _normalize_rank_key(str(raw_key))
        if key in keys:
            continue
        if key not in manifest.ranks:
            available = ", ".join(manifest.ranks) or "none"
            raise ChannelError(
                f"unknown rank {key!r}; configure it under 'ranks' in {manifest.path} "
                f"(available: {available})"
            )
        role_id = str(manifest.ranks[key] or "").strip()
        if not role_id:
            raise ChannelError(
                f"rank {key!r} has no role ID in {manifest.path}; run `theVoid roles ensure` "
                "and store the returned role ID under 'ranks'"
            )
        keys.append(key)
        if role_id not in role_ids:
            role_ids.append(role_id)
    return keys, role_ids


def _canonical_overwrites(overwrites: Iterable[dict[str, Any]] | None) -> list[tuple[str, int, int, int]]:
    return sorted(
        (str(ow["id"]), int(ow["type"]), int(ow["allow"]), int(ow["deny"]))
        for ow in normalize_overwrites(overwrites)
    )


def _overwrite_for(
    overwrites: list[dict[str, Any]], target_id: str, target_type: int
) -> dict[str, Any] | None:
    for overwrite in overwrites:
        if str(overwrite["id"]) == target_id and int(overwrite["type"]) == target_type:
            return overwrite
    return None


def apply_visibility_overwrites(
    overwrites: Iterable[dict[str, Any]] | None,
    *,
    guild_id: str,
    bot_user_id: str,
    restricted: bool = True,
    rank_role_ids: Iterable[str] = (),
    declared_rank_role_ids: Iterable[str] = (),
    cleanup_residual_overwrites: bool = False,
) -> list[dict[str, Any]]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    if not guild_id or not str(guild_id).strip():
        raise ChannelError("guild_id must be a non-empty string")
    if not bot_user_id or not str(bot_user_id).strip():
        raise ChannelError("bot_user_id must be a non-empty string")
    guild_text = str(guild_id)
    bot_text = str(bot_user_id)
    unique_roles: list[str] = []
    for raw_role_id in rank_role_ids:
        role_id = str(raw_role_id).strip()
        if not role_id:
            raise ChannelError("rank role id must be a non-empty string")
        if role_id == guild_text:
            raise ChannelError("@everyone role id cannot be used as a rank role")
        if role_id == bot_text:
            raise ChannelError("bot user id cannot be used as a rank role")
        if role_id not in unique_roles:
            unique_roles.append(role_id)
    declared_roles: list[str] = []
    for raw_role_id in declared_rank_role_ids:
        role_id = str(raw_role_id).strip()
        if role_id and role_id not in declared_roles:
            declared_roles.append(role_id)

    updated = normalize_overwrites(overwrites)
    if restricted:
        updated = upsert_overwrite(
            updated,
            guild_text,
            0,
            deny_add=VIEW_CHANNEL,
            allow_remove=VIEW_CHANNEL,
        )
        for role_id in unique_roles:
            updated = upsert_overwrite(
                updated,
                role_id,
                0,
                allow_add=VIEW_CHANNEL,
                deny_remove=VIEW_CHANNEL,
            )
        if cleanup_residual_overwrites:
            for role_id in declared_roles:
                if role_id in unique_roles or role_id in (guild_text, bot_text):
                    continue
                residual = _overwrite_for(updated, role_id, 0)
                if residual is None or not (int(residual["allow"]) & VIEW_CHANNEL):
                    continue
                updated = [
                    overwrite
                    for overwrite in updated
                    if not (
                        str(overwrite["id"]) == role_id
                        and int(overwrite["type"]) == 0
                    )
                ]
    else:
        updated = upsert_overwrite(
            updated,
            guild_text,
            0,
            deny_remove=VIEW_CHANNEL,
            remove_if_empty=True,
        )
        for role_id in unique_roles:
            updated = upsert_overwrite(
                updated,
                role_id,
                0,
                allow_remove=VIEW_CHANNEL,
                deny_remove=VIEW_CHANNEL,
                remove_if_empty=True,
            )
    return ensure_bot_overwrite(updated, bot_text)


def audit_visibility_overwrites(
    overwrites: Iterable[dict[str, Any]] | None,
    *,
    guild_id: str,
    bot_user_id: str,
    restricted: bool = True,
    rank_role_ids: Iterable[str] = (),
    declared_rank_role_ids: Iterable[str] = (),
) -> list[str]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    normalized = normalize_overwrites(overwrites)
    guild_text = str(guild_id)
    bot_text = str(bot_user_id)
    issues: list[str] = []
    everyone = _overwrite_for(normalized, guild_text, 0)
    if restricted:
        if everyone is None:
            issues.append("@everyone is missing the explicit VIEW_CHANNEL deny (-VIEW)")
        else:
            allow = int(everyone["allow"])
            deny = int(everyone["deny"])
            if not (deny & VIEW_CHANNEL):
                issues.append("@everyone is missing the explicit VIEW_CHANNEL deny (-VIEW)")
            if allow & VIEW_CHANNEL:
                issues.append("@everyone has a conflicting VIEW_CHANNEL allow")
        authorized_roles = list(dict.fromkeys(str(rid) for rid in rank_role_ids))
        for role_id in authorized_roles:
            role_overwrite = _overwrite_for(normalized, role_id, 0)
            if role_overwrite is None:
                issues.append(f"rank role {role_id} is missing an explicit VIEW_CHANNEL allow")
                continue
            allow = int(role_overwrite["allow"])
            deny = int(role_overwrite["deny"])
            if not (allow & VIEW_CHANNEL):
                issues.append(f"rank role {role_id} is missing an explicit VIEW_CHANNEL allow")
            if deny & VIEW_CHANNEL:
                issues.append(f"rank role {role_id} has a conflicting VIEW_CHANNEL deny")
        authorized_set = set(authorized_roles)
        for role_id in dict.fromkeys(str(rid) for rid in declared_rank_role_ids):
            if not role_id or role_id in authorized_set:
                continue
            if role_id in (guild_text, bot_text):
                continue
            role_overwrite = _overwrite_for(normalized, role_id, 0)
            if role_overwrite is not None and int(role_overwrite["allow"]) & VIEW_CHANNEL:
                issues.append(
                    f"rank role {role_id} has a residual VIEW_CHANNEL allow that is not "
                    "authorized on this restricted channel"
                )
    elif everyone is not None and int(everyone["deny"]) & VIEW_CHANNEL:
        issues.append("@everyone has a VIEW_CHANNEL deny on a non-restricted area")

    bot_overwrite = _overwrite_for(normalized, bot_text, 1)
    if bot_overwrite is None:
        issues.append("bot member overwrite is missing (ADR-0001 anti-lockout invariant)")
    else:
        allow = int(bot_overwrite["allow"])
        deny = int(bot_overwrite["deny"])
        if (allow & BOT_OVERWRITE_ALLOW) != BOT_OVERWRITE_ALLOW:
            issues.append(
                "bot member overwrite is missing required Least-Privilege allow bits "
                f"{BOT_OVERWRITE_ALLOW}"
            )
        if deny & BOT_OVERWRITE_ALLOW:
            issues.append("bot member overwrite denies bits required by ADR-0001")
    return issues


def _require_channel_for_manifest(
    client: Any, manifest: Manifest, channel_id: str
) -> tuple[dict[str, Any], str]:
    manifest_guild_id = _require_manifest_guild_id(manifest)
    channel = client.get_channel(str(channel_id))
    if not isinstance(channel, dict):
        raise ChannelError(f"channel {channel_id} response is not an object")
    channel_guild_id = str(channel.get("guild_id") or "").strip()
    if not channel_guild_id:
        raise ChannelError(f"channel {channel_id} response is missing guild_id")
    if channel_guild_id != manifest_guild_id:
        raise ChannelError(
            f"channel {channel_id} belongs to guild {channel_guild_id}, but manifest "
            f"{manifest.path} declares guild_id {manifest_guild_id}"
        )
    return channel, channel_guild_id


def apply_channel_visibility(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    rank_keys: Iterable[str] = (),
    restricted: bool = True,
    cleanup_residual_overwrites: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    keys, rank_role_ids = _resolve_rank_role_ids(manifest, rank_keys)
    declared_rank_role_ids = _declared_rank_role_ids(manifest)
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    bot_id = _bot_user_id(client)
    current_overwrites = channel.get("permission_overwrites") or []
    updated = apply_visibility_overwrites(
        current_overwrites,
        guild_id=guild_id,
        bot_user_id=bot_id,
        restricted=restricted,
        rank_role_ids=rank_role_ids,
        declared_rank_role_ids=declared_rank_role_ids,
        cleanup_residual_overwrites=cleanup_residual_overwrites,
    )
    changed = _canonical_overwrites(current_overwrites) != _canonical_overwrites(updated)
    applied = False
    if changed and not dry_run:
        response = client.modify_channel(
            str(channel_id), {"permission_overwrites": updated}
        )
        if not isinstance(response, dict):
            raise ChannelError(
                f"PATCH /channels/{channel_id} returned {type(response).__name__}, "
                "expected an object"
            )
        applied = True
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": channel.get("name"),
        "restricted": bool(restricted),
        "rank_keys": keys,
        "rank_role_ids": rank_role_ids,
        "cleanup_residual_overwrites": bool(cleanup_residual_overwrites),
        "dry_run": bool(dry_run),
        "changed": changed,
        "applied": applied,
        "overwrites": updated,
    }


def audit_channel_visibility(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    rank_keys: Iterable[str] = (),
    restricted: bool = True,
) -> dict[str, Any]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    keys, rank_role_ids = _resolve_rank_role_ids(manifest, rank_keys)
    declared_rank_role_ids = _declared_rank_role_ids(manifest)
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    bot_id = _bot_user_id(client)
    issues = audit_visibility_overwrites(
        channel.get("permission_overwrites") or [],
        guild_id=guild_id,
        bot_user_id=bot_id,
        restricted=restricted,
        rank_role_ids=rank_role_ids,
        declared_rank_role_ids=declared_rank_role_ids,
    )
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": channel.get("name"),
        "restricted": bool(restricted),
        "rank_keys": keys,
        "rank_role_ids": rank_role_ids,
        "ok": not issues,
        "issues": issues,
    }


def _channel_type(channel: dict[str, Any], channel_id: str) -> int:
    raw_type = channel.get("type", 0)
    if isinstance(raw_type, bool):
        raise ChannelError(f"channel {channel_id} has invalid type {raw_type!r}")
    try:
        return int(raw_type)
    except (TypeError, ValueError) as exc:
        raise ChannelError(
            f"channel {channel_id} has invalid type {raw_type!r}"
        ) from exc


def _detect_channel_mark(channel: dict[str, Any], channel_type: int) -> str | None:
    if channel_type == CHANNEL_TYPES["text"]:
        return parse_topic_mark(channel.get("topic"))
    if channel_type in (CHANNEL_TYPES["category"], CHANNEL_TYPES["voice"]):
        name = str(channel.get("name") or "")
        for mark, tag in MARK_TAGS.items():
            if name == tag or name.startswith(tag + " "):
                return mark
    return None


def _require_category_parent(
    client: Any, guild_id: str, channel_id: str, category_id: str
) -> str:
    parent_id = str(category_id).strip()
    if not parent_id:
        raise ChannelError("category_id must be a non-empty string")
    if parent_id == str(channel_id):
        raise ChannelError(f"channel {channel_id} cannot be moved into itself")
    parent = client.get_channel(parent_id)
    if not isinstance(parent, dict):
        raise ChannelError(f"category {parent_id} response is not an object")
    if str(parent.get("guild_id") or "") != guild_id:
        raise ChannelError(f"category {parent_id} does not belong to guild {guild_id}")
    if _channel_type(parent, parent_id) != CHANNEL_TYPES["category"]:
        raise ChannelError(
            f"channel {parent_id} is not a category (type 4); cannot use it as parent"
        )
    return parent_id


def rename_managed_channel(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    name: str | None = None,
    mark: str | None = None,
    topic: str | None = None,
    category_id: str | None = None,
    position: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ChannelError("channel name must be a non-empty string")
    if topic is not None and not isinstance(topic, str):
        raise ChannelError("channel topic must be a string")
    if mark is not None:
        mark = normalize_mark(mark)
    if category_id is not None and (
        not isinstance(category_id, str) or not category_id.strip()
    ):
        raise ChannelError("category_id must be a non-empty string")
    normalized_position: int | None = None
    if position is not None:
        if isinstance(position, bool):
            raise ChannelError("position must be a non-negative integer")
        try:
            normalized_position = int(position)
        except (TypeError, ValueError) as exc:
            raise ChannelError(
                f"position must be a non-negative integer, got {position!r}"
            ) from exc
        if normalized_position < 0:
            raise ChannelError(
                f"position must be a non-negative integer, got {position!r}"
            )
    if (
        name is None
        and mark is None
        and topic is None
        and category_id is None
        and normalized_position is None
    ):
        raise ChannelError(
            "rename requires at least one of name, mark, topic, category_id or position"
        )

    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    channel_type = _channel_type(channel, channel_id)
    if channel_type not in (
        CHANNEL_TYPES["text"],
        CHANNEL_TYPES["voice"],
        CHANNEL_TYPES["category"],
    ):
        raise ChannelError(
            f"unsupported channel type {channel_type} for channel {channel_id}; "
            "supported types are text (0), voice (2) and category (4)"
        )
    current_mark = _detect_channel_mark(channel, channel_type)
    effective_mark = mark if mark is not None else current_mark
    if effective_mark is None:
        raise ChannelError(
            f"channel {channel_id} has no detectable [IC]/[OOC] mark; "
            "pass --mark ic or --mark ooc"
        )
    mark_changed = mark is not None and mark != current_mark

    payload: dict[str, Any] = {}
    if channel_type == CHANNEL_TYPES["text"]:
        if topic is not None:
            payload["topic"] = apply_mark_to_topic(effective_mark, topic)
        elif mark is not None:
            payload["topic"] = apply_mark_to_topic(effective_mark, channel.get("topic"))
        if name is not None:
            payload["name"] = name.strip()
    else:
        if topic is not None:
            raise ChannelError("topic is only supported for text channels")
        base_name = name if name is not None else str(channel.get("name") or "")
        payload["name"] = _tagged_name(base_name, effective_mark)

    if category_id is not None:
        if channel_type == CHANNEL_TYPES["category"]:
            raise ChannelError("a category cannot have a parent category")
        payload["parent_id"] = _require_category_parent(
            client, guild_id, channel_id, category_id
        )
    if normalized_position is not None:
        payload["position"] = normalized_position

    bot_id = _bot_user_id(client)
    current_overwrites = normalize_overwrites(channel.get("permission_overwrites") or [])
    overwrites = ensure_bot_overwrite(current_overwrites, bot_id)
    payload["permission_overwrites"] = overwrites

    changed = _canonical_overwrites(current_overwrites) != _canonical_overwrites(overwrites)
    for key in ("name", "topic", "parent_id"):
        if key not in payload:
            continue
        current_value = str(channel.get(key) or "")
        if current_value != str(payload[key]):
            changed = True
    if "position" in payload:
        current_position = channel.get("position")
        if current_position is None or int(current_position) != payload["position"]:
            changed = True

    applied = False
    pinned_notice_updated = False
    if changed and not dry_run:
        updated = client.modify_channel(str(channel_id), payload)
        if not isinstance(updated, dict):
            raise ChannelError(
                f"PATCH /channels/{channel_id} returned {type(updated).__name__}, "
                "expected an object"
            )
        applied = True
        if channel_type == CHANNEL_TYPES["text"] and mark_changed:
            _publish_pinned_notice(
                client, str(channel_id), manifest.locale, effective_mark
            )
            pinned_notice_updated = True
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": payload.get("name", channel.get("name")),
        "mark": effective_mark,
        "dry_run": bool(dry_run),
        "changed": changed,
        "applied": applied,
        "pinned_notice_updated": pinned_notice_updated,
        "payload": payload,
        "overwrites": overwrites,
    }


def move_managed_channel(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    category_id: str | None = None,
    position: int | None = None,
    mark: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if category_id is None and position is None:
        raise ChannelError("move requires category_id or position")
    return rename_managed_channel(
        client,
        manifest,
        channel_id=channel_id,
        mark=mark,
        category_id=category_id,
        position=position,
        dry_run=dry_run,
    )


def set_channel_read_only(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    read_only: bool = True,
    rank_keys: Iterable[str] = (),
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0001-least-privilege-discord-control-plane.md
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    keys, rank_role_ids = _resolve_rank_role_ids(manifest, rank_keys)
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    channel_type = _channel_type(channel, channel_id)
    if channel_type not in (CHANNEL_TYPES["text"], CHANNEL_TYPES["category"]):
        raise ChannelError(
            f"read-only mode is supported only for text channels and categories; "
            f"channel {channel_id} has type {channel_type}"
        )
    bot_id = _bot_user_id(client)
    for role_id in rank_role_ids:
        if role_id == guild_id:
            raise ChannelError("@everyone role id cannot be used as a rank role")
        if role_id == bot_id:
            raise ChannelError("bot user id cannot be used as a rank role")
    current_overwrites = normalize_overwrites(channel.get("permission_overwrites") or [])
    overwrites = current_overwrites
    if read_only:
        overwrites = upsert_overwrite(
            overwrites,
            guild_id,
            0,
            deny_add=READ_ONLY_DENY,
            allow_remove=READ_ONLY_DENY,
        )
        for existing in list(overwrites):
            target_id = str(existing["id"])
            target_type = int(existing["type"])
            if target_type == 1 and target_id == bot_id:
                continue
            overwrites = upsert_overwrite(
                overwrites,
                target_id,
                target_type,
                deny_add=READ_ONLY_DENY,
                allow_remove=READ_ONLY_DENY,
            )
        for role_id in rank_role_ids:
            if role_id == bot_id:
                continue
            overwrites = upsert_overwrite(
                overwrites,
                role_id,
                0,
                deny_add=READ_ONLY_DENY,
                allow_remove=READ_ONLY_DENY,
            )
    else:
        overwrites = upsert_overwrite(
            overwrites,
            guild_id,
            0,
            deny_remove=READ_ONLY_DENY,
            remove_if_empty=True,
        )
        for existing in list(overwrites):
            target_id = str(existing["id"])
            target_type = int(existing["type"])
            if target_type == 1 and target_id == bot_id:
                continue
            overwrites = upsert_overwrite(
                overwrites,
                target_id,
                target_type,
                deny_remove=READ_ONLY_DENY,
                remove_if_empty=True,
            )
        for role_id in rank_role_ids:
            if role_id == bot_id:
                continue
            overwrites = upsert_overwrite(
                overwrites,
                role_id,
                0,
                deny_remove=READ_ONLY_DENY,
                remove_if_empty=True,
            )
    overwrites = ensure_bot_overwrite(overwrites, bot_id)
    changed = _canonical_overwrites(current_overwrites) != _canonical_overwrites(overwrites)
    applied = False
    if changed and not dry_run:
        response = client.modify_channel(
            str(channel_id), {"permission_overwrites": overwrites}
        )
        if not isinstance(response, dict):
            raise ChannelError(
                f"PATCH /channels/{channel_id} returned {type(response).__name__}, "
                "expected an object"
            )
        applied = True
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": channel.get("name"),
        "read_only": bool(read_only),
        "rank_keys": keys,
        "rank_role_ids": rank_role_ids,
        "dry_run": bool(dry_run),
        "changed": changed,
        "applied": applied,
        "overwrites": overwrites,
    }


def _snowflake_key(message: dict[str, Any]) -> tuple[int, str]:
    raw_id = str(message.get("id", ""))
    try:
        return int(raw_id), raw_id
    except ValueError:
        return 0, raw_id


def _chronological_key(message: dict[str, Any]) -> tuple[str, tuple[int, str]]:
    return str(message.get("timestamp") or ""), _snowflake_key(message)


def _fetch_channel_messages(client: Any, channel_id: str) -> list[dict[str, Any]]:
    collected: dict[str, dict[str, Any]] = {}
    cursor = "0"
    while True:
        page = client.get_messages(channel_id, after=cursor)
        if page is None:
            page = []
        if not isinstance(page, list):
            raise ChannelError(
                f"GET /channels/{channel_id}/messages returned {type(page).__name__}, "
                "expected a list"
            )
        page_items: list[dict[str, Any]] = []
        for item in page:
            if not isinstance(item, dict):
                raise ChannelError(
                    f"GET /channels/{channel_id}/messages returned a non-object entry"
                )
            message_id = str(item.get("id") or "").strip()
            if not message_id:
                raise ChannelError(
                    f"GET /channels/{channel_id}/messages returned a message without id"
                )
            page_items.append(item)
            collected[message_id] = item
        if len(page_items) < MESSAGES_PAGE_LIMIT:
            break
        highest = str(max(page_items, key=_snowflake_key)["id"]).strip()
        if not highest or highest == cursor:
            raise ChannelError(f"message pagination did not advance for channel {channel_id}")
        cursor = highest
    return sorted(collected.values(), key=_chronological_key)


def _copy_marker(
    source_channel_id: str,
    message_id: str,
    *,
    part_index: int | None = None,
    part_total: int | None = None,
) -> str:
    if part_index is not None and part_total is not None and part_total > 1:
        return (
            f"[theVoid-copy {source_channel_id}:{message_id} "
            f"part {part_index}/{part_total}]"
        )
    return f"[theVoid-copy {source_channel_id}:{message_id}]"


def _author_label(message: dict[str, Any], message_id: str) -> str:
    author = message.get("author")
    if author is None:
        author = {}
    if not isinstance(author, dict):
        raise ChannelError(f"source message {message_id} has malformed author {author!r}")
    username = str(author.get("username") or "").strip()
    global_name = str(author.get("global_name") or "").strip()
    if username and global_name and global_name != username:
        return f"{global_name} (@{username})"
    if username:
        return username
    if global_name:
        return global_name
    author_id = str(author.get("id") or "").strip()
    return author_id or "unknown"


def _embed_lines(embed: dict[str, Any], message_id: str) -> list[str]:
    lines: list[str] = []
    handled: set[str] = set()

    def text_field(key: str) -> str:
        if key not in embed:
            return ""
        handled.add(key)
        value = embed.get(key)
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            raise ChannelError(
                f"source message {message_id} embed field {key!r} must be scalar, "
                f"got {value!r}"
            )
        return str(value).strip()

    title = text_field("title")
    description = text_field("description")
    url = text_field("url")
    embed_type = text_field("type")
    timestamp = text_field("timestamp")
    header = "[embed]"
    if title:
        header += f" {title}"
    if embed_type:
        header += f" ({embed_type})"
    lines.append(header)
    if url:
        lines.append(f"[embed url] {url}")
    if description:
        lines.append(f"[embed description] {description}")
    if timestamp:
        lines.append(f"[embed timestamp] {timestamp}")

    for key in ("author", "provider"):
        if key not in embed:
            continue
        handled.add(key)
        block = embed.get(key)
        if block is None:
            continue
        if not isinstance(block, dict):
            raise ChannelError(
                f"source message {message_id} embed {key} must be an object, got {block!r}"
            )
        name = str(block.get("name") or "").strip()
        block_url = str(block.get("url") or "").strip()
        if name or block_url:
            value = f"{name} ({block_url})" if name and block_url else (name or block_url)
            lines.append(f"[embed {key}] {value}")

    footer = embed.get("footer")
    if "footer" in embed:
        handled.add("footer")
        if footer is not None:
            if not isinstance(footer, dict):
                raise ChannelError(
                    f"source message {message_id} embed footer must be an object, "
                    f"got {footer!r}"
                )
            footer_text = str(footer.get("text") or "").strip()
            if footer_text:
                lines.append(f"[embed footer] {footer_text}")

    for key in ("image", "thumbnail", "video"):
        if key not in embed:
            continue
        handled.add(key)
        media = embed.get(key)
        if media is None:
            continue
        if not isinstance(media, dict):
            raise ChannelError(
                f"source message {message_id} embed {key} must be an object, got {media!r}"
            )
        media_url = str(media.get("url") or "").strip()
        if media_url:
            lines.append(f"[embed {key}] {media_url}")

    if "fields" in embed:
        handled.add("fields")
        fields = embed.get("fields")
        if fields is not None:
            if not isinstance(fields, list):
                raise ChannelError(
                    f"source message {message_id} embed fields must be a list, "
                    f"got {fields!r}"
                )
            for index, field in enumerate(fields):
                if not isinstance(field, dict):
                    raise ChannelError(
                        f"source message {message_id} embed field[{index}] must be an "
                        f"object, got {field!r}"
                    )
                name = str(field.get("name") or "").strip()
                value = str(field.get("value") or "").strip()
                suffix = " (inline)" if field.get("inline") else ""
                lines.append(f"[embed field{suffix}] {name}: {value}")

    for key in sorted(set(embed) - handled):
        value = embed[key]
        try:
            encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ChannelError(
                f"source message {message_id} embed field {key!r} could not be "
                f"preserved: {exc}"
            ) from exc
        lines.append(f"[embed extra {key}] {encoded}")
    return lines


def _attachment_lines(message: dict[str, Any], message_id: str) -> list[str]:
    lines: list[str] = []
    attachments = message.get("attachments") or []
    if not isinstance(attachments, list):
        raise ChannelError(
            f"source message {message_id} attachments must be a list, got {attachments!r}"
        )
    for attachment in attachments:
        if not isinstance(attachment, dict):
            raise ChannelError(
                f"source message {message_id} has malformed attachment {attachment!r}"
            )
        url = str(attachment.get("url") or "").strip()
        if not url:
            raise ChannelError(
                f"source message {message_id} attachment is missing url: {attachment!r}"
            )
        filename = str(attachment.get("filename") or "").strip()
        lines.append(f"[attachment] {filename}: {url}" if filename else f"[attachment] {url}")
    embeds = message.get("embeds") or []
    if not isinstance(embeds, list):
        raise ChannelError(
            f"source message {message_id} embeds must be a list, got {embeds!r}"
        )
    for embed in embeds:
        if not isinstance(embed, dict):
            raise ChannelError(f"source message {message_id} has malformed embed {embed!r}")
        lines.extend(_embed_lines(embed, message_id))
    return lines


def _format_copy_parts(
    message: dict[str, Any], source_channel_id: str, message_id: str
) -> list[tuple[str, str]]:
    timestamp = str(message.get("timestamp") or "").strip() or "unknown timestamp"
    author = _author_label(message, message_id)
    content = message.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ChannelError(
            f"source message {message_id} content must be a string, got {content!r}"
        )
    annotations = _attachment_lines(message, message_id)
    body = content
    if annotations:
        annotation_block = "\n".join(annotations)
        body = f"{body}\n{annotation_block}" if body else annotation_block
    base_header = f"[{timestamp}] {author}:"
    single_marker = _copy_marker(source_channel_id, message_id)
    single_header = f"{single_marker} {base_header}"
    full = f"{single_header}\n{body}" if body else single_header
    if len(full) <= MESSAGE_CONTENT_LIMIT:
        return [(single_marker, full)]
    max_part_header_len = len(single_header) + 48
    if max_part_header_len >= MESSAGE_CONTENT_LIMIT:
        raise ChannelError(
            f"cannot copy message {message_id}: metadata header exceeds the "
            f"{MESSAGE_CONTENT_LIMIT}-character Discord limit"
        )
    chunk_size = MESSAGE_CONTENT_LIMIT - max_part_header_len
    chunks: list[str] = []
    remaining = body
    while len(remaining) > chunk_size:
        cut = remaining.rfind("\n", 0, chunk_size)
        if cut < chunk_size // 2:
            cut = remaining.rfind(" ", 0, chunk_size)
        if cut < chunk_size // 2:
            cut = chunk_size
        else:
            cut += 1
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)
    if not chunks:
        raise ChannelError(
            f"cannot split message {message_id} within the "
            f"{MESSAGE_CONTENT_LIMIT}-character Discord limit"
        )
    total = len(chunks)
    parts: list[tuple[str, str]] = []
    for index, chunk in enumerate(chunks, start=1):
        part_marker = _copy_marker(
            source_channel_id,
            message_id,
            part_index=index,
            part_total=total,
        )
        part = f"{part_marker} {base_header} (part {index}/{total})\n{chunk}"
        if len(part) > MESSAGE_CONTENT_LIMIT:
            raise ChannelError(
                f"copy part {index}/{total} for message {message_id} exceeds the "
                f"{MESSAGE_CONTENT_LIMIT}-character Discord limit"
            )
        parts.append((part_marker, part))
    return parts


def copy_channel_messages(
    client: Any,
    manifest: Manifest,
    *,
    source_channel_id: str,
    target_channel_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    source_id = str(source_channel_id).strip()
    target_id = str(target_channel_id).strip()
    if not source_id or not target_id:
        raise ChannelError("copy requires non-empty source and target channel IDs")
    if source_id == target_id:
        raise ChannelError("copy source and target channels must differ")
    source_channel, guild_id = _require_channel_for_manifest(client, manifest, source_id)
    target_channel, target_guild = _require_channel_for_manifest(client, manifest, target_id)
    if target_guild != guild_id:
        raise ChannelError(
            f"copy channels belong to different guilds: {guild_id} and {target_guild}"
        )
    source_type = _channel_type(source_channel, source_id)
    target_type = _channel_type(target_channel, target_id)
    if source_type != CHANNEL_TYPES["text"]:
        raise ChannelError(
            f"copy source channel {source_id} must be a text channel (type 0)"
        )
    if target_type != CHANNEL_TYPES["text"]:
        raise ChannelError(
            f"copy target channel {target_id} must be a text channel (type 0)"
        )
    source_mark = _detect_channel_mark(source_channel, source_type)
    target_mark = _detect_channel_mark(target_channel, target_type)
    if source_mark == "ooc" and target_mark == "ic":
        raise ChannelError(
            f"refusing to copy messages from [OOC] channel {source_id} to [IC] "
            f"channel {target_id}: ADR-0002 forbids leaking [OOC] content into "
            "[IC]/mirror channels; mark the target [OOC] first"
        )

    source_messages = _fetch_channel_messages(client, source_id)
    existing_target = _fetch_channel_messages(client, target_id)
    existing_blob = "\n".join(
        str(message.get("content") or "") for message in existing_target
    )

    planned: list[tuple[str, list[tuple[str, str]]]] = []
    skipped = 0
    for message in source_messages:
        message_id = str(message["id"]).strip()
        parts = _format_copy_parts(message, source_id, message_id)
        missing = [
            (marker, part) for marker, part in parts if marker not in existing_blob
        ]
        if not missing:
            skipped += 1
            continue
        planned.append((message_id, missing))

    copied = 0
    parts_created = 0
    if not dry_run:
        for message_id, parts in planned:
            for _, part in parts:
                created = client.create_message(target_id, part)
                if not isinstance(created, dict) or not created.get("id"):
                    raise ChannelError(
                        f"POST /channels/{target_id}/messages for copied message "
                        f"{message_id} returned no message id: {created!r}"
                    )
                parts_created += 1
            copied += 1
    return {
        "source_channel_id": source_id,
        "target_channel_id": target_id,
        "guild_id": guild_id,
        "dry_run": bool(dry_run),
        "source_messages": len(source_messages),
        "copied": copied,
        "would_copy": len(planned),
        "skipped": skipped,
        "parts_created": parts_created,
        "planned": [
            {"source_message_id": message_id, "part_count": len(parts)}
            for message_id, parts in planned
        ],
    }


def delete_managed_channel(
    client: Any,
    manifest: Manifest,
    *,
    channel_id: str,
    confirm: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    if not confirm and not dry_run:
        raise ChannelError(
            f"refusing to delete channel {channel_id} without confirmation; "
            "pass --confirm to delete or --dry-run to preview"
        )
    if confirm and dry_run:
        raise ChannelError("pass either --confirm or --dry-run, not both")
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    channel_type = _channel_type(channel, channel_id)
    if channel_type not in (
        CHANNEL_TYPES["text"],
        CHANNEL_TYPES["voice"],
        CHANNEL_TYPES["category"],
    ):
        raise ChannelError(
            f"unsupported channel type {channel_type} for channel {channel_id}; "
            "refusing to delete"
        )
    normalize_overwrites(channel.get("permission_overwrites") or [])
    parent_id = str(channel.get("parent_id") or "").strip()
    if channel_type == CHANNEL_TYPES["category"] and parent_id:
        raise ChannelError(
            f"category {channel_id} has an incoherent parent_id {parent_id}; "
            "resolve category structure before deleting"
        )
    if parent_id:
        parent = client.get_channel(parent_id)
        if (
            not isinstance(parent, dict)
            or str(parent.get("guild_id") or "") != guild_id
            or _channel_type(parent, parent_id) != CHANNEL_TYPES["category"]
        ):
            raise ChannelError(
                f"channel {channel_id} references parent category {parent_id}, which is "
                f"missing, outside guild {guild_id}, or not a category; resolve this "
                "dependency before deleting"
            )

    children: list[str] = []
    if channel_type == CHANNEL_TYPES["category"]:
        guild_channels = client.get_guild_channels(guild_id)
        if not isinstance(guild_channels, list):
            raise ChannelError(
                f"GET /guilds/{guild_id}/channels returned "
                f"{type(guild_channels).__name__}, expected a list"
            )
        for candidate in guild_channels:
            if not isinstance(candidate, dict):
                raise ChannelError(
                    f"GET /guilds/{guild_id}/channels returned a non-object entry {candidate!r}"
                )
            candidate_id = str(candidate.get("id") or "").strip()
            candidate_parent = str(candidate.get("parent_id") or "").strip()
            if candidate_parent and candidate_id == candidate_parent:
                raise ChannelError(
                    f"channel {candidate_id} has an incoherent self-referencing parent_id"
                )
            if candidate_parent == str(channel_id) and candidate_id != str(channel_id):
                children.append(candidate_id or "(missing id)")
    if children:
        raise ChannelError(
            f"channel {channel_id} still has child channels {', '.join(children)}; "
            "move or delete them first"
        )

    deleted = False
    if not dry_run:
        client.delete_channel(str(channel_id))
        deleted = True
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": channel.get("name"),
        "type": channel_type,
        "dry_run": bool(dry_run),
        "deleted": deleted,
        "would_delete": bool(dry_run),
    }
