from __future__ import annotations

from typing import Any, Iterable, Mapping

from thevoid.channel_core import ChannelError, _bot_user_id, _require_manifest_guild_id
from thevoid.config import Manifest
from thevoid.permissions import ADMINISTRATOR, LEAST_PRIVILEGE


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
        raise ChannelError(
            f"GET /guilds/{guild_id}/members/{bot_user_id} returned "
            f"{type(member).__name__}, expected an object while resolving bot-managed "
            "roles without tags.bot_id"
        )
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


def _int_or_zero(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def list_guild_roles(client: Any, manifest: Manifest) -> list[dict[str, Any]]:
    guild_id = _require_manifest_guild_id(manifest)
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
    entries: list[dict[str, Any]] = []
    for role in roles:
        if not isinstance(role, dict):
            continue
        role_id = str(role.get("id") or "").strip()
        if not role_id:
            continue
        raw_tags = role.get("tags")
        entries.append(
            {
                "id": role_id,
                "name": str(role.get("name") or ""),
                "position": _int_or_zero(role.get("position")),
                "color": _int_or_zero(role.get("color")),
                "hoist": bool(role.get("hoist", False)),
                "mentionable": bool(role.get("mentionable", False)),
                "managed": bool(role.get("managed", False)),
                "permissions": str(role.get("permissions", "0")),
                "tags": dict(raw_tags) if isinstance(raw_tags, dict) else {},
                "is_everyone": role_id == guild_id,
            }
        )
    entries.sort(key=lambda item: (-item["position"], item["name"].lower(), item["id"]))
    return entries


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
                        "previous_permissions": str(bits),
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
                        "previous_permissions": str(bits),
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
