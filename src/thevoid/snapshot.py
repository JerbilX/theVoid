from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from thevoid.commands import require_guild_id
from thevoid.config import ConfigError, Manifest


def _int_or_zero(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _extract_guild_metadata(guild: dict[str, Any], guild_id: str) -> dict[str, Any]:
    features = guild.get("features")
    return {
        "id": str(guild.get("id") or guild_id),
        "name": str(guild.get("name") or ""),
        "description": guild.get("description"),
        "owner_id": str(guild["owner_id"]) if guild.get("owner_id") is not None else None,
        "preferred_locale": guild.get("preferred_locale"),
        "verification_level": guild.get("verification_level"),
        "explicit_content_filter": guild.get("explicit_content_filter"),
        "default_message_notifications": guild.get("default_message_notifications"),
        "nsfw_level": guild.get("nsfw_level"),
        "premium_tier": guild.get("premium_tier"),
        "afk_channel_id": (
            str(guild["afk_channel_id"]) if guild.get("afk_channel_id") is not None else None
        ),
        "afk_timeout": guild.get("afk_timeout"),
        "rules_channel_id": (
            str(guild["rules_channel_id"]) if guild.get("rules_channel_id") is not None else None
        ),
        "public_updates_channel_id": (
            str(guild["public_updates_channel_id"])
            if guild.get("public_updates_channel_id") is not None
            else None
        ),
        "system_channel_id": (
            str(guild["system_channel_id"]) if guild.get("system_channel_id") is not None else None
        ),
        "features": sorted(str(item) for item in features) if isinstance(features, list) else [],
    }


def _normalize_roles(roles: list[Any], guild_id: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    normalized: list[dict[str, Any]] = []
    role_names: dict[str, str] = {}
    for role in roles:
        if not isinstance(role, dict):
            continue
        role_id = str(role.get("id") or "").strip()
        if not role_id:
            continue
        name = str(role.get("name") or "")
        role_names[role_id] = name
        raw_tags = role.get("tags")
        tags = dict(raw_tags) if isinstance(raw_tags, dict) else {}
        normalized.append(
            {
                "id": role_id,
                "name": name,
                "position": _int_or_zero(role.get("position")),
                "color": _int_or_zero(role.get("color")),
                "hoist": bool(role.get("hoist", False)),
                "mentionable": bool(role.get("mentionable", False)),
                "managed": bool(role.get("managed", False)),
                "permissions": str(role.get("permissions", "0")),
                "tags": tags,
                "is_everyone": role_id == guild_id,
            }
        )
    normalized.sort(key=lambda item: (-item["position"], item["name"].lower(), item["id"]))
    return normalized, role_names


def _normalize_overwrites(
    overwrites: Any, role_names: dict[str, str]
) -> list[dict[str, Any]]:
    if not isinstance(overwrites, list):
        return []
    result: list[dict[str, Any]] = []
    for overwrite in overwrites:
        if not isinstance(overwrite, dict):
            continue
        target_id = str(overwrite.get("id") or "").strip()
        if not target_id:
            continue
        target_type = _int_or_zero(overwrite.get("type"))
        target_name = role_names.get(target_id) if target_type == 0 else None
        result.append(
            {
                "id": target_id,
                "type": target_type,
                "target_name": target_name,
                "allow": str(overwrite.get("allow", "0")),
                "deny": str(overwrite.get("deny", "0")),
            }
        )
    result.sort(key=lambda item: (item["type"], item["id"]))
    return result


def _normalize_channels(
    channels: list[Any], role_names: dict[str, str]
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for channel in channels:
        if not isinstance(channel, dict):
            continue
        channel_id = str(channel.get("id") or "").strip()
        if not channel_id:
            continue
        parent_raw = channel.get("parent_id")
        parent_id = str(parent_raw) if parent_raw is not None else None
        normalized.append(
            {
                "id": channel_id,
                "name": str(channel.get("name") or ""),
                "type": _int_or_zero(channel.get("type")),
                "position": _int_or_zero(channel.get("position")),
                "parent_id": parent_id,
                "topic": channel.get("topic"),
                "nsfw": bool(channel.get("nsfw", False)),
                "rate_limit_per_user": channel.get("rate_limit_per_user"),
                "permission_overwrites": _normalize_overwrites(
                    channel.get("permission_overwrites"), role_names
                ),
            }
        )
    normalized.sort(
        key=lambda item: (
            item["position"],
            item["parent_id"] or "",
            item["type"],
            item["name"].lower(),
            item["id"],
        )
    )
    return normalized


def build_snapshot(
    client: Any,
    manifest: Manifest,
    *,
    captured_at: str | None = None,
) -> dict[str, Any]:
    guild_id = require_guild_id(manifest)
    guild = client.get_guild(guild_id)
    if not isinstance(guild, dict):
        raise ConfigError(
            f"GET /guilds/{guild_id} returned {type(guild).__name__}, expected an object"
        )
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ConfigError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
    channels = client.get_guild_channels(guild_id)
    if not isinstance(channels, list):
        raise ConfigError(
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, expected a list"
        )

    normalized_roles, role_names = _normalize_roles(roles, guild_id)
    normalized_channels = _normalize_channels(channels, role_names)
    return {
        "captured_at": captured_at or _iso_utc_now(),
        "guild": _extract_guild_metadata(guild, guild_id),
        "roles": normalized_roles,
        "channels": normalized_channels,
    }


def write_snapshot(snapshot: dict[str, Any], output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
