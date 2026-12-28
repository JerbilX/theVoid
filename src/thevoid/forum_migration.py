from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from thevoid.channel_copy import (
    _attachment_lines,
    _author_label,
    _fetch_channel_messages,
)
from thevoid.channel_core import (
    CHANNEL_TYPES,
    MESSAGE_CONTENT_LIMIT,
    READ_ONLY_DENY,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_type,
    _detect_channel_mark,
    _require_category_parent,
    _require_channel_for_manifest,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    normalize_mark,
    normalize_overwrites,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.permissions import SEND_MESSAGES, VIEW_CHANNEL
from thevoid.roles import _declared_rank_role_ids

# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md

MAX_FORUM_TAGS = 20
DEFAULT_FORUM_LAYOUT = 1
DEFAULT_FORUM_SORT_ORDER = 1
THREAD_CREATED_MESSAGE_TYPE = 18
DIRECTORY_TAG_NAME = "Directory"
DIRECTORY_THREAD_NAME = "📋 Character Directory"
DIRECTORY_FLAG_PINNED = 1 << 1
ACTIVE_TAG_NAME = "Active"
INACTIVE_TAG_NAME = "Inactive"
ARCHIVE_DENY = VIEW_CHANNEL | SEND_MESSAGES | READ_ONLY_DENY

_LAYOUT_ALIASES = {
    "0": 0,
    "not_set": 0,
    "default": 0,
    "1": 1,
    "list": 1,
    "list_view": 1,
    "2": 2,
    "gallery": 2,
    "gallery_view": 2,
}
_SORT_ALIASES = {
    "0": 0,
    "latest": 0,
    "latest_activity": 0,
    "activity": 0,
    "1": 1,
    "creation": 1,
    "creation_date": 1,
}
_URL_RE = re.compile(r"https?://\S+")


def _parse_choice(value: Any, aliases: Mapping[str, int], name: str) -> int:
    if isinstance(value, bool):
        raise ChannelError(f"{name} must be one of {sorted(set(aliases.values()))}, got {value!r}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        key = value.strip().lower()
        if key not in aliases:
            allowed = ", ".join(sorted(aliases))
            raise ChannelError(
                f"unsupported {name} {value!r}; expected one of {allowed}"
            )
        parsed = aliases[key]
    else:
        allowed = ", ".join(sorted(aliases))
        raise ChannelError(
            f"unsupported {name} {value!r}; expected one of {allowed}"
        )
    if parsed not in set(aliases.values()):
        raise ChannelError(
            f"unsupported {name} {value!r}; expected one of {sorted(set(aliases.values()))}"
        )
    return parsed


def _parse_layout(value: Any) -> int:
    return _parse_choice(
        DEFAULT_FORUM_LAYOUT if value is None else value, _LAYOUT_ALIASES, "layout"
    )


def _parse_sort_order(value: Any) -> int:
    return _parse_choice(
        DEFAULT_FORUM_SORT_ORDER if value is None else value,
        _SORT_ALIASES,
        "sort",
    )


def _required_tag_specs(manifest: Manifest) -> list[tuple[str, bool]]:
    specs: list[tuple[str, bool]] = [(DIRECTORY_TAG_NAME, True)]
    seen = {DIRECTORY_TAG_NAME.casefold()}
    for raw_key in manifest.ranks:
        key = str(raw_key).strip()
        if not key:
            raise ChannelError("rank keys in manifest.ranks must be non-empty for forum tags")
        folded = key.casefold()
        if folded in seen:
            raise ChannelError(
                f"forum tag name {key!r} collides with another required forum tag"
            )
        seen.add(folded)
        specs.append((key, True))
    for name in (ACTIVE_TAG_NAME, INACTIVE_TAG_NAME):
        folded = name.casefold()
        if folded in seen:
            raise ChannelError(
                f"forum tag name {name!r} collides with another required forum tag"
            )
        seen.add(folded)
        specs.append((name, False))
    if len(specs) > MAX_FORUM_TAGS:
        raise ChannelError(
            f"forum supports at most {MAX_FORUM_TAGS} available_tags; "
            f"{len(specs)} are required (Directory + {len(manifest.ranks)} rank tag(s) "
            "+ Active/Inactive)"
        )
    return specs


def _build_available_tags(
    existing: Any, specs: Iterable[tuple[str, bool]]
) -> list[dict[str, Any]]:
    if existing is None:
        existing = []
    if not isinstance(existing, list):
        raise ChannelError(
            f"forum available_tags must be a list, got {type(existing).__name__}"
        )
    merged: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for entry in existing:
        if not isinstance(entry, dict):
            raise ChannelError(f"forum tag entry must be an object, got {entry!r}")
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ChannelError(f"forum tag entry is missing name: {entry!r}")
        tag = dict(entry)
        tag["name"] = name
        merged.append(tag)
        by_name[name.casefold()] = tag
    for name, moderated in specs:
        key = name.casefold()
        tag = by_name.get(key)
        if tag is None:
            tag = {"name": name, "moderated": bool(moderated)}
            merged.append(tag)
            by_name[key] = tag
        else:
            tag["name"] = name
            tag["moderated"] = bool(moderated)
    if len(merged) > MAX_FORUM_TAGS:
        raise ChannelError(
            f"forum supports at most {MAX_FORUM_TAGS} available_tags; "
            f"configuration would produce {len(merged)} tags"
        )
    return merged


def _tag_signature(tags: Iterable[Mapping[str, Any]]) -> list[tuple[str, str, bool]]:
    return [
        (
            str(tag.get("id") or ""),
            str(tag.get("name") or ""),
            bool(tag.get("moderated")),
        )
        for tag in tags
    ]


def _response_tags(response: Any) -> list[Any] | None:
    if not isinstance(response, dict):
        return None
    tags = response.get("available_tags")
    if isinstance(tags, list):
        return tags
    return None


def _resolve_tag_ids(
    tags: Iterable[Mapping[str, Any]], specs: Iterable[tuple[str, bool]], forum_id: str
) -> dict[str, str]:
    by_name: dict[str, str] = {}
    for tag in tags:
        name = str(tag.get("name") or "").strip()
        tag_id = str(tag.get("id") or "").strip()
        if name and tag_id:
            by_name[name.casefold()] = tag_id
    resolved: dict[str, str] = {}
    for name, _ in specs:
        tag_id = by_name.get(name.casefold())
        if not tag_id:
            raise ChannelError(
                f"forum {forum_id} response is missing an id for tag {name!r}; "
                "cannot apply forum tags"
            )
        resolved[name] = tag_id
    return resolved


def _resolve_admin_role_id(
    client: Any, guild_id: str, admin_role: Any
) -> str | None:
    if admin_role is None:
        return None
    if not isinstance(admin_role, str) or not admin_role.strip():
        raise ChannelError("admin_role must be a non-empty role ID or role name")
    value = admin_role.strip()
    if value.isdigit():
        return value
    roles = client.get_guild_roles(guild_id)
    if not isinstance(roles, list):
        raise ChannelError(
            f"GET /guilds/{guild_id}/roles returned {type(roles).__name__}, expected a list"
        )
    matches = [
        str(role.get("id") or "").strip()
        for role in roles
        if isinstance(role, dict)
        and str(role.get("name") or "").strip().casefold() == value.casefold()
        and str(role.get("id") or "").strip()
    ]
    if not matches:
        raise ChannelError(
            f"admin role {admin_role!r} was not found in guild {guild_id}; pass a role ID "
            "or an existing role name"
        )
    if len(matches) > 1:
        raise ChannelError(
            f"admin role name {admin_role!r} matches multiple roles in guild {guild_id}: "
            f"{', '.join(matches)}; pass the role ID explicitly"
        )
    return matches[0]


def _format_message_block(
    message: Mapping[str, Any],
    message_id: str,
    *,
    include_header: bool = True,
) -> tuple[str, str, list[str]]:
    timestamp = str(message.get("timestamp") or "").strip() or "unknown timestamp"
    author = _author_label(dict(message), message_id)
    content = message.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ChannelError(
            f"source message {message_id} content must be a string, got {content!r}"
        )
    annotations = _attachment_lines(dict(message), message_id)
    header = f"[{timestamp}] {author}:" if include_header else ""
    body = content
    if annotations:
        annotation_block = "\n".join(annotations)
        body = f"{body}\n{annotation_block}" if body else annotation_block
    if header and body:
        block = f"{header}\n{body}"
    else:
        block = header or body
    return block, content, annotations


def _split_content(content: str, limit: int = MESSAGE_CONTENT_LIMIT) -> list[str]:
    if not content:
        raise ChannelError("cannot send an empty forum message")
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
            raise ChannelError(
                f"failed to split forum message within Discord's {limit}-character limit"
            )
        chunks.append(chunk)
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)
    if not chunks:
        raise ChannelError(
            f"failed to split forum message within Discord's {limit}-character limit"
        )
    for chunk in chunks:
        if len(chunk) > limit:
            raise ChannelError(
                f"forum message chunk exceeds Discord's {limit}-character limit "
                f"({len(chunk)} chars)"
            )
    return chunks


def _plan_profile_threads(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    attachment_count = 0
    url_count = 0
    for message in messages:
        message_id = str(message.get("id") or "").strip()
        if not message_id:
            raise ChannelError("source channel message is missing id")
        message_type = message.get("type", 0)
        if message_type is None:
            message_type = 0
        if isinstance(message_type, bool) or not isinstance(message_type, int):
            raise ChannelError(
                f"source message {message_id} type must be an integer, got {message_type!r}"
            )
        if message_type == THREAD_CREATED_MESSAGE_TYPE:
            continue
        author = message.get("author")
        if author is None:
            author = {}
        if not isinstance(author, dict):
            raise ChannelError(f"source message {message_id} has malformed author {author!r}")
        author_id = str(author.get("id") or "").strip()
        label = _author_label(message, message_id)
        group_key = author_id or label
        is_continuation = current is not None and current["key"] == group_key
        block, content, annotations = _format_message_block(
            message, message_id, include_header=not is_continuation
        )
        attachments = message.get("attachments") or []
        if not isinstance(attachments, list):
            raise ChannelError(
                f"source message {message_id} attachments must be a list, got {attachments!r}"
            )
        attachment_count += len(attachments)
        url_source = "\n".join([content, *annotations])
        url_count += len(_URL_RE.findall(url_source))
        if not is_continuation:
            current = {
                "key": group_key,
                "author_id": author_id or None,
                "author": label,
                "source_message_ids": [],
                "blocks": [],
            }
            groups.append(current)
        current["source_message_ids"].append(message_id)
        if block:
            current["blocks"].append(block)

    planned: list[dict[str, Any]] = []
    for group in groups:
        name = str(group["author"]).strip()[:100]
        if not name:
            name = "unknown"
        content = "\n\n".join(group["blocks"])
        chunks = _split_content(content)
        planned.append(
            {
                "key": group["key"],
                "author_id": group["author_id"],
                "author": group["author"],
                "name": name,
                "source_message_ids": group["source_message_ids"],
                "message_count": len(group["source_message_ids"]),
                "parts": len(chunks),
                "chunks": chunks,
            }
        )
    return planned, attachment_count, url_count


def _build_directory_content(
    entries: list[dict[str, Any]], guild_id: str
) -> str:
    lines = [DIRECTORY_THREAD_NAME, ""]
    for index, entry in enumerate(entries, start=1):
        url = entry["url"]
        if url is None:
            url = f"https://discord.com/channels/{guild_id}/pending-{index}"
        lines.append(f"- [{entry['name']}]({url})")
    return "\n".join(lines)


def _plan_archive(
    manifest: Manifest,
    *,
    source_channel: dict[str, Any],
    source_id: str,
    guild_id: str,
    bot_id: str,
    admin_role_id: str | None,
) -> dict[str, Any]:
    rank_role_ids = [
        role_id
        for role_id in _declared_rank_role_ids(manifest)
        if role_id not in (bot_id, admin_role_id, guild_id)
    ]
    current_overwrites = normalize_overwrites(
        source_channel.get("permission_overwrites") or []
    )
    overwrites = current_overwrites
    targets: list[tuple[str, int]] = [(guild_id, 0)]
    for role_id in rank_role_ids:
        if (role_id, 0) not in targets:
            targets.append((role_id, 0))
    for target_id, target_type in targets:
        overwrites = upsert_overwrite(
            overwrites,
            target_id,
            target_type,
            deny_add=ARCHIVE_DENY,
            allow_remove=ARCHIVE_DENY,
        )
    overwrites = ensure_bot_overwrite(overwrites, bot_id)
    changed = _canonical_overwrites(current_overwrites) != _canonical_overwrites(
        overwrites
    )
    return {
        "channel_id": source_id,
        "deleted": False,
        "rank_role_ids": rank_role_ids,
        "admin_role_id": admin_role_id,
        "overwrites": overwrites,
        "changed": changed,
        "applied": False,
    }


def migrate_channel_to_forum(
    client: Any,
    manifest: Manifest,
    *,
    source_channel_id: str,
    target_channel_id: str | None = None,
    name: str | None = None,
    category_id: str | None = None,
    mark: str | None = None,
    layout: Any = DEFAULT_FORUM_LAYOUT,
    sort_order: Any = DEFAULT_FORUM_SORT_ORDER,
    admin_role: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    # Ref: docs/adr/0001-least-privilege-discord-control-plane.md
    # Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
    # Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
    source_id = str(source_channel_id or "").strip()
    if not source_id:
        raise ChannelError("migrate-forum requires a non-empty source channel ID")
    target_id = str(target_channel_id).strip() if target_channel_id else None
    if target_id == source_id:
        raise ChannelError("migrate-forum source and target channels must differ")
    parsed_layout = _parse_layout(layout)
    parsed_sort = _parse_sort_order(sort_order)
    specs = _required_tag_specs(manifest)

    source_channel, guild_id = _require_channel_for_manifest(
        client, manifest, source_id
    )
    source_type = _channel_type(source_channel, source_id)
    if source_type != CHANNEL_TYPES["text"]:
        raise ChannelError(
            f"migrate-forum source channel {source_id} must be a text channel (type 0); "
            f"got type {source_type}"
        )
    if mark is not None:
        effective_mark = normalize_mark(mark)
    else:
        effective_mark = (
            _detect_channel_mark(source_channel, source_type) or "ooc"
        )

    target_channel: dict[str, Any] | None = None
    if target_id is not None:
        target_channel, _ = _require_channel_for_manifest(
            client, manifest, target_id
        )
        target_type = _channel_type(target_channel, target_id)
        if target_type != CHANNEL_TYPES["forum"]:
            raise ChannelError(
                f"migrate-forum target channel {target_id} must be a forum channel "
                f"(type 15); got type {target_type}"
            )

    resolved_category: str | None = None
    if category_id is not None:
        if not isinstance(category_id, str) or not category_id.strip():
            raise ChannelError("category_id must be a non-empty string")
        resolved_category = _require_category_parent(
            client,
            guild_id,
            target_id or source_id,
            category_id,
        )

    bot_id = _bot_user_id(client)
    admin_role_id = _resolve_admin_role_id(client, guild_id, admin_role)

    messages = _fetch_channel_messages(client, source_id)
    thread_plans, attachment_count, url_count = _plan_profile_threads(messages)

    forum_topic_value = apply_mark_to_topic(
        effective_mark, source_channel.get("topic")
    )
    forum_name = (
        name.strip()
        if isinstance(name, str)
        else (
            str(target_channel.get("name") or "").strip()
            if target_channel is not None
            else ""
        )
        or str(source_channel.get("name") or "character-profiles").strip()
    )
    if not forum_name:
        raise ChannelError("forum name must be a non-empty string")
    if len(forum_name) > 100:
        raise ChannelError(
            f"forum name exceeds Discord's 100-character limit ({len(forum_name)} chars)"
        )
    forum_topic = (
        str(target_channel.get("topic") or forum_topic_value)
        if target_channel is not None
        else forum_topic_value
    )

    if target_channel is None:
        merged_tags = _build_available_tags([], specs)
        forum_payload: dict[str, Any] = {
            "name": forum_name,
            "type": CHANNEL_TYPES["forum"],
            "topic": forum_topic,
            "default_forum_layout": parsed_layout,
            "default_sort_order": parsed_sort,
            "available_tags": merged_tags,
            "permission_overwrites": ensure_bot_overwrite([], bot_id),
        }
        if resolved_category:
            forum_payload["parent_id"] = resolved_category
        forum_action = "create"
        forum_id: str | None = None
        existing_tags = merged_tags
    else:
        existing_tag_list = target_channel.get("available_tags") or []
        merged_tags = _build_available_tags(existing_tag_list, specs)
        forum_payload = {}
        current_layout = target_channel.get("default_forum_layout")
        if current_layout is None or int(current_layout) != parsed_layout:
            forum_payload["default_forum_layout"] = parsed_layout
        current_sort = target_channel.get("default_sort_order")
        if current_sort is None or int(current_sort) != parsed_sort:
            forum_payload["default_sort_order"] = parsed_sort
        if _tag_signature(existing_tag_list) != _tag_signature(merged_tags):
            forum_payload["available_tags"] = merged_tags
        if name is not None and str(target_channel.get("name") or "") != forum_name:
            forum_payload["name"] = forum_name
        if resolved_category is not None and str(
            target_channel.get("parent_id") or ""
        ) != resolved_category:
            forum_payload["parent_id"] = resolved_category
        current_target_overwrites = normalize_overwrites(
            target_channel.get("permission_overwrites") or []
        )
        target_overwrites = ensure_bot_overwrite(current_target_overwrites, bot_id)
        if _canonical_overwrites(current_target_overwrites) != _canonical_overwrites(
            target_overwrites
        ):
            forum_payload["permission_overwrites"] = target_overwrites
        forum_action = "reuse"
        forum_id = target_id
        existing_tags = existing_tag_list

    archive = _plan_archive(
        manifest,
        source_channel=source_channel,
        source_id=source_id,
        guild_id=guild_id,
        bot_id=bot_id,
        admin_role_id=admin_role_id,
    )
    archive["dry_run"] = bool(dry_run)

    tag_ids: dict[str, str] | None = None
    state_tags = merged_tags
    forum_configured = False
    if not dry_run:
        if forum_action == "create":
            created = client.create_channel(guild_id, forum_payload)
            if not isinstance(created, dict) or not created.get("id"):
                raise ChannelError(
                    f"POST /guilds/{guild_id}/channels for forum {forum_name!r} returned "
                    f"no channel id: {created!r}"
                )
            forum_id = str(created["id"])
            state_tags_raw = _response_tags(created)
            if state_tags_raw is None:
                raise ChannelError(
                    f"created forum {forum_id} response is missing available_tags; "
                    "cannot resolve tag IDs"
                )
            state_tags = state_tags_raw
            forum_configured = True
        else:
            assert forum_id is not None
            if forum_payload:
                updated = client.modify_channel(forum_id, forum_payload)
                if not isinstance(updated, dict):
                    raise ChannelError(
                        f"PATCH /channels/{forum_id} returned {type(updated).__name__}, "
                        "expected an object"
                    )
                forum_configured = True
                tags_after = _response_tags(updated)
                if tags_after is not None:
                    state_tags = tags_after
                elif "available_tags" in forum_payload:
                    raise ChannelError(
                        f"updated forum {forum_id} response is missing available_tags; "
                        "cannot resolve tag IDs"
                    )
            else:
                state_tags = existing_tags
        tag_ids = _resolve_tag_ids(state_tags, specs, str(forum_id))

    thread_reports: list[dict[str, Any]] = []
    resolved_entries: list[dict[str, Any]] = []
    if dry_run:
        for plan in thread_plans:
            thread_reports.append(
                {
                    "name": plan["name"],
                    "author_id": plan["author_id"],
                    "author": plan["author"],
                    "thread_id": None,
                    "source_message_ids": plan["source_message_ids"],
                    "message_count": plan["message_count"],
                    "parts": plan["parts"],
                    "applied_tags": [],
                    "tag_names": [ACTIVE_TAG_NAME],
                }
            )
            resolved_entries.append(
                {
                    "name": plan["name"],
                    "thread_id": None,
                    "url": None,
                    "source_message_ids": plan["source_message_ids"],
                }
            )
        ordered_entries = sorted(
            enumerate(resolved_entries),
            key=lambda item: (item[1]["name"].casefold(), item[0]),
        )
        directory_entries = [
            {
                **entry,
                "url": f"https://discord.com/channels/{guild_id}/pending-{index}",
            }
            for index, (_, entry) in enumerate(ordered_entries, start=1)
        ]
        directory_content = _build_directory_content(directory_entries, guild_id)
        directory_chunks = _split_content(directory_content)
        directory_report: dict[str, Any] = {
            "name": DIRECTORY_THREAD_NAME,
            "tag": DIRECTORY_TAG_NAME,
            "tag_id": None,
            "flags": DIRECTORY_FLAG_PINNED,
            "thread_id": None,
            "entries": directory_entries,
            "content": directory_content,
            "parts": len(directory_chunks),
            "pinned": False,
        }
    else:
        assert forum_id is not None and tag_ids is not None
        active_tag_id = tag_ids[ACTIVE_TAG_NAME]
        for plan in thread_plans:
            created_thread = client.create_forum_thread(
                forum_id,
                name=plan["name"],
                content=plan["chunks"][0],
                applied_tags=[active_tag_id],
            )
            if not isinstance(created_thread, dict) or not created_thread.get("id"):
                raise ChannelError(
                    f"POST /channels/{forum_id}/threads for {plan['name']!r} returned "
                    f"no thread id: {created_thread!r}"
                )
            thread_id = str(created_thread["id"])
            for chunk in plan["chunks"][1:]:
                created_message = client.create_message(thread_id, chunk)
                if not isinstance(created_message, dict) or not created_message.get("id"):
                    raise ChannelError(
                        f"POST /channels/{thread_id}/messages for extra part of "
                        f"{plan['name']!r} returned no message id: {created_message!r}"
                    )
            thread_reports.append(
                {
                    "name": plan["name"],
                    "author_id": plan["author_id"],
                    "author": plan["author"],
                    "thread_id": thread_id,
                    "source_message_ids": plan["source_message_ids"],
                    "message_count": plan["message_count"],
                    "parts": plan["parts"],
                    "applied_tags": [active_tag_id],
                    "tag_names": [ACTIVE_TAG_NAME],
                }
            )
            resolved_entries.append(
                {
                    "name": plan["name"],
                    "thread_id": thread_id,
                    "url": f"https://discord.com/channels/{guild_id}/{thread_id}",
                    "source_message_ids": plan["source_message_ids"],
                }
            )
        ordered_entries = sorted(
            enumerate(resolved_entries),
            key=lambda item: (item[1]["name"].casefold(), item[0]),
        )
        directory_entries = [entry for _, entry in ordered_entries]
        directory_content = _build_directory_content(directory_entries, guild_id)
        directory_chunks = _split_content(directory_content)
        directory_tag_id = tag_ids[DIRECTORY_TAG_NAME]
        created_directory = client.create_forum_thread(
            forum_id,
            name=DIRECTORY_THREAD_NAME,
            content=directory_chunks[0],
            applied_tags=[directory_tag_id],
        )
        if not isinstance(created_directory, dict) or not created_directory.get("id"):
            raise ChannelError(
                f"POST /channels/{forum_id}/threads for {DIRECTORY_THREAD_NAME!r} "
                f"returned no thread id: {created_directory!r}"
            )
        directory_thread_id = str(created_directory["id"])
        for chunk in directory_chunks[1:]:
            created_message = client.create_message(directory_thread_id, chunk)
            if not isinstance(created_message, dict) or not created_message.get("id"):
                raise ChannelError(
                    f"POST /channels/{directory_thread_id}/messages for extra directory "
                    f"part returned no message id: {created_message!r}"
                )
        patched_directory = client.modify_channel(
            directory_thread_id, {"flags": DIRECTORY_FLAG_PINNED}
        )
        if not isinstance(patched_directory, dict):
            raise ChannelError(
                f"PATCH /channels/{directory_thread_id} returned "
                f"{type(patched_directory).__name__}, expected an object"
            )
        directory_report = {
            "name": DIRECTORY_THREAD_NAME,
            "tag": DIRECTORY_TAG_NAME,
            "tag_id": directory_tag_id,
            "flags": DIRECTORY_FLAG_PINNED,
            "thread_id": directory_thread_id,
            "entries": directory_entries,
            "content": directory_content,
            "parts": len(directory_chunks),
            "pinned": True,
        }

    if not dry_run and archive["changed"]:
        archive["applied"] = _apply_archive(
            client, source_id, archive["overwrites"]
        )

    tags_report = [
        {
            "id": str(tag.get("id")) if tag.get("id") is not None else None,
            "name": str(tag.get("name") or ""),
            "moderated": bool(tag.get("moderated")),
        }
        for tag in state_tags
    ]
    forum_report = {
        "action": forum_action,
        "channel_id": forum_id,
        "name": forum_name,
        "type": CHANNEL_TYPES["forum"],
        "topic": forum_topic,
        "category_id": resolved_category,
        "default_forum_layout": parsed_layout,
        "default_sort_order": parsed_sort,
        "available_tags": tags_report,
        "payload": forum_payload,
        "configured": forum_configured,
    }
    return {
        "dry_run": bool(dry_run),
        "migrated": not dry_run,
        "guild_id": guild_id,
        "source_channel_id": source_id,
        "source_messages": len(messages),
        "forum": forum_report,
        "forum_id": forum_id,
        "tags": tags_report,
        "available_tags": tags_report,
        "threads": thread_reports,
        "thread_count": len(thread_reports),
        "directory": directory_report,
        "directory_entries": directory_entries,
        "attachments": attachment_count,
        "urls": url_count,
        "archive": archive,
        "archive_overwrites": archive["overwrites"],
    }


def _apply_archive(
    client: Any, source_id: str, overwrites: list[dict[str, Any]]
) -> bool:
    response = client.modify_channel(
        source_id, {"permission_overwrites": overwrites}
    )
    if not isinstance(response, dict):
        raise ChannelError(
            f"PATCH /channels/{source_id} returned {type(response).__name__}, "
            "expected an object"
        )
    return True


