from __future__ import annotations

import argparse
import json
import os
from typing import Any, Callable, Sequence

from thevoid.bug_reports import ensure_bug_reports_channel
from thevoid.changelog import ensure_changelog_channel
from thevoid.changelog_log import ChangelogLogger
from thevoid.channels import (
    ChannelError,
    copy_channel_messages,
    create_managed_channel,
    delete_managed_channel,
    mark_managed_channel,
    migrate_channel_to_forum,
    move_managed_channel,
    normalize_mark,
    rename_managed_channel,
    set_channel_read_only,
)
from thevoid.commands import require_guild_id
from thevoid.commands_guide import sync_commands_guide
from thevoid.config import (
    ConfigError,
    persist_manifest_changelog_channel_id,
    persist_manifest_commands_guide_channel_id,
)
from thevoid.discord_client import DiscordAPIError
from thevoid.maintenance import (
    MaintenanceError,
    disable_maintenance,
    enable_maintenance,
)
from thevoid.slash_commands import SlashCommandError, sync_guild_commands

SKIP_COMMAND_SYNC_ENV = "THEVOID_SKIP_COMMAND_SYNC"
_TRUTHY_FLAG_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_FLAG_VALUES = frozenset({"", "0", "false", "no", "off"})


def skip_command_sync_requested(cli_flag: bool = False) -> bool:
    if cli_flag:
        return True
    raw = os.environ.get(SKIP_COMMAND_SYNC_ENV)
    if raw is None:
        return False
    normalized = raw.strip().lower()
    if normalized in _TRUTHY_FLAG_VALUES:
        return True
    if normalized in _FALSY_FLAG_VALUES:
        return False
    raise ConfigError(
        f"{SKIP_COMMAND_SYNC_ENV} must be 1/0/true/false/yes/no/on/off, got {raw!r}"
    )


def redact_discord_error(
    exc: DiscordAPIError, secret: str | None
) -> DiscordAPIError:
    def scrub(value: str | None) -> str | None:
        if value is None or not secret:
            return value
        return value.replace(secret, "[REDACTED]")

    return DiscordAPIError(
        scrub(exc.message) or "Discord API request failed",
        status=exc.status,
        code=exc.code,
        method=exc.method,
        path=scrub(exc.path),
    )


def _persist_guide_channel_if_writable(manifest: Any, channel_id: str) -> bool:
    path = os.fspath(manifest.path)
    if not os.path.isfile(path) or not os.access(path, os.W_OK):
        return False
    parent = os.path.dirname(os.path.abspath(path))
    if not os.access(parent, os.W_OK):
        return False
    return persist_manifest_commands_guide_channel_id(manifest, channel_id)


def sync_daemon_commands(
    manifest: Any, credentials: Any, client: Any
) -> list[dict[str, Any]]:
    try:
        synced = sync_guild_commands(client, manifest, credentials=credentials)
        guide = sync_commands_guide(client, manifest)
        _persist_guide_channel_if_writable(manifest, guide["channel_id"])
        return synced
    except DiscordAPIError as exc:
        raise redact_discord_error(exc, credentials.bot_token) from None
    except (SlashCommandError, ChannelError) as exc:
        message = str(exc)
        if credentials.bot_token:
            message = message.replace(credentials.bot_token, "[REDACTED]")
        raise type(exc)(message) from None


def _handle_maintenance(
    args: argparse.Namespace,
    api_client: Callable[[str | None], tuple[Any, Any, Any]],
) -> int:
    if args.maintenance_action not in ("on", "off"):
        raise MaintenanceError("maintenance requires an action: on or off")
    manifest, _, client = api_client(args.manifest)
    if args.maintenance_action == "on":
        result = enable_maintenance(
            client,
            manifest,
            status_channel=args.status_channel,
            admin_role=args.admin_role,
            reason=args.reason,
            state_dir=args.state_dir,
            dry_run=args.dry_run,
        )
    else:
        result = disable_maintenance(
            client,
            manifest,
            status_channel=args.status_channel,
            reason=args.reason,
            state_dir=args.state_dir,
            dry_run=args.dry_run,
        )
    if not result["dry_run"]:
        logger = ChangelogLogger(
            client, manifest, command=f"maintenance {args.maintenance_action}"
        )
        action = (
            "maintenance_enabled"
            if args.maintenance_action == "on"
            else "maintenance_disabled"
        )
        logger.log(action)
    if args.json_output:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if result["action"] == "on":
        if result["dry_run"]:
            state = "would enable"
        else:
            state = "enabled"
        snapshot_state = (
            f"snapshot={result['snapshot_path']}"
            if result["snapshot_written"] or result["dry_run"]
            else f"snapshot={result['snapshot_path']} (not written)"
        )
        print(
            f"maintenance {state} for guild {result['guild_id']}: {snapshot_state}; "
            f"channels={len(result['channels'])}, "
            f"status_channel={result['status_channel_id'] or '(pending)'}"
        )
    else:
        state = "would disable" if result["dry_run"] else "disabled"
        print(
            f"maintenance {state} for guild {result['guild_id']}: "
            f"restored={len(result['restored'])}, unchanged={len(result['unchanged'])}, "
            f"snapshot_deleted={result['snapshot_deleted']}"
        )
    return 0


def _split_ids(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        for part in str(value).split(","):
            stripped = part.strip()
            if stripped:
                result.append(stripped)
    return result


def _handle_changelog(
    args: argparse.Namespace,
    api_client: Callable[[str | None], tuple[Any, Any, Any]],
) -> int:
    if args.changelog_action != "ensure":
        raise ConfigError("changelog requires an action: ensure")
    manifest, _, client = api_client(args.manifest)
    result = ensure_changelog_channel(client, manifest)
    persist_manifest_changelog_channel_id(manifest, result["channel_id"])
    if args.json_output:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            f"changelog channel {result['channel_id']} "
            f"(#{result['name']}): {result['action']}"
        )
    return 0


def _handle_bug_reports(
    args: argparse.Namespace,
    api_client: Callable[[str | None], tuple[Any, Any, Any]],
) -> int:
    if args.bug_reports_action != "ensure":
        raise ConfigError("bug-reports requires an action: ensure")
    manifest, _, client = api_client(args.manifest)
    result = ensure_bug_reports_channel(client, manifest, dry_run=args.dry_run)
    if args.json_output:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        channel_ref = result["channel_id"] or "(new)"
        extra = " (intro sent)" if result["intro_published"] else ""
        print(
            f"bug-reports channel {channel_ref} "
            f"(#{result['name']}): {result['action']}{extra}"
        )
    return 0


def _handle_channel(
    args: argparse.Namespace,
    api_client: Callable[[str | None], tuple[Any, Any, Any]],
) -> int:
    if args.channel_action == "create":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        normalize_mark(args.mark)
        created = create_managed_channel(
            client,
            manifest,
            name=args.name,
            mark=args.mark,
            channel_type=args.channel_type,
            category_id=args.category,
            topic=args.topic,
            restricted=args.restricted,
            allow_user_ids=_split_ids(args.allow_users),
        )
        channel_id = created.get("id") if isinstance(created, dict) else None
        created_name = (
            str(created.get("name") or args.name)
            if isinstance(created, dict)
            else args.name
        )
        ChangelogLogger(client, manifest, command="channel create").log(
            "channel_created", name=created_name
        )
        print(f"created channel: {channel_id} ({created.get('name') if isinstance(created, dict) else ''})")
        return 0
    if args.channel_action == "mark":
        manifest, _, client = api_client(args.manifest)
        normalized_mark = normalize_mark(args.mark)
        updated = mark_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            mark=normalized_mark,
        )
        updated_name = (
            str(updated.get("name") or args.channel_id)
            if isinstance(updated, dict)
            else args.channel_id
        )
        ChangelogLogger(client, manifest, command="channel mark").log(
            "channel_marked", name=updated_name, mark=normalized_mark
        )
        print(f"marked channel: {args.channel_id} ({updated.get('name') if isinstance(updated, dict) else ''})")
        return 0
    if args.channel_action == "rename":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        result = rename_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            name=args.name,
            mark=args.mark,
            topic=args.topic,
            category_id=args.category_id,
            position=args.position,
            dry_run=args.dry_run,
        )
        if not result["dry_run"] and result["applied"]:
            payload = result.get("payload") or {}
            changed_fields = list(result.get("changed_fields") or [])
            name = str(result.get("name") or result["channel_id"])
            logger = ChangelogLogger(client, manifest, command="channel rename")
            if "name" in changed_fields:
                logger.log(
                    "channel_renamed",
                    previous_name=result.get("previous_name") or result["channel_id"],
                    name=name,
                )
            if "parent_id" in changed_fields:
                logger.log(
                    "channel_moved",
                    name=name,
                    category=payload.get("parent_id") or args.category_id,
                )
            other_fields = [
                field
                for field in ("topic", "permission_overwrites", "position")
                if field in changed_fields
            ]
            if other_fields:
                logger.log(
                    "channel_updated",
                    name=name,
                    details=", ".join(other_fields),
                )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            if result["dry_run"]:
                state = "would update" if result["changed"] else "unchanged"
            else:
                state = "updated" if result["applied"] else "unchanged"
            print(f"channel {result['channel_id']} ({result.get('name')}): {state}")
        return 0
    if args.channel_action == "move":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        result = move_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            category_id=args.category_id,
            position=args.position,
            mark=args.mark,
            dry_run=args.dry_run,
        )
        if not result["dry_run"] and result["applied"]:
            payload = result.get("payload") or {}
            changed_fields = list(result.get("changed_fields") or [])
            name = str(result.get("name") or result["channel_id"])
            logger = ChangelogLogger(client, manifest, command="channel move")
            if "parent_id" in changed_fields:
                logger.log(
                    "channel_moved",
                    name=name,
                    category=payload.get("parent_id") or args.category_id,
                )
            other_fields = [
                field
                for field in ("name", "topic", "permission_overwrites", "position")
                if field in changed_fields
            ]
            if other_fields:
                logger.log(
                    "channel_updated",
                    name=name,
                    details=", ".join(other_fields),
                )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            if result["dry_run"]:
                state = "would move" if result["changed"] else "unchanged"
            else:
                state = "moved" if result["applied"] else "unchanged"
            print(f"channel {result['channel_id']} ({result.get('name')}): {state}")
        return 0
    if args.channel_action == "read-only":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        channels = _split_ids(args.channels)
        if not channels:
            raise ConfigError("channel read-only requires at least one --channel ID")
        ranks = _split_ids(args.ranks)
        results = [
            set_channel_read_only(
                client,
                manifest,
                channel_id=channel_id,
                read_only=True,
                rank_keys=ranks,
                dry_run=args.dry_run,
            )
            for channel_id in channels
        ]
        if not args.dry_run:
            logger = ChangelogLogger(
                client, manifest, command="channel read-only"
            )
            for result in results:
                if result["applied"]:
                    logger.log(
                        "channel_read_only",
                        name=str(result.get("name") or result["channel_id"]),
                    )
        payload = {
            "read_only": True,
            "dry_run": bool(args.dry_run),
            "ranks": ranks,
            "channels": results,
        }
        if args.json_output:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            for result in results:
                if result["dry_run"]:
                    state = "would update" if result["changed"] else "unchanged"
                else:
                    state = "updated" if result["applied"] else "unchanged"
                print(
                    f"channel {result['channel_id']} ({result.get('name')}): "
                    f"{state} read_only={result['read_only']}"
                )
        return 0
    if args.channel_action == "copy":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        result = copy_channel_messages(
            client,
            manifest,
            source_channel_id=args.source_channel_id,
            target_channel_id=args.target_channel_id,
            dry_run=args.dry_run,
        )
        if not result["dry_run"] and result["copied"]:
            ChangelogLogger(client, manifest, command="channel copy").log(
                "channel_copied",
                count=result["copied"],
                source=result["source_channel_id"],
                target=result["target_channel_id"],
            )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            verb = "would copy" if result["dry_run"] else "copied"
            print(
                f"channel copy {result['source_channel_id']} -> "
                f"{result['target_channel_id']}: {verb} {result['would_copy'] if result['dry_run'] else result['copied']} "
                f"message(s), skipped={result['skipped']}, "
                f"parts_created={result['parts_created']}"
            )
        return 0
    if args.channel_action == "migrate-forum":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        result = migrate_channel_to_forum(
            client,
            manifest,
            source_channel_id=args.source_channel_id,
            target_channel_id=args.target_channel_id,
            name=args.name,
            category_id=args.category,
            mark=args.mark,
            layout=args.layout,
            sort_order=args.sort,
            admin_role=args.admin_role,
            dry_run=args.dry_run,
        )
        if not result["dry_run"]:
            forum = result["forum"]
            ChangelogLogger(
                client, manifest, command="channel migrate-forum"
            ).log(
                "forum_migrated",
                source=result["source_channel_id"],
                name=forum["name"],
            )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            forum = result["forum"]
            verb = "would reuse" if forum["action"] == "reuse" else "would create"
            if not result["dry_run"]:
                verb = "reused" if forum["action"] == "reuse" else "created"
            tag_names = ", ".join(tag["name"] for tag in result["tags"]) or "none"
            print(
                f"forum {verb}: {forum['channel_id'] or '(pending)'} ({forum['name']}) "
                f"tags={tag_names} layout={forum['default_forum_layout']} "
                f"sort={forum['default_sort_order']}"
            )
            print(
                f"profile threads={result['thread_count']} "
                f"source_messages={result['source_messages']} "
                f"attachments={result['attachments']} urls={result['urls']} "
                f"directory_entries={len(result['directory_entries'])}"
            )
            archive = result["archive"]
            if archive["dry_run"]:
                state = "would update" if archive["changed"] else "unchanged"
            else:
                state = "updated" if archive["applied"] else "unchanged"
            print(f"source channel {archive['channel_id']}: {state} (not deleted)")
        return 0
    if args.channel_action == "delete":
        manifest, _, client = api_client(args.manifest)
        require_guild_id(manifest)
        result = delete_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            confirm=args.confirm,
            dry_run=args.dry_run,
        )
        if result["deleted"]:
            ChangelogLogger(client, manifest, command="channel delete").log(
                "channel_deleted",
                name=str(result.get("name") or result["channel_id"]),
            )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            if result["dry_run"]:
                print(
                    f"channel {result['channel_id']} ({result.get('name')}): "
                    "would delete (dry-run)"
                )
            else:
                print(f"deleted channel {result['channel_id']} ({result.get('name')})")
        return 0
    raise ConfigError(
        "channel requires an action: create, mark, rename, move, read-only, copy, "
        "migrate-forum or delete"
    )
