from __future__ import annotations

from typing import Any, Iterable

from thevoid.channel_core import (
    CHANNEL_TYPES,
    READ_ONLY_DENY,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_type,
    _detect_channel_mark,
    _publish_pinned_notice,
    _require_category_parent,
    _require_channel_for_manifest,
    _tagged_name,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    normalize_mark,
    normalize_overwrites,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.roles import _resolve_rank_role_ids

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
        CHANNEL_TYPES["forum"],
    ):
        raise ChannelError(
            f"unsupported channel type {channel_type} for channel {channel_id}; "
            "supported types are text (0), voice (2), category (4) and forum (15)"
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
    if channel_type in (CHANNEL_TYPES["text"], CHANNEL_TYPES["forum"]):
        if topic is not None:
            payload["topic"] = apply_mark_to_topic(effective_mark, topic)
        elif mark is not None:
            payload["topic"] = apply_mark_to_topic(effective_mark, channel.get("topic"))
        if name is not None:
            payload["name"] = name.strip()
    else:
        if topic is not None:
            raise ChannelError("topic is only supported for text and forum channels")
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

    changed_fields: list[str] = []
    for key in ("name", "topic", "parent_id"):
        if key not in payload:
            continue
        current_value = str(channel.get(key) or "")
        if current_value != str(payload[key]):
            changed_fields.append(key)
    if "position" in payload:
        current_position = channel.get("position")
        if current_position is None or int(current_position) != payload["position"]:
            changed_fields.append("position")
    if _canonical_overwrites(current_overwrites) != _canonical_overwrites(overwrites):
        changed_fields.append("permission_overwrites")
    changed = bool(changed_fields)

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
                client,
                str(channel_id),
                manifest.locale,
                effective_mark,
                bot_id=bot_id,
            )
            pinned_notice_updated = True
    return {
        "channel_id": str(channel_id),
        "guild_id": guild_id,
        "name": payload.get("name", channel.get("name")),
        "previous_name": channel.get("name"),
        "mark": effective_mark,
        "dry_run": bool(dry_run),
        "changed": changed,
        "changed_fields": changed_fields,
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
    if channel_type not in (
        CHANNEL_TYPES["text"],
        CHANNEL_TYPES["category"],
        CHANNEL_TYPES["forum"],
    ):
        raise ChannelError(
            f"read-only mode is supported only for text channels, categories and forums; "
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
