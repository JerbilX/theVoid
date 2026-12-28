# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
# Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
from __future__ import annotations

from typing import Any

from thevoid.channel_core import (
    CHANNEL_TYPES,
    MESSAGE_CONTENT_LIMIT,
    READ_ONLY_DENY,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    _channel_id_from_response,
    _channel_type,
    _require_manifest_guild_id,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    upsert_overwrite,
)
from thevoid.config import VALID_COMMANDS, Manifest
from thevoid.discord_client import DiscordAPIError
from thevoid.permissions import READ_MESSAGE_HISTORY, VIEW_CHANNEL
from thevoid.slash_commands import SUB_COMMAND, build_command_schemas

COMMANDS_GUIDE_CHANNEL_NAME = "slash-commands"
COMMANDS_GUIDE_MARK = "ooc"
COMMANDS_GUIDE_EVERYONE_ALLOW = VIEW_CHANNEL | READ_MESSAGE_HISTORY
THREAD_TYPES = (11, 12)


class CommandsGuideError(ChannelError):
    pass


_GUIDE_TEXT = {
    "en": {
        "description": "Description",
        "parameters": "Parameters",
        "who_can_use": "Who can use it",
        "examples": "Examples",
        "none": "None",
        "required": "required",
        "optional": "optional",
        "who": {
            "create": "Any member.",
            "invite": "Room creator or authorized operators.",
            "profile": "Any member.",
        },
        "examples_by_command": {
            "create": (
                '/create name: "The Rusty Tankard" template: tavern',
                '/create name: "Secret Plot" template: plot restricted: true',
            ),
            "invite": (
                "/invite user: @Player channel: #roleplay-room",
            ),
            "profile": (
                "/profile claim message_id: 123456789012345678",
            ),
        },
    },
    "es": {
        "description": "Descripción",
        "parameters": "Parámetros",
        "who_can_use": "Quién puede usarlo",
        "examples": "Ejemplos",
        "none": "Ninguno",
        "required": "obligatorio",
        "optional": "opcional",
        "who": {
            "create": "Cualquier miembro.",
            "invite": "Creador de la sala u operadores autorizados.",
            "profile": "Cualquier miembro.",
        },
        "examples_by_command": {
            "create": (
                '/create name: "La Taberna Oxidada" template: tavern',
                '/create name: "Trama secreta" template: plot restricted: true',
            ),
            "invite": (
                "/invite user: @Jugador channel: #sala-de-rol",
            ),
            "profile": (
                "/profile claim message_id: 123456789012345678",
            ),
        },
    },
}


def _guide_text(locale: Any) -> dict[str, Any]:
    if not isinstance(locale, str) or locale not in _GUIDE_TEXT:
        raise CommandsGuideError(
            f"unsupported locale {locale!r}; expected one of {tuple(_GUIDE_TEXT)}"
        )
    return _GUIDE_TEXT[locale]


def commands_guide_overwrites(
    *, guild_id: str, bot_id: str
) -> list[dict[str, Any]]:
    # Ref: docs/adr/0001-least-privilege-discord-control-plane.md
    overwrites = upsert_overwrite(
        [],
        guild_id,
        0,
        allow_add=COMMANDS_GUIDE_EVERYONE_ALLOW,
        deny_add=READ_ONLY_DENY,
    )
    return ensure_bot_overwrite(overwrites, bot_id)


def _is_guide_channel_name(name: Any) -> bool:
    normalized = str(name or "").strip().lower()
    if normalized.startswith("[ooc] "):
        normalized = normalized[len("[ooc] "):].strip()
    return normalized == COMMANDS_GUIDE_CHANNEL_NAME


def _require_forum_channel(channel: dict[str, Any], channel_id: str) -> None:
    channel_type = _channel_type(channel, channel_id)
    if channel_type != CHANNEL_TYPES["forum"]:
        raise CommandsGuideError(
            f"channel {channel_id} must be a forum channel (type 15) for "
            f"#{COMMANDS_GUIDE_CHANNEL_NAME}; got type {channel_type}"
        )


def _find_named_forum(
    client: Any, manifest: Manifest, guild_id: str
) -> dict[str, Any] | None:
    channels = client.get_guild_channels(guild_id)
    if not isinstance(channels, list):
        raise CommandsGuideError(
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, "
            "expected a list"
        )
    matches: list[dict[str, Any]] = []
    for entry in channels:
        if not isinstance(entry, dict):
            raise CommandsGuideError(
                f"GET /guilds/{guild_id}/channels returned a non-object entry {entry!r}"
            )
        if not _is_guide_channel_name(entry.get("name")):
            continue
        entry_guild_id = str(entry.get("guild_id") or guild_id).strip()
        if entry_guild_id != guild_id:
            raise CommandsGuideError(
                f"channel {entry.get('id')} belongs to guild {entry_guild_id}, "
                f"expected {guild_id}"
            )
        matches.append(entry)
    if not matches:
        return None
    if len(matches) > 1:
        ids = ", ".join(str(entry.get("id") or "(missing id)") for entry in matches)
        raise CommandsGuideError(
            f"multiple #{COMMANDS_GUIDE_CHANNEL_NAME} channels found in guild "
            f"{guild_id}: {ids}; set commands_guide_channel_id in .thevoid.json "
            "explicitly"
        )
    channel = matches[0]
    channel_id = str(channel.get("id") or "").strip()
    if not channel_id:
        raise CommandsGuideError(f"guild channel entry has no id: {channel!r}")
    _require_forum_channel(channel, channel_id)
    return channel


def _resolve_existing_forum(
    client: Any, manifest: Manifest, guild_id: str
) -> dict[str, Any] | None:
    configured_id = manifest.commands_guide_channel_id
    if configured_id:
        try:
            channel = client.get_channel(str(configured_id))
        except DiscordAPIError as exc:
            if exc.status != 404:
                raise
            channel = None
        if channel is not None:
            if not isinstance(channel, dict):
                raise CommandsGuideError(
                    f"channel {configured_id} response is not an object"
                )
            channel_guild_id = str(channel.get("guild_id") or "").strip()
            if not channel_guild_id:
                raise CommandsGuideError(
                    f"channel {configured_id} response is missing guild_id"
                )
            if channel_guild_id != guild_id:
                raise CommandsGuideError(
                    f"channel {configured_id} belongs to guild {channel_guild_id}, "
                    f"but manifest {manifest.path} declares guild_id {guild_id}"
                )
            _require_forum_channel(channel, str(configured_id))
            return channel
    return _find_named_forum(client, manifest, guild_id)


def ensure_commands_guide_forum(
    client: Any, manifest: Manifest, *, bot_user_id: str | None = None
) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    bot_id = str(bot_user_id).strip() if bot_user_id else _bot_user_id(client)
    overwrites = commands_guide_overwrites(guild_id=guild_id, bot_id=bot_id)
    existing = _resolve_existing_forum(client, manifest, guild_id)
    if existing is None:
        topic = apply_mark_to_topic(COMMANDS_GUIDE_MARK, COMMANDS_GUIDE_CHANNEL_NAME)
        payload: dict[str, Any] = {
            "name": COMMANDS_GUIDE_CHANNEL_NAME,
            "type": CHANNEL_TYPES["forum"],
            "topic": topic,
            "permission_overwrites": overwrites,
        }
        created = client.create_channel(guild_id, payload)
        channel_id = _channel_id_from_response(created)
        return {
            "channel_id": channel_id,
            "guild_id": guild_id,
            "name": COMMANDS_GUIDE_CHANNEL_NAME,
            "mark": COMMANDS_GUIDE_MARK,
            "locale": manifest.locale,
            "action": "created",
            "created": True,
            "changed": True,
            "topic": topic,
            "overwrites": overwrites,
        }

    channel_id = str(existing.get("id") or "").strip()
    if not channel_id:
        raise CommandsGuideError(f"channel response has no id: {existing!r}")
    current_topic = existing.get("topic")
    topic = apply_mark_to_topic(
        COMMANDS_GUIDE_MARK,
        current_topic if isinstance(current_topic, str) and current_topic.strip() else COMMANDS_GUIDE_CHANNEL_NAME,
    )
    current_overwrites = existing.get("permission_overwrites") or []
    payload = {}
    if not _is_guide_channel_name(existing.get("name")):
        payload["name"] = COMMANDS_GUIDE_CHANNEL_NAME
    if str(current_topic or "") != topic:
        payload["topic"] = topic
    if _canonical_overwrites(current_overwrites) != _canonical_overwrites(overwrites):
        payload["permission_overwrites"] = overwrites
    channel_changed = bool(payload)
    if channel_changed:
        updated = client.modify_channel(channel_id, payload)
        if not isinstance(updated, dict):
            raise CommandsGuideError(
                f"PATCH /channels/{channel_id} returned {type(updated).__name__}, "
                "expected an object"
            )
    return {
        "channel_id": channel_id,
        "guild_id": guild_id,
        "name": COMMANDS_GUIDE_CHANNEL_NAME,
        "mark": COMMANDS_GUIDE_MARK,
        "locale": manifest.locale,
        "action": "updated" if channel_changed else "unchanged",
        "created": False,
        "changed": channel_changed,
        "topic": topic,
        "overwrites": overwrites,
    }


def _format_option_lines(
    option: dict[str, Any], labels: dict[str, Any], *, indent: str
) -> list[str]:
    name = str(option.get("name") or "").strip()
    if not name:
        raise CommandsGuideError(f"command option is missing a name: {option!r}")
    description = str(option.get("description") or "").strip()
    if not description:
        raise CommandsGuideError(
            f"command option {name!r} is missing a description"
        )
    if option.get("type") == SUB_COMMAND:
        lines = [f"{indent} `{name}` — {description}"]
        nested = option.get("options") or []
        if not isinstance(nested, list):
            raise CommandsGuideError(
                f"subcommand option {name!r} options must be a list"
            )
        for entry in nested:
            if not isinstance(entry, dict):
                raise CommandsGuideError(
                    f"subcommand option {name!r} has a non-object option entry"
                )
            lines.extend(_format_option_lines(entry, labels, indent="  -"))
        return lines
    requirement = labels["required"] if option.get("required") else labels["optional"]
    line = f"{indent} `{name}` ({requirement}) — {description}"
    choices = option.get("choices")
    if isinstance(choices, list) and choices:
        values = [
            str(choice.get("value"))
            for choice in choices
            if isinstance(choice, dict) and choice.get("value") is not None
        ]
        if values:
            line += f" [{' / '.join(values)}]"
    return [line]


def render_command_guide_content(
    locale: str,
    command: str,
    *,
    schema: dict[str, Any] | None = None,
) -> str:
    labels = _guide_text(locale)
    if command not in VALID_COMMANDS:
        raise CommandsGuideError(
            f"unknown command {command!r}; expected one of {', '.join(VALID_COMMANDS)}"
        )
    if schema is None:
        schemas = build_command_schemas(locale, enabled_commands=(command,))
        if not schemas:
            raise CommandsGuideError(f"command /{command} is not enabled")
        schema = schemas[0]
    description = str(schema.get("description") or "").strip()
    if not description:
        raise CommandsGuideError(f"command /{command} is missing a description")
    options = schema.get("options") or []
    if not isinstance(options, list):
        raise CommandsGuideError(f"command /{command} options must be a list")
    parameter_lines: list[str] = []
    for option in options:
        if not isinstance(option, dict):
            raise CommandsGuideError(
                f"command /{command} has a non-object option entry"
            )
        parameter_lines.extend(_format_option_lines(option, labels, indent="-"))
    if not parameter_lines:
        parameter_lines = [f"- {labels['none']}"]
    lines = [
        f"## /{command}",
        f"**{labels['description']}:** {description}",
        "",
        f"**{labels['parameters']}:**",
        *parameter_lines,
        "",
        f"**{labels['who_can_use']}:** {labels['who'][command]}",
        "",
        f"**{labels['examples']}:**",
        *[
            f"- `{example}`"
            for example in labels["examples_by_command"][command]
        ],
    ]
    content = "\n".join(lines)
    if len(content) > MESSAGE_CONTENT_LIMIT:
        raise CommandsGuideError(
            f"guide content for /{command} exceeds Discord's "
            f"{MESSAGE_CONTENT_LIMIT}-character limit ({len(content)} chars)"
        )
    return content


def _thread_list(response: Any, source: str) -> list[Any]:
    if isinstance(response, dict):
        items = response.get("threads")
    elif isinstance(response, list):
        items = response
    else:
        raise CommandsGuideError(
            f"{source} returned {type(response).__name__}, expected an object or list"
        )
    if not isinstance(items, list):
        raise CommandsGuideError(
            f"{source} response is missing a 'threads' list"
        )
    return items


def _list_forum_threads(
    client: Any, *, guild_id: str, forum_id: str
) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}

    def add_thread(thread: Any, source: str) -> None:
        if not isinstance(thread, dict):
            raise CommandsGuideError(f"{source} returned a non-object thread entry")
        thread_id = str(thread.get("id") or "").strip()
        if not thread_id:
            raise CommandsGuideError(f"{source} returned a thread without id")
        thread_guild_id = str(thread.get("guild_id") or "").strip()
        if thread_guild_id and thread_guild_id != guild_id:
            return
        channel_type = _channel_type(thread, thread_id)
        if channel_type not in THREAD_TYPES:
            return
        if str(thread.get("parent_id") or "").strip() != forum_id:
            return
        found.setdefault(thread_id, thread)

    active_getter = getattr(client, "get_active_guild_threads", None)
    if callable(active_getter):
        active_response = active_getter(guild_id)
        for thread in _thread_list(active_response, "active guild threads"):
            add_thread(thread, "active guild threads")

    archived_getter = getattr(client, "get_archived_public_threads", None)
    if callable(archived_getter):
        before: str | None = None
        seen_cursors: set[str] = set()
        while True:
            archived_response = archived_getter(forum_id, before=before)
            items = _thread_list(
                archived_response, f"archived threads for forum {forum_id}"
            )
            for thread in items:
                add_thread(thread, "archived threads")
            if not isinstance(archived_response, dict) or not archived_response.get(
                "has_more"
            ):
                break
            if not items:
                raise CommandsGuideError(
                    "archived thread pagination reported has_more without threads"
                )
            last = items[-1]
            if not isinstance(last, dict):
                raise CommandsGuideError(
                    "archived thread pagination returned a non-object entry"
                )
            metadata = last.get("thread_metadata")
            if not isinstance(metadata, dict):
                raise CommandsGuideError(
                    "archived thread is missing thread_metadata.archive_timestamp"
                )
            cursor = str(metadata.get("archive_timestamp") or "").strip()
            if not cursor:
                raise CommandsGuideError(
                    "archived thread is missing thread_metadata.archive_timestamp"
                )
            if cursor in seen_cursors:
                raise CommandsGuideError(
                    "archived thread pagination did not advance"
                )
            seen_cursors.add(cursor)
            before = cursor

    if not callable(active_getter) and not callable(archived_getter):
        guild_channels_getter = getattr(client, "get_guild_channels", None)
        if callable(guild_channels_getter):
            guild_channels = guild_channels_getter(guild_id)
            if not isinstance(guild_channels, list):
                raise CommandsGuideError(
                    f"GET /guilds/{guild_id}/channels returned "
                    f"{type(guild_channels).__name__}, expected a list"
                )
            for thread in guild_channels:
                add_thread(thread, "guild channel listing")
    return list(found.values())


def _thread_command_name(thread: dict[str, Any]) -> str | None:
    name = str(thread.get("name") or "").strip().lower()
    if name.startswith("/"):
        name = name[1:].strip()
    return name if name in VALID_COMMANDS else None


def _thread_is_archived(thread: dict[str, Any]) -> bool:
    metadata = thread.get("thread_metadata")
    if isinstance(metadata, dict) and "archived" in metadata:
        return bool(metadata.get("archived"))
    return bool(thread.get("archived"))


def _thread_sort_key(thread: dict[str, Any]) -> tuple[int, str]:
    thread_id = str(thread.get("id") or "")
    try:
        return (int(thread_id), thread_id)
    except ValueError:
        return (0, thread_id)


def _starter_message_id(thread: dict[str, Any], thread_id: str) -> str:
    message = thread.get("message")
    if isinstance(message, dict):
        message_id = str(message.get("id") or "").strip()
        if message_id:
            return message_id
    return thread_id


def sync_commands_guide(client: Any, manifest: Manifest) -> dict[str, Any]:
    guild_id = _require_manifest_guild_id(manifest)
    locale = manifest.locale
    _guide_text(locale)
    schemas = build_command_schemas(
        locale,
        enabled_commands=getattr(manifest, "enabled_commands", ()),
    )
    schemas_by_name = {str(schema["name"]): schema for schema in schemas}
    enabled = tuple(schemas_by_name)

    forum = ensure_commands_guide_forum(client, manifest)
    forum_id = str(forum["channel_id"])
    threads = _list_forum_threads(client, guild_id=guild_id, forum_id=forum_id)
    command_threads: dict[str, list[dict[str, Any]]] = {}
    for thread in threads:
        command = _thread_command_name(thread)
        if command is None:
            continue
        command_threads.setdefault(command, []).append(thread)

    thread_reports: list[dict[str, Any]] = []
    created_threads: list[dict[str, Any]] = []
    updated_threads: list[dict[str, Any]] = []
    archived_threads: list[dict[str, Any]] = []

    for command in VALID_COMMANDS:
        if command not in schemas_by_name:
            continue
        content = render_command_guide_content(
            locale, command, schema=schemas_by_name[command]
        )
        candidates = sorted(
            command_threads.get(command, []), key=_thread_sort_key
        )
        if not candidates:
            created = client.create_forum_thread(
                forum_id,
                name=f"/{command}",
                content=content,
            )
            if not isinstance(created, dict) or not created.get("id"):
                raise CommandsGuideError(
                    f"POST /channels/{forum_id}/threads for /{command} returned "
                    f"no thread id: {created!r}"
                )
            thread_id = str(created["id"])
            report = {
                "command": command,
                "thread_id": thread_id,
                "name": f"/{command}",
                "action": "created",
                "content": content,
            }
            thread_reports.append(report)
            created_threads.append(report)
            continue

        thread = candidates[0]
        thread_id = str(thread["id"])
        was_archived = _thread_is_archived(thread)
        if was_archived:
            unarchived = client.modify_channel(thread_id, {"archived": False})
            if not isinstance(unarchived, dict):
                raise CommandsGuideError(
                    f"PATCH /channels/{thread_id} returned "
                    f"{type(unarchived).__name__}, expected an object"
                )
        starter_message_id = _starter_message_id(thread, thread_id)
        edited = client.edit_message(thread_id, starter_message_id, content)
        if not isinstance(edited, dict):
            raise CommandsGuideError(
                f"PATCH /channels/{thread_id}/messages/{starter_message_id} returned "
                f"{type(edited).__name__}, expected an object"
            )
        report = {
            "command": command,
            "thread_id": thread_id,
            "name": str(thread.get("name") or f"/{command}"),
            "action": "updated",
            "unarchived": was_archived,
            "starter_message_id": starter_message_id,
            "content": content,
        }
        thread_reports.append(report)
        updated_threads.append(report)

    enabled_set = set(enabled)
    for command in VALID_COMMANDS:
        if command in enabled_set:
            continue
        for thread in sorted(command_threads.get(command, []), key=_thread_sort_key):
            if _thread_is_archived(thread):
                continue
            thread_id = str(thread["id"])
            archived = client.modify_channel(thread_id, {"archived": True})
            if not isinstance(archived, dict):
                raise CommandsGuideError(
                    f"PATCH /channels/{thread_id} returned "
                    f"{type(archived).__name__}, expected an object"
                )
            report = {
                "command": command,
                "thread_id": thread_id,
                "name": str(thread.get("name") or f"/{command}"),
                "action": "archived",
            }
            thread_reports.append(report)
            archived_threads.append(report)

    changed = bool(
        forum["changed"]
        or created_threads
        or updated_threads
        or archived_threads
    )
    return {
        "guild_id": guild_id,
        "channel_id": forum_id,
        "locale": locale,
        "action": forum["action"],
        "created": bool(forum["created"]),
        "changed": changed,
        "forum": forum,
        "threads": thread_reports,
        "created_threads": created_threads,
        "updated_threads": updated_threads,
        "archived_threads": archived_threads,
    }


# Public facade alias kept explicit for callers/tests.
ensure_commands_guide_channel = ensure_commands_guide_forum
