from __future__ import annotations

from typing import Any, Iterable, Mapping

from thevoid.channel_core import (
    CHANNEL_TYPES,
    CREATE_PRIVATE_THREADS,
    CREATE_PUBLIC_THREADS,
    IC_TEMPLATE_KEYS,
    IC_TEMPLATES,
    MARK_TAGS,
    MESSAGE_CONTENT_LIMIT,
    MESSAGES_PAGE_LIMIT,
    PINNED_NOTICES,
    READ_ONLY_DENY,
    TAG_IC,
    TAG_OOC,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_id_from_response,
    _channel_type,
    _detect_channel_mark,
    _overwrite_for,
    _overwrite_key,
    _publish_pinned_notice,
    _require_category_parent,
    _require_channel_for_manifest,
    _require_manifest_guild_id,
    _tagged_name,
    _template_text,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    list_ic_templates,
    mark_tag,
    normalize_mark,
    normalize_overwrites,
    notice_text,
    parse_topic_mark,
    resolve_ic_template,
    upsert_overwrite,
)
from thevoid.channel_copy import (
    _attachment_lines,
    _author_label,
    _chronological_key,
    _copy_marker,
    _embed_lines,
    _fetch_channel_messages,
    _format_copy_parts,
    _snowflake_key,
    copy_channel_messages,
)
from thevoid.channel_lifecycle import (
    delete_managed_channel,
    move_managed_channel,
    rename_managed_channel,
    set_channel_read_only,
)
from thevoid.forum_migration import migrate_channel_to_forum
from thevoid.config import Manifest
from thevoid.permissions import VIEW_CHANNEL
from thevoid.roles import (
    _bot_managed_role_ids,
    _declared_rank_role_ids,
    _normalize_rank_key,
    _rank_role_names,
    _resolve_rank_role_ids,
    _role_permission_bits,
    _role_tags_bot_id,
    _validate_rank_role_permissions,
    ensure_rank_roles,
    list_guild_roles,
    list_rank_roles,
)
from thevoid.visibility import (
    apply_channel_visibility,
    apply_visibility_overwrites,
    audit_channel_visibility,
    audit_visibility_overwrites,
)

# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md

# Public facade: declare re-exports so linters/refactors keep them.
__all__ = [
    "CHANNEL_TYPES",
    "CREATE_PRIVATE_THREADS",
    "CREATE_PUBLIC_THREADS",
    "IC_TEMPLATE_KEYS",
    "IC_TEMPLATES",
    "MARK_TAGS",
    "MESSAGE_CONTENT_LIMIT",
    "MESSAGES_PAGE_LIMIT",
    "PINNED_NOTICES",
    "READ_ONLY_DENY",
    "TAG_IC",
    "TAG_OOC",
    "ChannelError",
    "apply_channel_visibility",
    "apply_mark_to_topic",
    "apply_visibility_overwrites",
    "audit_channel_visibility",
    "audit_visibility_overwrites",
    "copy_channel_messages",
    "create_managed_channel",
    "delete_managed_channel",
    "ensure_bot_overwrite",
    "ensure_rank_roles",
    "grant_access",
    "list_guild_roles",
    "list_ic_templates",
    "list_rank_roles",
    "mark_managed_channel",
    "mark_tag",
    "migrate_channel_to_forum",
    "move_managed_channel",
    "normalize_mark",
    "normalize_overwrites",
    "notice_text",
    "parse_topic_mark",
    "rename_managed_channel",
    "resolve_ic_template",
    "revoke_access",
    "set_channel_read_only",
    "upsert_overwrite",
]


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
            bot_id=bot_id,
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
        _publish_pinned_notice(
            client, str(channel_id), manifest.locale, normalized_mark, bot_id=bot_id
        )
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
