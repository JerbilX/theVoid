# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

from __future__ import annotations

from typing import Any, Iterable

from thevoid.channel_core import (
    CHANNEL_TYPES,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_id_from_response,
    _channel_type,
    _overwrite_for,
    _require_manifest_guild_id,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    normalize_overwrites,
    parse_topic_mark,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    VIEW_CHANNEL,
)

BUG_REPORTS_CHANNEL_NAME = "bug-reports"
BUG_REPORTS_MARK = "ooc"
BUG_REPORTS_EVERYONE_ALLOW = (
    VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY | SEND_MESSAGES_IN_THREADS
)
NOTICES_CHANNEL_NAMES = frozenset({"notices", "avisos"})

BUG_REPORTS_TOPICS = {
    "en": (
        "Bug reports and server issues (always open, including during maintenance)"
    ),
    "es": (
        "Reporte de bugs y problemas del servidor "
        "(siempre abierto, incluso durante mantenimientos)"
    ),
}

BUG_REPORTS_INTRO_MESSAGES = {
    "en": (
        "@everyone This channel is exclusively for reporting bugs and server issues. "
        "It stays open even during maintenance. Please use other channels for general "
        "chat and roleplay."
    ),
    "es": (
        "@everyone Este canal es de uso exclusivo para reportar bugs y problemas del "
        "servidor. Permanece abierto incluso durante mantenimientos. Por favor, usen "
        "los demás canales para charla general y rol."
    ),
}


def _normalize_channel_name(value: Any) -> str:
    text = str(value or "").strip()
    while text.startswith("#"):
        text = text[1:].strip()
    return text.lower()


def _is_top_level(channel: dict[str, Any]) -> bool:
    parent_raw = channel.get("parent_id")
    return parent_raw is None or not str(parent_raw).strip()


def is_bug_reports_channel(channel: dict[str, Any]) -> bool:
    if not isinstance(channel, dict):
        return False
    if not _is_top_level(channel):
        return False
    raw_type = channel.get("type", 0)
    if isinstance(raw_type, bool):
        return False
    try:
        channel_type = int(raw_type)
    except (TypeError, ValueError):
        return False
    if channel_type != CHANNEL_TYPES["text"]:
        return False
    return _normalize_channel_name(channel.get("name")) == BUG_REPORTS_CHANNEL_NAME


def _validate_locale(locale: str) -> str:
    if locale not in BUG_REPORTS_INTRO_MESSAGES:
        raise ChannelError(
            f"unsupported locale {locale!r}; expected one of "
            f"{tuple(BUG_REPORTS_INTRO_MESSAGES)}"
        )
    return locale


def _fetch_guild_channels(client: Any, guild_id: str) -> list[dict[str, Any]]:
    channels = client.get_guild_channels(guild_id)
    if not isinstance(channels, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, "
            "expected a list"
        )
    result: list[dict[str, Any]] = []
    for entry in channels:
        if not isinstance(entry, dict):
            raise ChannelError(
                f"GET /guilds/{guild_id}/channels returned a non-object entry {entry!r}"
            )
        entry_guild_id = str(entry.get("guild_id") or guild_id).strip()
        if entry_guild_id != guild_id:
            raise ChannelError(
                f"channel {entry.get('id')} belongs to guild {entry_guild_id}, "
                f"expected {guild_id}"
            )
        result.append(entry)
    return result


def _find_bug_reports_matches(channels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        channel
        for channel in channels
        if _normalize_channel_name(channel.get("name")) == BUG_REPORTS_CHANNEL_NAME
    ]


def _desired_position(channels: list[dict[str, Any]]) -> int | None:
    for channel in channels:
        if not _is_top_level(channel):
            continue
        if _normalize_channel_name(channel.get("name")) in NOTICES_CHANNEL_NAMES:
            raw_pos = channel.get("position")
            if isinstance(raw_pos, int) and not isinstance(raw_pos, bool):
                return raw_pos + 1
    return None


def _desired_topic(channel: dict[str, Any] | None, locale: str) -> str:
    existing_raw = channel.get("topic") if isinstance(channel, dict) else None
    existing_text = str(existing_raw).strip() if existing_raw is not None else ""
    if existing_text and parse_topic_mark(existing_text) == BUG_REPORTS_MARK:
        return existing_text
    description = existing_text or BUG_REPORTS_TOPICS[locale]
    return apply_mark_to_topic(BUG_REPORTS_MARK, description)


def _bug_reports_overwrites(
    current: Iterable[dict[str, Any]] | None,
    *,
    guild_id: str,
    bot_id: str,
) -> list[dict[str, Any]]:
    updated = normalize_overwrites(current)
    updated = upsert_overwrite(
        updated,
        guild_id,
        0,
        allow_add=BUG_REPORTS_EVERYONE_ALLOW,
        deny_remove=BUG_REPORTS_EVERYONE_ALLOW,
    )
    cleaned: list[dict[str, Any]] = []
    for entry in updated:
        if entry["id"] in (guild_id, bot_id):
            cleaned.append(entry)
            continue
        allow_val = int(entry["allow"])
        new_deny = int(entry["deny"]) & ~BUG_REPORTS_EVERYONE_ALLOW
        if allow_val == 0 and new_deny == 0:
            continue
        cleaned.append(
            {
                "id": entry["id"],
                "type": entry["type"],
                "allow": str(allow_val),
                "deny": str(new_deny),
            }
        )
    return ensure_bot_overwrite(cleaned, bot_id)


def ensure_bug_reports_channel(
    client: Any,
    manifest: Manifest,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    locale = _validate_locale(manifest.locale)
    bot_id = _bot_user_id(client)
    channels = _fetch_guild_channels(client, guild_id)
    matches = _find_bug_reports_matches(channels)
    if len(matches) > 1:
        ids = ", ".join(str(entry.get("id") or "(missing id)") for entry in matches)
        raise ChannelError(
            f"multiple #{BUG_REPORTS_CHANNEL_NAME} channels found in guild "
            f"{guild_id}: {ids}"
        )

    desired_pos = _desired_position(channels)
    intro_message = BUG_REPORTS_INTRO_MESSAGES[locale]

    if not matches:
        desired_topic = _desired_topic(None, locale)
        desired_overwrites = _bug_reports_overwrites(
            [], guild_id=guild_id, bot_id=bot_id
        )
        payload: dict[str, Any] = {
            "name": BUG_REPORTS_CHANNEL_NAME,
            "type": CHANNEL_TYPES["text"],
            "parent_id": None,
            "topic": desired_topic,
            "permission_overwrites": desired_overwrites,
        }
        if desired_pos is not None:
            payload["position"] = desired_pos

        if dry_run:
            return {
                "action": "would_create",
                "channel_id": None,
                "name": BUG_REPORTS_CHANNEL_NAME,
                "created": False,
                "updated": False,
                "changed": True,
                "dry_run": True,
                "parent_id": None,
                "position": desired_pos,
                "topic": desired_topic,
                "permission_overwrites": desired_overwrites,
                "intro_message": intro_message,
                "intro_published": False,
                "intro_message_id": None,
            }

        created = client.create_channel(guild_id, payload)
        channel_id = _channel_id_from_response(created)
        message = client.create_message(channel_id, intro_message)
        if not isinstance(message, dict) or not message.get("id"):
            raise ChannelError(
                f"POST /channels/{channel_id}/messages for #{BUG_REPORTS_CHANNEL_NAME} "
                f"intro returned no message id: {message!r}"
            )
        return {
            "action": "created",
            "channel_id": channel_id,
            "name": BUG_REPORTS_CHANNEL_NAME,
            "created": True,
            "updated": False,
            "changed": True,
            "dry_run": False,
            "parent_id": None,
            "position": desired_pos,
            "topic": desired_topic,
            "permission_overwrites": desired_overwrites,
            "intro_message": intro_message,
            "intro_published": True,
            "intro_message_id": str(message["id"]),
        }

    existing = matches[0]
    channel_id = str(existing.get("id") or "").strip()
    if not channel_id:
        raise ChannelError(
            f"#{BUG_REPORTS_CHANNEL_NAME} in guild {guild_id} is missing channel id"
        )
    channel_type = _channel_type(existing, channel_id)
    if channel_type != CHANNEL_TYPES["text"]:
        raise ChannelError(
            f"channel {channel_id} has type {channel_type}; "
            f"#{BUG_REPORTS_CHANNEL_NAME} must be a text channel (type 0)"
        )

    current_overwrites = normalize_overwrites(existing.get("permission_overwrites"))
    desired_overwrites = _bug_reports_overwrites(
        current_overwrites, guild_id=guild_id, bot_id=bot_id
    )
    desired_topic = _desired_topic(existing, locale)
    current_topic = str(existing.get("topic") or "").strip()

    patch: dict[str, Any] = {}
    if not _is_top_level(existing):
        patch["parent_id"] = None
    if current_topic != desired_topic:
        patch["topic"] = desired_topic
    if _canonical_overwrites(current_overwrites) != _canonical_overwrites(
        desired_overwrites
    ):
        patch["permission_overwrites"] = desired_overwrites
    if desired_pos is not None and existing.get("position") != desired_pos:
        patch["position"] = desired_pos

    changed = bool(patch)
    updated = False
    if changed and not dry_run:
        response = client.modify_channel(channel_id, patch)
        if not isinstance(response, dict):
            raise ChannelError(
                f"PATCH /channels/{channel_id} returned {type(response).__name__}, "
                "expected an object"
            )
        updated = True

    action = (
        ("would_update" if dry_run else "updated") if changed else "unchanged"
    )
    return {
        "action": action,
        "channel_id": channel_id,
        "name": str(existing.get("name") or BUG_REPORTS_CHANNEL_NAME),
        "created": False,
        "updated": updated,
        "changed": changed,
        "dry_run": bool(dry_run),
        "parent_id": None,
        "position": desired_pos if desired_pos is not None else existing.get("position"),
        "topic": desired_topic,
        "permission_overwrites": desired_overwrites,
        "intro_message": intro_message,
        "intro_published": False,
        "intro_message_id": None,
    }


def audit_bug_reports_channel(
    client: Any,
    manifest: Manifest,
    *,
    bot_user_id: str | None = None,
) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    resolved_bot_id = bot_user_id or _bot_user_id(client)
    channels = _fetch_guild_channels(client, guild_id)
    matches = _find_bug_reports_matches(channels)
    if not matches:
        return {
            "found": False,
            "ok": False,
            "channel_id": None,
            "name": BUG_REPORTS_CHANNEL_NAME,
            "exists_ok": False,
            "existence_issues": [
                f"#{BUG_REPORTS_CHANNEL_NAME} channel not found in guild {guild_id}"
            ],
            "topic_ok": False,
            "topic_issues": [],
            "overwrites_ok": False,
            "overwrite_issues": [],
        }

    existence_issues: list[str] = []
    topic_issues: list[str] = []
    overwrite_issues: list[str] = []

    if len(matches) > 1:
        ids = ", ".join(str(entry.get("id") or "(missing id)") for entry in matches)
        existence_issues.append(
            f"multiple #{BUG_REPORTS_CHANNEL_NAME} channels found: {ids}"
        )

    channel = matches[0]
    channel_id = str(channel.get("id") or "").strip()
    channel_name = str(channel.get("name") or BUG_REPORTS_CHANNEL_NAME)

    if not channel_id:
        existence_issues.append(f"#{BUG_REPORTS_CHANNEL_NAME} is missing channel id")
    else:
        channel_type = _channel_type(channel, channel_id)
        if channel_type != CHANNEL_TYPES["text"]:
            existence_issues.append(
                f"#{BUG_REPORTS_CHANNEL_NAME} ({channel_id}) has type {channel_type}; "
                "expected text channel (0)"
            )
    if not _is_top_level(channel):
        existence_issues.append(
            f"#{BUG_REPORTS_CHANNEL_NAME} ({channel_id}) is not top-level "
            f"(parent_id={channel.get('parent_id')!r})"
        )

    topic = str(channel.get("topic") or "").strip()
    if parse_topic_mark(topic) != BUG_REPORTS_MARK:
        topic_issues.append(
            f"#{BUG_REPORTS_CHANNEL_NAME} ({channel_id}) topic is missing [{BUG_REPORTS_MARK.upper()}] mark"
        )

    overwrites = normalize_overwrites(channel.get("permission_overwrites"))
    everyone = _overwrite_for(overwrites, guild_id, 0)
    if everyone is None:
        overwrite_issues.append(
            "@everyone overwrite missing on #bug-reports"
        )
    else:
        missing_allow = BUG_REPORTS_EVERYONE_ALLOW & ~int(everyone["allow"])
        bad_deny = BUG_REPORTS_EVERYONE_ALLOW & int(everyone["deny"])
        if missing_allow:
            overwrite_issues.append(
                f"@everyone is missing allow bits {missing_allow} on #bug-reports"
            )
        if bad_deny:
            overwrite_issues.append(
                f"@everyone has denied bits {bad_deny} on #bug-reports"
            )

    bot_ow = _overwrite_for(overwrites, resolved_bot_id, 1)
    if bot_ow is None:
        overwrite_issues.append(
            f"bot overwrite ({resolved_bot_id}) missing on #bug-reports (ADR-0001)"
        )
    else:
        missing_bot_allow = BOT_OVERWRITE_ALLOW & ~int(bot_ow["allow"])
        bad_bot_deny = BOT_OVERWRITE_ALLOW & int(bot_ow["deny"])
        if missing_bot_allow:
            overwrite_issues.append(
                f"bot overwrite missing allow bits {missing_bot_allow} on #bug-reports"
            )
        if bad_bot_deny:
            overwrite_issues.append(
                f"bot overwrite has denied bits {bad_bot_deny} on #bug-reports"
            )

    for entry in overwrites:
        if entry["id"] in (guild_id, resolved_bot_id):
            continue
        denied = int(entry["deny"]) & BUG_REPORTS_EVERYONE_ALLOW
        if denied:
            overwrite_issues.append(
                f"overwrite {entry['id']} denies bits {denied} on #bug-reports"
            )

    exists_ok = not existence_issues
    topic_ok = not topic_issues
    overwrites_ok = not overwrite_issues
    return {
        "found": True,
        "ok": exists_ok and topic_ok and overwrites_ok,
        "channel_id": channel_id,
        "name": channel_name,
        "exists_ok": exists_ok,
        "existence_issues": existence_issues,
        "topic_ok": topic_ok,
        "topic_issues": topic_issues,
        "overwrites_ok": overwrites_ok,
        "overwrite_issues": overwrite_issues,
    }
