from __future__ import annotations

from types import MappingProxyType
from typing import Any, Iterable, Mapping

from thevoid.config import Manifest
from thevoid.permissions import (
    ADMINISTRATOR,
    BOT_OVERWRITE_ALLOW,
    LEAST_PRIVILEGE,
    VIEW_CHANNEL,
)

# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md

TAG_IC = "[IC]"
TAG_OOC = "[OOC]"
MARK_TAGS = {"ic": TAG_IC, "ooc": TAG_OOC}
CHANNEL_TYPES = {"text": 0, "voice": 2, "category": 4}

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


def list_rank_roles(client: Any, manifest: Manifest) -> list[dict[str, Any]]:
    guild_id = _require_manifest_guild_id(manifest)
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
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
        if configured_id:
            role = roles_by_id.get(str(configured_id))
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
        entries.append(
            {
                "key": key,
                "configured_role_id": str(configured_id or ""),
                "role_id": str(role["id"]) if role is not None else None,
                "name": str(role.get("name", key)) if role is not None else key,
                "permissions": permissions,
                "present": role is not None,
                "status": status,
                "issues": issues,
            }
        )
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
        for role_id in dict.fromkeys(str(rid) for rid in rank_role_ids):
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
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    keys, rank_role_ids = _resolve_rank_role_ids(manifest, rank_keys)
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    bot_id = _bot_user_id(client)
    current_overwrites = channel.get("permission_overwrites") or []
    updated = apply_visibility_overwrites(
        current_overwrites,
        guild_id=guild_id,
        bot_user_id=bot_id,
        restricted=restricted,
        rank_role_ids=rank_role_ids,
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
    channel, guild_id = _require_channel_for_manifest(client, manifest, channel_id)
    bot_id = _bot_user_id(client)
    issues = audit_visibility_overwrites(
        channel.get("permission_overwrites") or [],
        guild_id=guild_id,
        bot_user_id=bot_id,
        restricted=restricted,
        rank_role_ids=rank_role_ids,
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
