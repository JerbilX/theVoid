from __future__ import annotations

from typing import Any

from thevoid.channel_core import (
    CHANNEL_TYPES,
    READ_ONLY_DENY,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_id_from_response,
    _channel_type,
    _overwrite_for,
    _publish_pinned_notice,
    _require_manifest_guild_id,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    normalize_overwrites,
    notice_text,
    parse_topic_mark,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.discord_client import DiscordAPIError
from thevoid.permissions import (
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)

# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

CHANGELOG_CHANNEL_NAME = "changelog"
CHANGELOG_MARK = "ooc"
CHANGELOG_BOT_ALLOW = VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY
CHANGELOG_OWNER_ALLOW = VIEW_CHANNEL | READ_MESSAGE_HISTORY


def _require_owner_id(manifest: Manifest, guild_id: str, bot_id: str) -> str:
    owner_id = str(manifest.owner_id or "").strip()
    if not owner_id:
        raise ChannelError(
            f"manifest {manifest.path} is missing 'owner_id'; set the owner snowflake "
            "in .thevoid.json before managing #changelog"
        )
    if owner_id == guild_id:
        raise ChannelError(
            "manifest field 'owner_id' must be a user snowflake, not the guild ID"
        )
    if owner_id == bot_id:
        raise ChannelError("manifest field 'owner_id' must not equal the bot user ID")
    return owner_id


def _changelog_overwrites(
    *,
    guild_id: str,
    bot_id: str,
    owner_id: str,
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    updated = upsert_overwrite(
        updated,
        guild_id,
        0,
        deny_add=VIEW_CHANNEL,
        allow_remove=VIEW_CHANNEL,
    )
    updated = ensure_bot_overwrite(updated, bot_id)
    updated = upsert_overwrite(
        updated,
        owner_id,
        1,
        allow_add=CHANGELOG_OWNER_ALLOW,
        allow_remove=READ_ONLY_DENY,
        deny_add=READ_ONLY_DENY,
        deny_remove=CHANGELOG_OWNER_ALLOW,
    )
    return updated


def _require_text_channel(channel: dict[str, Any], channel_id: str) -> None:
    if _channel_type(channel, channel_id) != CHANNEL_TYPES["text"]:
        raise ChannelError(
            f"channel {channel_id} must be a text channel (type 0) for #changelog"
        )


def _find_named_channel(
    client: Any, manifest: Manifest, guild_id: str
) -> dict[str, Any] | None:
    channels = client.get_guild_channels(guild_id)
    if not isinstance(channels, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, "
            "expected a list"
        )
    matches: list[dict[str, Any]] = []
    for entry in channels:
        if not isinstance(entry, dict):
            raise ChannelError(
                f"GET /guilds/{guild_id}/channels returned a non-object entry {entry!r}"
            )
        name = str(entry.get("name") or "").strip().lower()
        if name != CHANGELOG_CHANNEL_NAME:
            continue
        entry_guild_id = str(entry.get("guild_id") or guild_id).strip()
        if entry_guild_id != guild_id:
            raise ChannelError(
                f"channel {entry.get('id')} belongs to guild {entry_guild_id}, "
                f"expected {guild_id}"
            )
        matches.append(entry)
    if not matches:
        return None
    if len(matches) > 1:
        ids = ", ".join(str(entry.get("id") or "(missing id)") for entry in matches)
        raise ChannelError(
            f"multiple #{CHANGELOG_CHANNEL_NAME} channels found in guild {guild_id}: {ids}; "
            "set changelog_channel_id in .thevoid.json explicitly"
        )
    channel = matches[0]
    channel_id = str(channel.get("id") or "").strip()
    if not channel_id:
        raise ChannelError(f"guild channel entry has no id: {channel!r}")
    _require_text_channel(channel, channel_id)
    return channel


def _resolve_existing_channel(
    client: Any, manifest: Manifest, guild_id: str
) -> dict[str, Any] | None:
    configured_id = manifest.changelog_channel_id
    if configured_id:
        try:
            channel = client.get_channel(str(configured_id))
        except DiscordAPIError as exc:
            if exc.status != 404:
                raise
            channel = None
        if channel is not None:
            if not isinstance(channel, dict):
                raise ChannelError(
                    f"channel {configured_id} response is not an object"
                )
            channel_guild_id = str(channel.get("guild_id") or "").strip()
            if not channel_guild_id:
                raise ChannelError(
                    f"channel {configured_id} response is missing guild_id"
                )
            if channel_guild_id != guild_id:
                raise ChannelError(
                    f"channel {configured_id} belongs to guild {channel_guild_id}, "
                    f"but manifest {manifest.path} declares guild_id {guild_id}"
                )
            _require_text_channel(channel, str(configured_id))
            return channel
    return _find_named_channel(client, manifest, guild_id)


def _ensure_pinned_notice(
    client: Any,
    channel_id: str,
    manifest: Manifest,
    bot_id: str,
) -> bool:
    expected = notice_text(manifest.locale, CHANGELOG_MARK)
    pinned = client.get_pinned_messages(channel_id)
    if not isinstance(pinned, list):
        raise ChannelError(
            f"GET /channels/{channel_id}/pins returned {type(pinned).__name__}, "
            "expected a list"
        )
    for message in pinned:
        if not isinstance(message, dict):
            raise ChannelError(
                f"GET /channels/{channel_id}/pins returned a non-object entry {message!r}"
            )
        if str(message.get("content") or "").strip() == expected:
            return False
    _publish_pinned_notice(
        client,
        channel_id,
        manifest.locale,
        CHANGELOG_MARK,
        bot_id=bot_id,
    )
    return True


def ensure_changelog_channel(client: Any, manifest: Manifest) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    bot_id = _bot_user_id(client)
    owner_id = _require_owner_id(manifest, guild_id, bot_id)
    existing = _resolve_existing_channel(client, manifest, guild_id)
    if existing is None:
        overwrites = _changelog_overwrites(
            guild_id=guild_id,
            bot_id=bot_id,
            owner_id=owner_id,
        )
        topic = apply_mark_to_topic(CHANGELOG_MARK)
        payload: dict[str, Any] = {
            "name": CHANGELOG_CHANNEL_NAME,
            "type": CHANNEL_TYPES["text"],
            "topic": topic,
            "permission_overwrites": overwrites,
        }
        created = client.create_channel(guild_id, payload)
        channel_id = _channel_id_from_response(created)
        _publish_pinned_notice(
            client,
            channel_id,
            manifest.locale,
            CHANGELOG_MARK,
            bot_id=bot_id,
        )
        return {
            "channel_id": channel_id,
            "guild_id": guild_id,
            "name": CHANGELOG_CHANNEL_NAME,
            "mark": CHANGELOG_MARK,
            "locale": manifest.locale,
            "action": "created",
            "created": True,
            "changed": True,
            "topic": topic,
            "overwrites": overwrites,
            "pinned_notice_updated": True,
        }

    channel_id = str(existing.get("id") or "").strip()
    if not channel_id:
        raise ChannelError(f"channel response has no id: {existing!r}")
    current_topic = existing.get("topic")
    topic = apply_mark_to_topic(CHANGELOG_MARK, current_topic)
    current_overwrites = existing.get("permission_overwrites") or []
    overwrites = _changelog_overwrites(
        guild_id=guild_id,
        bot_id=bot_id,
        owner_id=owner_id,
    )
    payload = {
        "topic": topic,
        "permission_overwrites": overwrites,
    }
    channel_changed = (
        str(current_topic or "") != topic
        or _canonical_overwrites(current_overwrites)
        != _canonical_overwrites(overwrites)
    )
    current_name = str(existing.get("name") or "")
    if current_name != CHANGELOG_CHANNEL_NAME:
        payload["name"] = CHANGELOG_CHANNEL_NAME
        channel_changed = True
    if channel_changed:
        updated = client.modify_channel(channel_id, payload)
        if not isinstance(updated, dict):
            raise ChannelError(
                f"PATCH /channels/{channel_id} returned {type(updated).__name__}, "
                "expected an object"
            )
    notice_updated = _ensure_pinned_notice(client, channel_id, manifest, bot_id)
    changed = channel_changed or notice_updated
    return {
        "channel_id": channel_id,
        "guild_id": guild_id,
        "name": CHANGELOG_CHANNEL_NAME,
        "mark": CHANGELOG_MARK,
        "locale": manifest.locale,
        "action": "updated" if changed else "unchanged",
        "created": False,
        "changed": changed,
        "topic": topic,
        "overwrites": overwrites,
        "pinned_notice_updated": notice_updated,
    }


def audit_changelog_channel(
    client: Any,
    manifest: Manifest,
    *,
    bot_user_id: str | None = None,
) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    channel_id = str(manifest.changelog_channel_id or "").strip()
    if not channel_id:
        raise ChannelError("manifest is missing 'changelog_channel_id'")
    owner_id = str(manifest.owner_id or "").strip()

    existence_issues: list[str] = []
    channel: dict[str, Any] | None = None
    try:
        fetched = client.get_channel(channel_id)
    except DiscordAPIError as exc:
        if exc.status == 404:
            existence_issues.append(f"channel {channel_id} was not found (HTTP 404)")
        else:
            existence_issues.append(f"GET /channels/{channel_id} failed: {exc}")
    else:
        if isinstance(fetched, dict):
            channel = fetched
            channel_guild_id = str(channel.get("guild_id") or "").strip()
            if not channel_guild_id:
                existence_issues.append(
                    f"channel {channel_id} response is missing guild_id"
                )
            elif channel_guild_id != guild_id:
                existence_issues.append(
                    f"channel {channel_id} belongs to guild {channel_guild_id}, "
                    f"expected {guild_id}"
                )
            raw_type = channel.get("type", 0)
            if isinstance(raw_type, bool):
                existence_issues.append(
                    f"channel {channel_id} has invalid type {raw_type!r}"
                )
            else:
                try:
                    channel_type = int(raw_type)
                except (TypeError, ValueError):
                    existence_issues.append(
                        f"channel {channel_id} has invalid type {raw_type!r}"
                    )
                else:
                    if channel_type != CHANNEL_TYPES["text"]:
                        existence_issues.append(
                            f"channel {channel_id} has type {channel_type}, "
                            "expected text (0)"
                        )
        elif fetched is not None:
            existence_issues.append(
                f"GET /channels/{channel_id} returned {type(fetched).__name__}, "
                "expected an object"
            )
        else:
            existence_issues.append(f"channel {channel_id} was not found")

    dual_mark_issues: list[str] = []
    overwrite_issues: list[str] = []
    if channel is None or existence_issues:
        dual_mark_issues.append(
            "cannot verify [OOC] dual-mark: channel is missing or invalid"
        )
        overwrite_issues.append(
            "cannot verify overwrites: channel is missing or invalid"
        )
    else:
        topic = channel.get("topic")
        if parse_topic_mark(topic) != CHANGELOG_MARK:
            dual_mark_issues.append(
                f"topic must start with [OOC] (got {topic!r})"
            )
        expected_notice = notice_text(manifest.locale, CHANGELOG_MARK)
        get_pins = getattr(client, "get_pinned_messages", None)
        if get_pins is None:
            dual_mark_issues.append(
                f"cannot verify pinned [OOC] notice: GET /channels/{channel_id}/pins "
                "is unavailable"
            )
        else:
            try:
                pinned = get_pins(channel_id)
            except DiscordAPIError as exc:
                dual_mark_issues.append(
                    f"GET /channels/{channel_id}/pins failed: {exc}"
                )
            else:
                if not isinstance(pinned, list):
                    dual_mark_issues.append(
                        f"GET /channels/{channel_id}/pins returned "
                        f"{type(pinned).__name__}, expected a list"
                    )
                elif not any(
                    isinstance(message, dict)
                    and str(message.get("content") or "").strip() == expected_notice
                    for message in pinned
                ):
                    dual_mark_issues.append(
                        f"pinned [OOC] notice for locale {manifest.locale!r} is missing"
                    )

        try:
            normalized = normalize_overwrites(
                channel.get("permission_overwrites") or []
            )
        except ChannelError as exc:
            overwrite_issues.append(str(exc))
            normalized = None
        if normalized is not None:
            resolved_bot_id = (
                str(bot_user_id).strip() if bot_user_id is not None else _bot_user_id(client)
            )
            allowed_overwrites = {
                (str(guild_id), 0),
                (resolved_bot_id, 1),
            }
            if owner_id:
                allowed_overwrites.add((owner_id, 1))
            for overwrite in normalized:
                overwrite_key = (str(overwrite["id"]), int(overwrite["type"]))
                if overwrite_key not in allowed_overwrites:
                    overwrite_issues.append(
                        f"unauthorized permission overwrite for id "
                        f"{overwrite_key[0]} (type {overwrite_key[1]}); #changelog "
                        "allows only @everyone, the bot and owner_id"
                    )
            everyone = _overwrite_for(normalized, guild_id, 0)
            if everyone is None:
                overwrite_issues.append(
                    "@everyone is missing the explicit VIEW_CHANNEL deny"
                )
            else:
                allow = int(everyone["allow"])
                deny = int(everyone["deny"])
                if not (deny & VIEW_CHANNEL):
                    overwrite_issues.append(
                        "@everyone is missing the explicit VIEW_CHANNEL deny"
                    )
                if allow & VIEW_CHANNEL:
                    overwrite_issues.append(
                        "@everyone has a conflicting VIEW_CHANNEL allow"
                    )
            bot_overwrite = _overwrite_for(normalized, resolved_bot_id, 1)
            if bot_overwrite is None:
                overwrite_issues.append(
                    f"bot {resolved_bot_id} overwrite is missing "
                    "(VIEW_CHANNEL/SEND_MESSAGES/READ_MESSAGE_HISTORY)"
                )
            else:
                allow = int(bot_overwrite["allow"])
                deny = int(bot_overwrite["deny"])
                if (allow & CHANGELOG_BOT_ALLOW) != CHANGELOG_BOT_ALLOW:
                    overwrite_issues.append(
                        f"bot {resolved_bot_id} overwrite is missing required allow "
                        "bits VIEW_CHANNEL/SEND_MESSAGES/READ_MESSAGE_HISTORY"
                    )
                if deny & CHANGELOG_BOT_ALLOW:
                    overwrite_issues.append(
                        f"bot {resolved_bot_id} overwrite denies required bits "
                        "VIEW_CHANNEL/SEND_MESSAGES/READ_MESSAGE_HISTORY"
                    )
            if not owner_id:
                overwrite_issues.append(
                    "manifest is missing 'owner_id'; cannot verify owner read-only overwrite"
                )
            else:
                owner_overwrite = _overwrite_for(normalized, owner_id, 1)
                if owner_overwrite is None:
                    overwrite_issues.append(
                        f"owner {owner_id} read-only overwrite is missing "
                        "(allow VIEW_CHANNEL/READ_MESSAGE_HISTORY, deny SEND_MESSAGES)"
                    )
                else:
                    allow = int(owner_overwrite["allow"])
                    deny = int(owner_overwrite["deny"])
                    if (allow & CHANGELOG_OWNER_ALLOW) != CHANGELOG_OWNER_ALLOW:
                        overwrite_issues.append(
                            f"owner {owner_id} overwrite is missing allow bits "
                            "VIEW_CHANNEL/READ_MESSAGE_HISTORY"
                        )
                    if allow & READ_ONLY_DENY:
                        overwrite_issues.append(
                            f"owner {owner_id} overwrite must not allow "
                            "SEND_MESSAGES or thread creation (read-only)"
                        )
                    if not (deny & SEND_MESSAGES):
                        overwrite_issues.append(
                            f"owner {owner_id} overwrite is missing the SEND_MESSAGES deny"
                        )
                    if deny & CHANGELOG_OWNER_ALLOW:
                        overwrite_issues.append(
                            f"owner {owner_id} overwrite has a conflicting deny on "
                            "VIEW_CHANNEL/READ_MESSAGE_HISTORY"
                        )

    issues = existence_issues + dual_mark_issues + overwrite_issues
    return {
        "configured": True,
        "channel_id": channel_id,
        "name": channel.get("name") if isinstance(channel, dict) else None,
        "topic": channel.get("topic") if isinstance(channel, dict) else None,
        "exists": not existence_issues,
        "exists_ok": not existence_issues,
        "dual_mark_ok": not dual_mark_issues,
        "overwrites_ok": not overwrite_issues,
        "ok": not issues,
        "issues": issues,
        "existence_issues": existence_issues,
        "dual_mark_issues": dual_mark_issues,
        "overwrite_issues": overwrite_issues,
    }
