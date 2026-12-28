from __future__ import annotations

import re
from typing import Any, Iterable

from thevoid.channel_copy import _fetch_channel_messages
from thevoid.channel_core import CHANNEL_TYPES, MESSAGE_CONTENT_LIMIT, ChannelError, _channel_type
from thevoid.config import Manifest
from thevoid.discord_client import DiscordAPIError

FORUM_NAME = "character-profiles"
THREAD_TYPES = (11, 12)

_SNOWFLAKE_RE = re.compile(r"^\d{1,20}$")
_HEADER_LINE_RE = re.compile(
    r"^\[(?=[^\]\r\n]*(?:\d|timestamp))[^\]\r\n]+\][ \t]+[^\r\n]+:[ \t]*$",
    re.IGNORECASE,
)


class ProfileClaimError(Exception):
    def __init__(
        self,
        code: str,
        detail: str,
        *,
        message_id: str | None = None,
    ) -> None:
        self.code = code
        self.detail = detail
        self.message_id = message_id
        super().__init__(detail)


def normalize_message_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProfileClaimError("missing_message_id", "message_id must be a non-empty string")
    cleaned = value.strip()
    if not _SNOWFLAKE_RE.match(cleaned):
        raise ProfileClaimError(
            "invalid_message_id",
            f"invalid message_id {value!r}: expected a numeric Discord snowflake",
            message_id=cleaned,
        )
    return cleaned


def _is_migrated_header_line(line: str) -> bool:
    return bool(_HEADER_LINE_RE.match(line.rstrip("\r\n")))


def clean_migrated_headers(content: str) -> str:
    if not isinstance(content, str):
        raise ProfileClaimError(
            "invalid_response",
            f"migrated content must be a string, got {type(content).__name__}",
        )
    return "".join(
        line for line in content.splitlines(keepends=True) if not _is_migrated_header_line(line)
    )


def split_content_blocks(
    content: str, limit: int = MESSAGE_CONTENT_LIMIT
) -> list[str]:
    if not isinstance(content, str) or not content.strip():
        raise ProfileClaimError("empty_content", "claimable content is empty")
    if limit <= 0:
        raise ProfileClaimError("invalid_response", f"content limit must be positive, got {limit}")
    if len(content) <= limit:
        return [content]
    chunks: list[str] = []
    remaining = content
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        else:
            cut += 1
        chunk = remaining[:cut]
        if not chunk.strip():
            raise ProfileClaimError(
                "invalid_response",
                f"failed to split content within Discord's {limit}-character limit",
            )
        chunks.append(chunk)
        remaining = remaining[cut:]
    if remaining.strip():
        chunks.append(remaining)
    if not chunks or any(
        not chunk.strip() or len(chunk) > limit for chunk in chunks
    ):
        raise ProfileClaimError(
            "invalid_response",
            f"failed to split content within Discord's {limit}-character limit",
        )
    return chunks


def _map_discord_error(
    exc: DiscordAPIError,
    *,
    not_found_code: str,
    detail: str,
    message_id: str | None = None,
) -> ProfileClaimError | None:
    if exc.status == 403:
        return ProfileClaimError("access_denied", f"{detail}: {exc}")
    if exc.status == 404:
        return ProfileClaimError(not_found_code, f"{detail}: {exc}", message_id=message_id)
    return None


def _require_guild_id(manifest: Manifest) -> str:
    guild_id = str(getattr(manifest, "guild_id", None) or "").strip()
    if not guild_id:
        raise ProfileClaimError(
            "invalid_response",
            "manifest is missing 'guild_id'; cannot locate the character-profiles forum",
        )
    return guild_id


def find_character_profiles_forum(
    client: Any, guild_id: str, *, channels: list[dict[str, Any]] | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if channels is None:
        try:
            channels = client.get_guild_channels(guild_id)
        except DiscordAPIError as exc:
            mapped = _map_discord_error(
                exc,
                not_found_code="forum_not_found",
                detail=f"cannot list channels for guild {guild_id}",
            )
            if mapped is not None:
                raise mapped from exc
            raise
    if not isinstance(channels, list):
        raise ProfileClaimError(
            "invalid_response",
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, expected a list",
        )
    matches: list[dict[str, Any]] = []
    for entry in channels:
        if not isinstance(entry, dict):
            raise ProfileClaimError(
                "invalid_response",
                f"GET /guilds/{guild_id}/channels returned a non-object entry",
            )
        channel_id = str(entry.get("id") or "").strip()
        if not channel_id:
            raise ProfileClaimError(
                "invalid_response",
                f"GET /guilds/{guild_id}/channels returned a channel without id",
            )
        try:
            channel_type = _channel_type(entry, channel_id)
        except ChannelError as exc:
            raise ProfileClaimError("invalid_response", str(exc)) from exc
        name = str(entry.get("name") or "").strip()
        if channel_type == CHANNEL_TYPES["forum"] and name.casefold() == FORUM_NAME:
            matches.append(entry)
    if not matches:
        raise ProfileClaimError(
            "forum_not_found",
            f"forum {FORUM_NAME!r} was not found in guild {guild_id}",
        )
    if len(matches) > 1:
        raise ProfileClaimError(
            "forum_ambiguous",
            f"multiple forums named {FORUM_NAME!r} were found in guild {guild_id}",
        )
    return matches[0], channels


def _get_channel_or_none(client: Any, channel_id: str) -> dict[str, Any] | None:
    try:
        channel = client.get_channel(channel_id)
    except DiscordAPIError as exc:
        if exc.status == 404:
            return None
        mapped = _map_discord_error(
            exc,
            not_found_code="not_found",
            detail=f"cannot read channel {channel_id}",
            message_id=channel_id,
        )
        if mapped is not None:
            raise mapped from exc
        raise
    if channel is None or channel == {}:
        return None
    if not isinstance(channel, dict):
        raise ProfileClaimError(
            "invalid_response",
            f"GET /channels/{channel_id} returned {type(channel).__name__}, expected an object",
        )
    return channel


def _thread_id_from_channel(
    channel: dict[str, Any], *, guild_id: str, forum_id: str
) -> str:
    channel_id = str(channel.get("id") or "").strip()
    if not channel_id:
        raise ProfileClaimError(
            "invalid_response", "channel response is missing id"
        )
    channel_guild = str(channel.get("guild_id") or "").strip()
    if channel_guild and channel_guild != guild_id:
        raise ProfileClaimError(
            "outside_forum",
            f"channel {channel_id} belongs to guild {channel_guild}, not {guild_id}",
        )
    try:
        channel_type = _channel_type(channel, channel_id)
    except ChannelError as exc:
        raise ProfileClaimError("invalid_response", str(exc)) from exc
    if channel_type not in THREAD_TYPES:
        raise ProfileClaimError(
            "outside_forum",
            f"channel {channel_id} (type {channel_type}) is not a thread in forum {FORUM_NAME!r}",
        )
    parent_id = str(channel.get("parent_id") or "").strip()
    if parent_id != forum_id:
        raise ProfileClaimError(
            "outside_forum",
            f"thread {channel_id} belongs to channel {parent_id or 'unknown'}, "
            f"not forum {forum_id}",
        )
    return channel_id


def _thread_list(response: Any, source: str) -> list[Any]:
    if isinstance(response, dict):
        items = response.get("threads")
    elif isinstance(response, list):
        items = response
    else:
        raise ProfileClaimError(
            "invalid_response",
            f"{source} returned {type(response).__name__}, expected an object or list",
        )
    if not isinstance(items, list):
        raise ProfileClaimError(
            "invalid_response",
            f"{source} response is missing a 'threads' list",
        )
    return items


def _collect_forum_thread_ids(
    client: Any,
    *,
    guild_id: str,
    forum_id: str,
    guild_channels: Iterable[dict[str, Any]],
) -> list[str]:
    found: dict[str, None] = {}

    def add_channel(channel: Any, source: str) -> None:
        if not isinstance(channel, dict):
            raise ProfileClaimError(
                "invalid_response", f"{source} returned a non-object thread entry"
            )
        channel_id = str(channel.get("id") or "").strip()
        if not channel_id:
            raise ProfileClaimError(
                "invalid_response", f"{source} returned a thread without id"
            )
        channel_guild = str(channel.get("guild_id") or "").strip()
        if channel_guild and channel_guild != guild_id:
            return
        try:
            channel_type = _channel_type(channel, channel_id)
        except ChannelError as exc:
            raise ProfileClaimError("invalid_response", str(exc)) from exc
        if channel_type not in THREAD_TYPES:
            return
        if str(channel.get("parent_id") or "").strip() != forum_id:
            return
        found.setdefault(channel_id, None)

    for channel in guild_channels:
        add_channel(channel, "guild channel listing")

    active_getter = getattr(client, "get_active_guild_threads", None)
    if callable(active_getter):
        try:
            active_response = active_getter(guild_id)
        except DiscordAPIError as exc:
            mapped = _map_discord_error(
                exc,
                not_found_code="forum_not_found",
                detail=f"cannot list active threads for guild {guild_id}",
            )
            if mapped is not None:
                raise mapped from exc
            raise
        for thread in _thread_list(active_response, "active guild threads"):
            add_channel(thread, "active guild threads")

    archived_getter = getattr(client, "get_archived_public_threads", None)
    if callable(archived_getter):
        before: str | None = None
        seen_cursors: set[str] = set()
        while True:
            try:
                archived_response = archived_getter(forum_id, before=before)
            except DiscordAPIError as exc:
                mapped = _map_discord_error(
                    exc,
                    not_found_code="forum_not_found",
                    detail=f"cannot list archived threads for forum {forum_id}",
                )
                if mapped is not None:
                    raise mapped from exc
                raise
            items = _thread_list(
                archived_response, f"archived threads for forum {forum_id}"
            )
            for thread in items:
                add_channel(thread, "archived threads")
            if not isinstance(archived_response, dict) or not archived_response.get(
                "has_more"
            ):
                break
            if not items:
                raise ProfileClaimError(
                    "invalid_response",
                    "archived thread pagination reported has_more without threads",
                )
            last = items[-1]
            if not isinstance(last, dict):
                raise ProfileClaimError(
                    "invalid_response",
                    "archived thread pagination returned a non-object entry",
                )
            metadata = last.get("thread_metadata")
            if not isinstance(metadata, dict):
                raise ProfileClaimError(
                    "invalid_response",
                    "archived thread is missing thread_metadata.archive_timestamp",
                )
            cursor = str(metadata.get("archive_timestamp") or "").strip()
            if not cursor:
                raise ProfileClaimError(
                    "invalid_response",
                    "archived thread is missing thread_metadata.archive_timestamp",
                )
            if cursor in seen_cursors:
                raise ProfileClaimError(
                    "invalid_response",
                    "archived thread pagination did not advance",
                )
            seen_cursors.add(cursor)
            before = cursor
    return list(found)


def _fetch_thread_messages(
    client: Any, thread_id: str, *, message_id: str | None = None
) -> list[dict[str, Any]]:
    try:
        messages = _fetch_channel_messages(client, thread_id)
    except DiscordAPIError as exc:
        mapped = _map_discord_error(
            exc,
            not_found_code="not_found",
            detail=f"cannot read messages of thread {thread_id}",
            message_id=message_id or thread_id,
        )
        if mapped is not None:
            raise mapped from exc
        raise
    return messages


def _starts_with_migrated_header(content: str) -> bool:
    if not content:
        return False
    first_line = content.splitlines()[0]
    return _is_migrated_header_line(first_line)


def _join_message_contents(messages: Iterable[dict[str, Any]], thread_id: str) -> str:
    contents: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            raise ProfileClaimError(
                "invalid_response",
                f"thread {thread_id} returned a non-object message",
            )
        content = message.get("content")
        if content is None:
            continue
        if not isinstance(content, str):
            raise ProfileClaimError(
                "invalid_response",
                f"thread {thread_id} message content must be a string, "
                f"got {type(content).__name__}",
            )
        contents.append(content)
    result = ""
    for content in contents:
        if (
            result
            and content
            and _starts_with_migrated_header(content)
            and not result.endswith("\n")
        ):
            result += "\n"
        result += content
    return result


def resolve_claim_content(
    client: Any, manifest: Manifest, message_id: str
) -> str:
    # Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
    # Discord API v10 cannot create a forum thread with another user as owner_id
    # (a bot can only create threads owned by itself). This flow returns the
    # cleaned migrated content ephemerally so the invoking user can publish it
    # as a native post owned by them (Option B).
    target_id = normalize_message_id(message_id)
    guild_id = _require_guild_id(manifest)
    forum, guild_channels = find_character_profiles_forum(client, guild_id)
    forum_id = str(forum.get("id") or "").strip()
    if not forum_id:
        raise ProfileClaimError(
            "invalid_response", f"forum {FORUM_NAME!r} response is missing id"
        )

    target_channel = _get_channel_or_none(client, target_id)
    thread_id: str | None = None
    messages: list[dict[str, Any]] | None = None
    if target_channel is not None:
        thread_id = _thread_id_from_channel(
            target_channel, guild_id=guild_id, forum_id=forum_id
        )
    else:
        candidate_ids = _collect_forum_thread_ids(
            client,
            guild_id=guild_id,
            forum_id=forum_id,
            guild_channels=guild_channels,
        )
        if target_id in candidate_ids:
            thread_id = target_id
        else:
            for candidate_id in candidate_ids:
                try:
                    candidate_messages = _fetch_thread_messages(
                        client, candidate_id, message_id=target_id
                    )
                except ProfileClaimError as exc:
                    if exc.code == "not_found":
                        continue
                    raise
                if any(
                    str(item.get("id") or "").strip() == target_id
                    for item in candidate_messages
                ):
                    thread_id = candidate_id
                    messages = candidate_messages
                    break
        if thread_id is None:
            raise ProfileClaimError(
                "not_found",
                f"no message or thread {target_id!r} was found in forum {FORUM_NAME!r}",
                message_id=target_id,
            )

    if messages is None:
        messages = _fetch_thread_messages(client, thread_id, message_id=target_id)
    raw_content = _join_message_contents(messages, thread_id)
    cleaned = clean_migrated_headers(raw_content)
    if not cleaned.strip():
        raise ProfileClaimError(
            "empty_content",
            f"message or thread {target_id!r} has no claimable content after removing headers",
            message_id=target_id,
        )
    return cleaned
