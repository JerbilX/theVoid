# Ref: docs/adr/0001-least-privilege-discord-control-plane.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from thevoid.bug_reports import is_bug_reports_channel
from thevoid.channel_core import (
    CHANNEL_TYPES,
    CREATE_PRIVATE_THREADS,
    CREATE_PUBLIC_THREADS,
    ChannelError,
    _bot_user_id,
    _canonical_overwrites,
    apply_mark_to_topic,
    ensure_bot_overwrite,
    normalize_overwrites,
    parse_topic_mark,
    upsert_overwrite,
)
from thevoid.config import Manifest
from thevoid.permissions import SEND_MESSAGES, SEND_MESSAGES_IN_THREADS
from thevoid.roles import _declared_rank_role_ids

ADD_REACTIONS = 1 << 6
MAINTENANCE_DENY = (
    SEND_MESSAGES
    | SEND_MESSAGES_IN_THREADS
    | CREATE_PUBLIC_THREADS
    | CREATE_PRIVATE_THREADS
    | ADD_REACTIONS
)

SNAPSHOT_FILENAME = "maintenance_snapshot.json"
SNAPSHOT_VERSION = 1
STATUS_CHANNEL_NAMES = {
    "en": "notices",
    "es": "avisos",
}
MANAGED_CHANNEL_TYPES = frozenset(CHANNEL_TYPES.values())
MESSAGE_CONTENT_LIMIT = 2000

STATUS_TOPICS = {
    "en": "theVoid — the eternal void: status and maintenance notices",
    "es": "theVoid — el vacío eterno: estado y avisos de mantenimiento",
}

MAINTENANCE_NOTICES = {
    "en": {
        "on": (
            "The Void seals the gates. Maintenance mode enabled: the server is "
            "temporarily read-only, and new messages, threads and reactions are "
            "disabled until maintenance ends."
        ),
        "off": (
            "The gates reopen. Maintenance mode disabled; normal server activity "
            "is restored."
        ),
    },
    "es": {
        "on": (
            "El Vacío cierra las puertas. Mantenimiento activado: el servidor está "
            "temporalmente en solo lectura y los mensajes, hilos y reacciones "
            "nuevos están deshabilitados hasta que finalice el mantenimiento."
        ),
        "off": (
            "Las puertas vuelven a abrirse. Mantenimiento finalizado; la actividad "
            "normal del servidor fue restaurada."
        ),
    },
}


class MaintenanceError(Exception):
    pass


def state_dir(override: str | Path | None = None) -> Path:
    if override is not None:
        text = str(override).strip()
        if not text:
            raise MaintenanceError("--state-dir must be a non-empty path")
        return Path(text).expanduser()
    xdg_state_home = os.environ.get("XDG_STATE_HOME")
    if xdg_state_home and xdg_state_home.strip():
        base = Path(xdg_state_home.strip()).expanduser()
    else:
        base = Path.home() / ".local" / "state"
    return base / "thevoid"


def snapshot_path(manifest: Manifest, state_dir_override: str | Path | None = None) -> Path:
    return state_dir(state_dir_override) / manifest.slug / SNAPSHOT_FILENAME


def _iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _manifest_guild_id(manifest: Manifest) -> str:
    guild_id = str(manifest.guild_id or "").strip()
    if not guild_id:
        raise MaintenanceError(
            f"manifest {manifest.path} is missing 'guild_id'; set it before using maintenance mode"
        )
    return guild_id


def _channel_type(channel: dict[str, Any], channel_id: str) -> int:
    raw_type = channel.get("type", 0)
    if isinstance(raw_type, bool):
        raise MaintenanceError(f"channel {channel_id} has invalid type {raw_type!r}")
    try:
        return int(raw_type)
    except (TypeError, ValueError) as exc:
        raise MaintenanceError(
            f"channel {channel_id} has invalid type {raw_type!r}"
        ) from exc


def _raw_overwrites(channel: dict[str, Any], channel_id: str) -> list[dict[str, Any]]:
    raw = channel.get("permission_overwrites")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise MaintenanceError(
            f"channel {channel_id} permission_overwrites must be a list, "
            f"got {type(raw).__name__}"
        )
    for entry in raw:
        if not isinstance(entry, dict):
            raise MaintenanceError(
                f"channel {channel_id} has a non-object permission overwrite {entry!r}"
            )
    try:
        normalize_overwrites(raw)
    except ChannelError as exc:
        raise MaintenanceError(str(exc)) from exc
    return [dict(entry) for entry in raw]


def _fetch_guild_channels(client: Any, guild_id: str) -> list[tuple[str, dict[str, Any]]]:
    channels = client.get_guild_channels(guild_id)
    if not isinstance(channels, list):
        raise MaintenanceError(
            f"GET /guilds/{guild_id}/channels returned {type(channels).__name__}, "
            "expected a list"
        )
    result: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for channel in channels:
        if not isinstance(channel, dict):
            raise MaintenanceError(
                f"GET /guilds/{guild_id}/channels returned a non-object entry {channel!r}"
            )
        channel_id = str(channel.get("id") or "").strip()
        if not channel_id:
            raise MaintenanceError(
                f"GET /guilds/{guild_id}/channels returned a channel without id: {channel!r}"
            )
        if channel_id in seen:
            raise MaintenanceError(
                f"GET /guilds/{guild_id}/channels returned duplicate channel id {channel_id}"
            )
        channel_guild = str(channel.get("guild_id") or "").strip()
        if channel_guild and channel_guild != guild_id:
            raise MaintenanceError(
                f"channel {channel_id} belongs to guild {channel_guild}, not {guild_id}"
            )
        seen.add(channel_id)
        result.append((channel_id, channel))
    return result


def _bot_id(client: Any) -> str:
    try:
        return _bot_user_id(client)
    except ChannelError as exc:
        raise MaintenanceError(str(exc)) from exc


def _normalize_status_name(value: Any) -> str:
    text = str(value or "").strip()
    while text.startswith("#"):
        text = text[1:].strip()
    return text


def _status_channel_name(locale: str) -> str:
    if locale not in STATUS_CHANNEL_NAMES:
        raise MaintenanceError(
            f"unsupported locale {locale!r}; expected one of {tuple(STATUS_CHANNEL_NAMES)}"
        )
    return STATUS_CHANNEL_NAMES[locale]


def _require_top_level_text_channel(
    channel: dict[str, Any], channel_id: str, channel_name: str
) -> None:
    parent_raw = channel.get("parent_id")
    parent_id = "" if parent_raw is None else str(parent_raw).strip()
    if parent_id:
        raise MaintenanceError(
            f"channel {channel_id} is not top-level (parent_id={parent_id}); "
            f"#{channel_name} must have no parent_id"
        )
    channel_type = _channel_type(channel, channel_id)
    if channel_type != CHANNEL_TYPES["text"]:
        raise MaintenanceError(
            f"channel {channel_id} has type {channel_type}; "
            f"#{channel_name} must be a text channel (type 0)"
        )


def _resolve_status_channel(
    channels: list[tuple[str, dict[str, Any]]],
    explicit: str | None,
    *,
    allow_create: bool,
    default_name: str,
) -> tuple[str | None, dict[str, Any] | None, str]:
    if explicit is not None and str(explicit).strip():
        target = str(explicit).strip()
        for channel_id, channel in channels:
            if channel_id == target:
                _require_top_level_text_channel(channel, channel_id, default_name)
                return channel_id, channel, _normalize_status_name(
                    channel.get("name") or default_name
                )
        wanted = _normalize_status_name(target)
        matches = [
            (channel_id, channel)
            for channel_id, channel in channels
            if _normalize_status_name(channel.get("name")) == wanted.lower()
        ]
        if len(matches) > 1:
            raise MaintenanceError(
                f"multiple channels match --status-channel {target!r}: "
                f"{', '.join(match[0] for match in matches)}"
            )
        if matches:
            channel_id, channel = matches[0]
            _require_top_level_text_channel(channel, channel_id, wanted)
            return channel_id, channel, _normalize_status_name(channel.get("name"))
        if target.isdigit():
            raise MaintenanceError(
                f"--status-channel {target} was not found in the guild channels"
            )
        if not allow_create:
            raise MaintenanceError(
                f"status channel {target!r} was not found in the guild"
            )
        if not wanted:
            raise MaintenanceError("--status-channel must be a non-empty channel id or name")
        if len(wanted) > 100:
            raise MaintenanceError(
                f"status channel name {wanted!r} exceeds Discord's 100-character limit"
            )
        return None, None, wanted

    matches = [
        (channel_id, channel)
        for channel_id, channel in channels
        if _normalize_status_name(channel.get("name")) == default_name
    ]
    if len(matches) > 1:
        raise MaintenanceError(
            f"multiple channels are named #{default_name}: "
            f"{', '.join(match[0] for match in matches)}"
        )
    if matches:
        channel_id, channel = matches[0]
        _require_top_level_text_channel(channel, channel_id, default_name)
        return channel_id, channel, default_name
    if not allow_create:
        raise MaintenanceError(
            f"could not locate #{default_name} in the guild to publish the notice"
        )
    return None, None, default_name


def _desired_status_topic(channel: dict[str, Any] | None, locale: str) -> str:
    if locale not in STATUS_TOPICS:
        raise MaintenanceError(
            f"unsupported locale {locale!r}; expected one of {tuple(STATUS_TOPICS)}"
        )
    existing_topic = channel.get("topic") if isinstance(channel, dict) else None
    existing_text = str(existing_topic).strip() if existing_topic is not None else ""
    if existing_text and parse_topic_mark(existing_text) == "ooc":
        return existing_text
    description = existing_text or STATUS_TOPICS[locale]
    try:
        return apply_mark_to_topic("ooc", description)
    except ChannelError as exc:
        raise MaintenanceError(str(exc)) from exc


def _maintenance_overwrites(
    current: Iterable[dict[str, Any]] | None,
    *,
    guild_id: str,
    bot_id: str,
    rank_role_ids: Iterable[str],
    admin_role_id: str | None,
) -> list[dict[str, Any]]:
    updated = normalize_overwrites(current)
    targets: list[str] = [guild_id]
    for role_id in rank_role_ids:
        role_text = str(role_id).strip()
        if not role_text:
            continue
        if admin_role_id is not None and role_text == admin_role_id:
            continue
        if role_text == bot_id:
            continue
        if role_text not in targets:
            targets.append(role_text)
    for target_id in targets:
        updated = upsert_overwrite(
            updated,
            target_id,
            0,
            deny_add=MAINTENANCE_DENY,
            allow_remove=MAINTENANCE_DENY,
        )
    return ensure_bot_overwrite(updated, bot_id)


def _rank_role_ids(manifest: Manifest, admin_role_id: str | None) -> list[str]:
    try:
        declared = _declared_rank_role_ids(manifest)
    except ChannelError as exc:
        raise MaintenanceError(str(exc)) from exc
    result: list[str] = []
    for role_id in declared:
        role_text = str(role_id).strip()
        if not role_text:
            continue
        if admin_role_id is not None and role_text == admin_role_id:
            continue
        if role_text not in result:
            result.append(role_text)
    return result


def _normalize_admin_role(admin_role: str | None, guild_id: str) -> str | None:
    if admin_role is None:
        return None
    text = str(admin_role).strip()
    if not text:
        raise MaintenanceError("--admin-role must be a non-empty role ID")
    if text == guild_id:
        raise MaintenanceError(
            "--admin-role must be a dedicated Admin role, not @everyone"
        )
    return text


def maintenance_notice(locale: str, action: str, reason: str | None = None) -> str:
    if locale not in MAINTENANCE_NOTICES:
        raise MaintenanceError(
            f"unsupported locale {locale!r}; expected one of {tuple(MAINTENANCE_NOTICES)}"
        )
    if action not in ("on", "off"):
        raise MaintenanceError(f"unsupported maintenance action {action!r}; expected on or off")
    text = MAINTENANCE_NOTICES[locale][action]
    reason_text = str(reason).strip() if reason is not None else ""
    if reason_text:
        label = "Reason" if locale == "en" else "Motivo"
        text = f"{text} {label}: {reason_text}"
    if len(text) > MESSAGE_CONTENT_LIMIT:
        raise MaintenanceError(
            f"maintenance notice exceeds Discord's {MESSAGE_CONTENT_LIMIT}-character "
            f"limit ({len(text)} chars); shorten --reason"
        )
    return text


def _mkdir_private(path: Path) -> None:
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
            os.chmod(directory, 0o700)
        except OSError as exc:
            raise MaintenanceError(
                f"could not create private state directory {directory}: {exc}"
            ) from exc
    if not path.is_dir():
        raise MaintenanceError(f"state path {path} exists but is not a directory")


def _write_snapshot(path: Path, payload: dict[str, Any]) -> None:
    _mkdir_private(path.parent)
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise MaintenanceError(
            f"active maintenance snapshot already exists at {path}; refusing to overwrite "
            "(run `theVoid maintenance off` first)"
        ) from exc
    except OSError as exc:
        raise MaintenanceError(
            f"could not create maintenance snapshot {path}: {exc}"
        ) from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)
    except OSError as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise MaintenanceError(
            f"could not write maintenance snapshot {path}: {exc}"
        ) from exc


def load_snapshot(
    manifest: Manifest, state_dir_override: str | Path | None = None
) -> dict[str, Any]:
    path = snapshot_path(manifest, state_dir_override)
    if not path.exists():
        raise MaintenanceError(
            f"no active maintenance snapshot at {path}; run `theVoid maintenance on` first"
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MaintenanceError(
            f"could not read maintenance snapshot {path}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise MaintenanceError(f"maintenance snapshot {path} must contain a JSON object")
    if raw.get("version") != SNAPSHOT_VERSION:
        raise MaintenanceError(
            f"maintenance snapshot {path} has unsupported version {raw.get('version')!r}"
        )
    guild_id = _manifest_guild_id(manifest)
    if str(raw.get("guild_id") or "") != guild_id:
        raise MaintenanceError(
            f"maintenance snapshot {path} belongs to guild {raw.get('guild_id')!r}, "
            f"not {guild_id}"
        )
    if str(raw.get("slug") or "") not in ("", manifest.slug):
        raise MaintenanceError(
            f"maintenance snapshot {path} belongs to slug {raw.get('slug')!r}, "
            f"not {manifest.slug!r}"
        )
    channels = raw.get("channels")
    if not isinstance(channels, dict):
        raise MaintenanceError(
            f"maintenance snapshot {path} field 'channels' must be an object"
        )
    validated: dict[str, dict[str, Any]] = {}
    for channel_id, entry in channels.items():
        channel_text = str(channel_id).strip()
        if not channel_text or not isinstance(entry, dict):
            raise MaintenanceError(
                f"maintenance snapshot {path} has a malformed channel entry {channel_id!r}"
            )
        raw_overwrites = entry.get("permission_overwrites")
        if not isinstance(raw_overwrites, list):
            raise MaintenanceError(
                f"maintenance snapshot {path} channel {channel_text} has a non-list "
                "'permission_overwrites'"
            )
        for overwrite in raw_overwrites:
            if not isinstance(overwrite, dict):
                raise MaintenanceError(
                    f"maintenance snapshot {path} channel {channel_text} has a malformed "
                    f"overwrite {overwrite!r}"
                )
        try:
            normalize_overwrites(raw_overwrites)
        except ChannelError as exc:
            raise MaintenanceError(
                f"maintenance snapshot {path} channel {channel_text} is invalid: {exc}"
            ) from exc
        validated[channel_text] = entry
    raw["channels"] = validated
    raw["_path"] = str(path)
    return raw


def _remove_snapshot(path: Path) -> None:
    try:
        path.unlink()
    except OSError as exc:
        raise MaintenanceError(
            f"could not remove maintenance snapshot {path}: {exc}"
        ) from exc


def _snapshot_payload(
    manifest: Manifest,
    guild_id: str,
    channels: list[tuple[str, dict[str, Any]]],
    *,
    status_channel_id: str | None,
    status_channel_name: str,
    reason: str | None,
    rank_role_ids: list[str],
    admin_role_id: str | None,
) -> dict[str, Any]:
    entries: dict[str, dict[str, Any]] = {}
    for channel_id, channel in channels:
        entries[channel_id] = {
            "name": str(channel.get("name") or ""),
            "type": _channel_type(channel, channel_id),
            "permission_overwrites": _raw_overwrites(channel, channel_id),
        }
    return {
        "version": SNAPSHOT_VERSION,
        "slug": manifest.slug,
        "guild_id": guild_id,
        "created_at": _iso_utc_now(),
        "status_channel_id": status_channel_id,
        "status_channel_name": status_channel_name,
        "reason": reason,
        "rank_role_ids": list(rank_role_ids),
        "admin_role_id": admin_role_id,
        "channels": entries,
    }


def enable_maintenance(
    client: Any,
    manifest: Manifest,
    *,
    status_channel: str | None = None,
    admin_role: str | None = None,
    reason: str | None = None,
    state_dir: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    guild_id = _manifest_guild_id(manifest)
    path = snapshot_path(manifest, state_dir)
    if path.exists():
        raise MaintenanceError(
            f"active maintenance snapshot already exists at {path}; refusing to overwrite "
            "(run `theVoid maintenance off` first)"
        )
    admin_role_id = _normalize_admin_role(admin_role, guild_id)
    rank_role_ids = _rank_role_ids(manifest, admin_role_id)
    reason_text = str(reason).strip() if reason is not None else ""
    reason_value = reason_text or None
    notice = maintenance_notice(manifest.locale, "on", reason_value)

    channels = _fetch_guild_channels(client, guild_id)
    bot_id = _bot_id(client)
    status_id, status_channel_obj, status_name = _resolve_status_channel(
        channels,
        status_channel,
        allow_create=True,
        default_name=_status_channel_name(manifest.locale),
    )
    desired_topic = _desired_status_topic(status_channel_obj, manifest.locale)

    snapshot = _snapshot_payload(
        manifest,
        guild_id,
        channels,
        status_channel_id=status_id,
        status_channel_name=status_name,
        reason=reason_value,
        rank_role_ids=rank_role_ids,
        admin_role_id=admin_role_id,
    )
    snapshot_written = False
    if not dry_run:
        _write_snapshot(path, snapshot)
        snapshot_written = True

    general_results: list[dict[str, Any]] = []
    for channel_id, channel in channels:
        if channel_id == status_id:
            continue
        if is_bug_reports_channel(channel):
            continue
        channel_type = _channel_type(channel, channel_id)
        if channel_type not in MANAGED_CHANNEL_TYPES:
            continue
        current = _raw_overwrites(channel, channel_id)
        updated = _maintenance_overwrites(
            current,
            guild_id=guild_id,
            bot_id=bot_id,
            rank_role_ids=rank_role_ids,
            admin_role_id=admin_role_id,
        )
        changed = _canonical_overwrites(current) != _canonical_overwrites(updated)
        applied = False
        if changed and not dry_run:
            response = client.modify_channel(
                channel_id, {"permission_overwrites": updated}
            )
            if not isinstance(response, dict):
                raise MaintenanceError(
                    f"PATCH /channels/{channel_id} returned {type(response).__name__}, "
                    "expected an object"
                )
            applied = True
        general_results.append(
            {
                "channel_id": channel_id,
                "name": str(channel.get("name") or ""),
                "type": channel_type,
                "changed": changed,
                "applied": applied,
                "overwrites": updated,
            }
        )

    status_created = False
    status_applied = False
    status_changed = False
    status_result_overwrites: list[dict[str, Any]]
    if status_channel_obj is None:
        status_changed = True
        status_result_overwrites = _maintenance_overwrites(
            [],
            guild_id=guild_id,
            bot_id=bot_id,
            rank_role_ids=rank_role_ids,
            admin_role_id=admin_role_id,
        )
        if not dry_run:
            created = client.create_channel(
                guild_id,
                {
                    "name": status_name,
                    "type": CHANNEL_TYPES["text"],
                    "topic": desired_topic,
                    "permission_overwrites": status_result_overwrites,
                },
            )
            if not isinstance(created, dict) or not created.get("id"):
                raise MaintenanceError(
                    f"POST /guilds/{guild_id}/channels for #{status_name} returned "
                    f"no channel id: {created!r}"
                )
            status_id = str(created["id"])
            status_created = True
            status_applied = True
    else:
        assert status_id is not None
        current_status = _raw_overwrites(status_channel_obj, status_id)
        status_result_overwrites = _maintenance_overwrites(
            current_status,
            guild_id=guild_id,
            bot_id=bot_id,
            rank_role_ids=rank_role_ids,
            admin_role_id=admin_role_id,
        )
        overwrites_changed = (
            _canonical_overwrites(current_status)
            != _canonical_overwrites(status_result_overwrites)
        )
        current_topic = str(status_channel_obj.get("topic") or "").strip()
        topic_changed = current_topic != desired_topic
        status_changed = overwrites_changed or topic_changed
        if status_changed and not dry_run:
            payload: dict[str, Any] = {}
            if overwrites_changed:
                payload["permission_overwrites"] = status_result_overwrites
            if topic_changed:
                payload["topic"] = desired_topic
            response = client.modify_channel(status_id, payload)
            if not isinstance(response, dict):
                raise MaintenanceError(
                    f"PATCH /channels/{status_id} returned {type(response).__name__}, "
                    "expected an object"
                )
            status_applied = True

    notice_published = False
    notice_message_id: str | None = None
    if not dry_run:
        message = client.create_message(str(status_id), notice)
        if not isinstance(message, dict) or not message.get("id"):
            raise MaintenanceError(
                f"POST /channels/{status_id}/messages returned no message id: {message!r}"
            )
        notice_message_id = str(message["id"])
        notice_published = True

    return {
        "action": "on",
        "guild_id": guild_id,
        "slug": manifest.slug,
        "locale": manifest.locale,
        "dry_run": bool(dry_run),
        "snapshot_path": str(path),
        "snapshot_written": snapshot_written,
        "status_channel_id": status_id,
        "status_channel_name": status_name,
        "status_channel_created": status_created,
        "status_channel_would_create": bool(status_channel_obj is None and dry_run),
        "status_channel_changed": status_changed,
        "status_channel_applied": status_applied,
        "status_topic": desired_topic,
        "status_overwrites": status_result_overwrites,
        "rank_role_ids": rank_role_ids,
        "admin_role_id": admin_role_id,
        "reason": reason_value,
        "notice": notice,
        "notice_published": notice_published,
        "notice_message_id": notice_message_id,
        "channels": general_results,
    }


def disable_maintenance(
    client: Any,
    manifest: Manifest,
    *,
    status_channel: str | None = None,
    reason: str | None = None,
    state_dir: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    guild_id = _manifest_guild_id(manifest)
    snapshot = load_snapshot(manifest, state_dir)
    path = Path(snapshot["_path"])
    reason_text = str(reason).strip() if reason is not None else ""
    reason_value = reason_text or None
    notice = maintenance_notice(manifest.locale, "off", reason_value)

    channels = _fetch_guild_channels(client, guild_id)
    channels_by_id = {channel_id: channel for channel_id, channel in channels}
    snapshot_channels: dict[str, Any] = snapshot["channels"]

    restore_results: list[dict[str, Any]] = []
    restored_ids: list[str] = []
    unchanged_ids: list[str] = []
    for channel_id, entry in snapshot_channels.items():
        if channel_id not in channels_by_id:
            raise MaintenanceError(
                f"channel {channel_id} from maintenance snapshot is missing from guild "
                f"{guild_id}; cannot restore its permission overwrites"
            )
        channel = channels_by_id[channel_id]
        current = _raw_overwrites(channel, channel_id)
        saved = [dict(overwrite) for overwrite in entry["permission_overwrites"]]
        changed = _canonical_overwrites(current) != _canonical_overwrites(saved)
        applied = False
        if changed:
            if not dry_run:
                response = client.modify_channel(
                    channel_id, {"permission_overwrites": saved}
                )
                if not isinstance(response, dict):
                    raise MaintenanceError(
                        f"PATCH /channels/{channel_id} returned {type(response).__name__}, "
                        "expected an object"
                    )
                applied = True
            restored_ids.append(channel_id)
        else:
            unchanged_ids.append(channel_id)
        restore_results.append(
            {
                "channel_id": channel_id,
                "name": str(channel.get("name") or entry.get("name") or ""),
                "changed": changed,
                "applied": applied,
                "overwrites": saved,
            }
        )

    snapshot_status_id = snapshot.get("status_channel_id")
    explicit_status = status_channel if status_channel is not None else None
    if explicit_status is not None and str(explicit_status).strip():
        status_id, _, _ = _resolve_status_channel(
            channels,
            explicit_status,
            allow_create=False,
            default_name=_status_channel_name(manifest.locale),
        )
    elif snapshot_status_id and str(snapshot_status_id).strip() in channels_by_id:
        status_id = str(snapshot_status_id).strip()
        _require_top_level_text_channel(
            channels_by_id[status_id], status_id, _status_channel_name(manifest.locale)
        )
    else:
        snapshot_status_name = snapshot.get("status_channel_name")
        fallback = None
        if isinstance(snapshot_status_name, str) and snapshot_status_name.strip():
            fallback = snapshot_status_name.strip()
        status_id, _, _ = _resolve_status_channel(
            channels,
            fallback,
            allow_create=False,
            default_name=_status_channel_name(manifest.locale),
        )

    notice_published = False
    notice_message_id: str | None = None
    if not dry_run:
        message = client.create_message(str(status_id), notice)
        if not isinstance(message, dict) or not message.get("id"):
            raise MaintenanceError(
                f"POST /channels/{status_id}/messages returned no message id: {message!r}"
            )
        notice_message_id = str(message["id"])
        notice_published = True

    snapshot_deleted = False
    if not dry_run:
        _remove_snapshot(path)
        snapshot_deleted = True

    return {
        "action": "off",
        "guild_id": guild_id,
        "slug": manifest.slug,
        "locale": manifest.locale,
        "dry_run": bool(dry_run),
        "snapshot_path": str(path),
        "snapshot_deleted": snapshot_deleted,
        "restored": restored_ids,
        "unchanged": unchanged_ids,
        "channels": restore_results,
        "status_channel_id": status_id,
        "reason": reason_value,
        "notice": notice,
        "notice_published": notice_published,
        "notice_message_id": notice_message_id,
    }
