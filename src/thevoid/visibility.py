from __future__ import annotations

from typing import Any, Iterable

from thevoid.channel_core import (
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _overwrite_for,
    _require_channel_for_manifest,
    ensure_bot_overwrite,
    normalize_overwrites,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.permissions import BOT_OVERWRITE_ALLOW, VIEW_CHANNEL
from thevoid.roles import _declared_rank_role_ids, _resolve_rank_role_ids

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
