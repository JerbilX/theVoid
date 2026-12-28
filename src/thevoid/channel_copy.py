from __future__ import annotations

import json
from typing import Any

from thevoid.channel_core import (
    CHANNEL_TYPES,
    MESSAGE_CONTENT_LIMIT,
    MESSAGES_PAGE_LIMIT,
    ChannelError,
    _channel_type,
    _detect_channel_mark,
    _require_channel_for_manifest,
)
from thevoid.config import Manifest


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
