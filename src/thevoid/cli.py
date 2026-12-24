from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from typing import Any, Sequence

from thevoid import __version__
from thevoid.bootstrap import initialize
from thevoid.channels import (
    ChannelError,
    apply_channel_visibility,
    audit_channel_visibility,
    copy_channel_messages,
    create_managed_channel,
    delete_managed_channel,
    ensure_rank_roles,
    grant_access,
    list_rank_roles,
    mark_managed_channel,
    move_managed_channel,
    normalize_mark,
    rename_managed_channel,
    revoke_access,
    set_channel_read_only,
)
from thevoid.commands import (
    build_status,
    get_bot_profile,
    invite_url_command,
    optional_manifest,
    render_bot_profile,
    render_status,
    require_credentials,
    require_guild_id,
    require_manifest,
    sync_bot_profile,
)
from thevoid.config import ConfigError, credentials_path, resolve_manifest_path
from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.doctor import DoctorReport, credential_check, format_report, run_doctor
from thevoid.gateway import GatewayClient, GatewayError
from thevoid.messages import (
    MessageError,
    delete_managed_messages,
    list_channel_messages,
    publish_managed_message,
    render_message,
)
from thevoid.slash_commands import (
    SlashCommandError,
    register_slash_command_handlers,
    sync_guild_commands,
)
from thevoid.sync import SyncError, mirror_sync, run_sync


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="theVoid",
        description="Least-Privilege CLI control plane for roleplay Discord servers (REST API v10).",
    )
    parser.add_argument(
        "--manifest",
        default=None,
        help="path to .thevoid.json (defaults to cwd or $THEVOID_MANIFEST)",
    )
    parser.add_argument("--version", action="store_true", help="print the CLI version and exit")
    subparsers = parser.add_subparsers(dest="command")

    status_parser = subparsers.add_parser("status", help="report manifest, credentials and mirror status")
    status_parser.add_argument("--json", action="store_true", dest="json_output")

    invite_parser = subparsers.add_parser("invite-url", help="print the Least-Privilege OAuth2 invite URL")
    invite_parser.add_argument("--sync-install-params", action="store_true")
    invite_parser.add_argument("--client-id", default=None)

    subparsers.add_parser("doctor", help="audit Developer Portal, permissions, hierarchy and 0600 credentials")

    profile_parser = subparsers.add_parser(
        "bot-profile", help="query or synchronize username, application name and guild nick"
    )
    profile_parser.add_argument("--sync", action="store_true")
    profile_parser.add_argument("--name", default=None)
    profile_parser.add_argument("--username", default=None)
    profile_parser.add_argument("--application-name", default=None)
    profile_parser.add_argument("--nick", default=None)

    channel_parser = subparsers.add_parser("channel", help="create and mark managed categories/channels")
    channel_sub = channel_parser.add_subparsers(dest="channel_action")
    channel_create = channel_sub.add_parser("create", help="create a managed channel or category")
    channel_create.add_argument("--name", required=True)
    channel_create.add_argument("--mark", "--kind", dest="mark", required=True)
    channel_create.add_argument(
        "--type",
        dest="channel_type",
        default="text",
        choices=("text", "voice", "category"),
    )
    channel_create.add_argument("--category", "--category-id", dest="category", default=None)
    channel_create.add_argument("--topic", default=None)
    channel_create.add_argument("--restricted", action="store_true")
    channel_create.add_argument(
        "--allow-user", "--user", "--user-id", dest="allow_users", action="append", default=[]
    )
    channel_mark = channel_sub.add_parser("mark", help="apply the dual [IC]/[OOC] mark to a channel")
    channel_mark.add_argument("--channel", "--channel-id", dest="channel_id", required=True)
    channel_mark.add_argument("--mark", "--kind", dest="mark", required=True)

    channel_rename = channel_sub.add_parser(
        "rename", help="rename or move a managed channel/category preserving marks and bot overwrite"
    )
    channel_rename.add_argument("--channel", "--channel-id", dest="channel_id", required=True)
    channel_rename.add_argument("--name", default=None)
    channel_rename.add_argument("--mark", "--kind", dest="mark", default=None)
    channel_rename.add_argument("--topic", default=None)
    channel_rename.add_argument(
        "--category", "--category-id", dest="category_id", default=None
    )
    channel_rename.add_argument("--position", type=int, default=None)
    channel_rename.add_argument("--dry-run", action="store_true")
    channel_rename.add_argument("--json", action="store_true", dest="json_output")

    channel_move = channel_sub.add_parser(
        "move", help="move a channel to another category or position"
    )
    channel_move.add_argument("--channel", "--channel-id", dest="channel_id", required=True)
    channel_move.add_argument(
        "--category", "--category-id", dest="category_id", default=None
    )
    channel_move.add_argument("--position", type=int, default=None)
    channel_move.add_argument("--mark", "--kind", dest="mark", default=None)
    channel_move.add_argument("--dry-run", action="store_true")
    channel_move.add_argument("--json", action="store_true", dest="json_output")

    channel_read_only = channel_sub.add_parser(
        "read-only", help="deny SEND_MESSAGES and thread creation to @everyone"
    )
    channel_read_only.add_argument(
        "--channel",
        "--channel-id",
        "--category",
        "--category-id",
        dest="channels",
        action="append",
        required=True,
    )
    channel_read_only.add_argument(
        "--rank",
        dest="ranks",
        action="append",
        default=[],
        help="rank key from .thevoid.json to also make read-only (repeatable or comma-separated)",
    )
    channel_read_only.add_argument("--dry-run", action="store_true")
    channel_read_only.add_argument("--json", action="store_true", dest="json_output")

    channel_copy = channel_sub.add_parser(
        "copy", help="copy message history from a source channel to a target channel"
    )
    channel_copy.add_argument(
        "--source", "--source-channel", "--from", dest="source_channel_id", required=True
    )
    channel_copy.add_argument(
        "--target", "--target-channel", "--to", dest="target_channel_id", required=True
    )
    channel_copy.add_argument("--dry-run", action="store_true")
    channel_copy.add_argument("--json", action="store_true", dest="json_output")

    channel_delete = channel_sub.add_parser(
        "delete", help="delete a managed channel/category with explicit confirmation"
    )
    channel_delete.add_argument("--channel", "--channel-id", dest="channel_id", required=True)
    channel_delete.add_argument("--confirm", action="store_true")
    channel_delete.add_argument("--dry-run", action="store_true")
    channel_delete.add_argument("--json", action="store_true", dest="json_output")

    messages_parser = subparsers.add_parser(
        "messages", help="render, publish, list or safely delete guided messages"
    )
    messages_sub = messages_parser.add_subparsers(dest="messages_action")

    def add_message_template_args(action_parser: argparse.ArgumentParser) -> None:
        action_parser.add_argument("--type", dest="message_type", required=True)
        action_parser.add_argument("--locale", default=None)
        action_parser.add_argument("--server-name", default=None)
        action_parser.add_argument("--intro", default=None)
        action_parser.add_argument(
            "--rank",
            dest="ranks",
            action="append",
            default=None,
            help="rank summary line (repeatable)",
        )
        action_parser.add_argument("--area", default=None)
        action_parser.add_argument("--purpose", default=None)
        action_parser.add_argument("--title", default=None)
        action_parser.add_argument(
            "--body", "--text", "--message", dest="body", default=None
        )

    messages_render = messages_sub.add_parser(
        "render", help="render a localized guided message template"
    )
    add_message_template_args(messages_render)
    messages_render.add_argument("--json", action="store_true", dest="json_output")

    messages_publish = messages_sub.add_parser(
        "publish", help="publish a guided message or update it in place by message ID"
    )
    add_message_template_args(messages_publish)
    messages_publish.add_argument(
        "--channel", "--channel-id", dest="channel_id", required=True
    )
    messages_publish.add_argument(
        "--message-id", "--id", dest="message_id", default=None
    )
    messages_publish.add_argument("--dry-run", action="store_true")
    messages_publish.add_argument("--json", action="store_true", dest="json_output")

    messages_list = messages_sub.add_parser(
        "list", help="list recent messages in a channel with their IDs"
    )
    messages_list.add_argument(
        "--channel", "--channel-id", dest="channel_id", required=True
    )
    messages_list.add_argument("--limit", type=int, default=100)
    messages_list.add_argument("--after", default=None)
    messages_list.add_argument("--json", action="store_true", dest="json_output")

    messages_delete = messages_sub.add_parser(
        "delete",
        help="delete explicit message IDs with --confirm or preview with --dry-run",
    )
    messages_delete.add_argument(
        "--channel", "--channel-id", dest="channel_id", required=True
    )
    messages_delete.add_argument(
        "--message-id",
        "--id",
        "--ids",
        dest="message_ids",
        action="append",
        default=[],
        help="explicit message ID to delete (repeatable or comma-separated)",
    )
    messages_delete.add_argument("--confirm", action="store_true")
    messages_delete.add_argument("--dry-run", action="store_true")
    messages_delete.add_argument("--json", action="store_true", dest="json_output")

    access_parser = subparsers.add_parser("access", help="grant or revoke nominal visibility access")
    access_sub = access_parser.add_subparsers(dest="access_action")
    for action in ("grant", "revoke"):
        action_parser = access_sub.add_parser(action, help=f"{action} nominal visibility")
        action_parser.add_argument(
            "--channel", "--channel-id", dest="channel_id", required=True
        )
        action_parser.add_argument(
            "--user", "--user-id", dest="users", action="append", required=True
        )

    roles_parser = subparsers.add_parser(
        "roles", help="list or ensure IC rank roles mapped in .thevoid.json ranks"
    )
    roles_sub = roles_parser.add_subparsers(dest="roles_action")
    roles_list = roles_sub.add_parser("list", help="list rank roles and mapping status")
    roles_list.add_argument("--json", action="store_true", dest="json_output")
    roles_ensure = roles_sub.add_parser(
        "ensure", help="create or normalize rank roles with zero permissions"
    )
    roles_ensure.add_argument("--dry-run", action="store_true")
    roles_ensure.add_argument("--json", action="store_true", dest="json_output")

    visibility_parser = subparsers.add_parser(
        "visibility", help="apply or audit rank-based channel/category visibility"
    )
    visibility_sub = visibility_parser.add_subparsers(dest="visibility_action")
    for action, help_text in (
        ("apply", "apply restricted -VIEW and rank VIEW_CHANNEL allows"),
        ("audit", "audit visibility matrix and ADR-0001 bot overwrite"),
    ):
        action_parser = visibility_sub.add_parser(action, help=help_text)
        action_parser.add_argument(
            "--channel",
            "--channel-id",
            "--category",
            "--category-id",
            dest="channels",
            action="append",
            required=True,
        )
        action_parser.add_argument(
            "--rank",
            dest="ranks",
            action="append",
            default=[],
            help="rank key from .thevoid.json (repeatable or comma-separated)",
        )
        restriction = action_parser.add_mutually_exclusive_group()
        restriction.add_argument(
            "--restricted", dest="restricted", action="store_true"
        )
        restriction.add_argument(
            "--unrestricted", "--public", dest="restricted", action="store_false"
        )
        action_parser.set_defaults(restricted=True)
        if action == "apply":
            action_parser.add_argument("--dry-run", action="store_true")
            action_parser.add_argument(
                "--cleanup-residual-overwrites",
                action="store_true",
                help=(
                    "remove residual VIEW_CHANNEL overwrites of declared manifest "
                    "ranks not authorized on a restricted channel"
                ),
            )
        action_parser.add_argument("--json", action="store_true", dest="json_output")

    init_parser = subparsers.add_parser(
        "init", help="bootstrap manifest, 0600 credentials, mirror, doctor and bot-profile"
    )
    init_parser.add_argument("--slug", "--server-slug", dest="slug", default=None)
    init_parser.add_argument("--name", default=None)
    init_parser.add_argument("--guild-id", dest="guild_id", default=None)
    init_parser.add_argument("--client-id", dest="client_id", default=None)
    init_parser.add_argument("--owner-id", dest="owner_id", default=None)
    init_parser.add_argument("--locale", choices=("en", "es"), default=None)
    init_parser.add_argument(
        "--mirror-visibility",
        "--visibility",
        dest="mirror_visibility",
        choices=("public", "private"),
        default=None,
    )
    init_parser.add_argument("--public", dest="public_flag", action="store_true")
    init_parser.add_argument("--private", dest="private_flag", action="store_true")
    init_parser.add_argument("--mirror-path", dest="mirror_path", default=None)
    init_parser.add_argument("--migrate-env", dest="migrate_env", default=None)
    init_parser.add_argument("--skip-mirror", dest="skip_mirror", action="store_true")

    subparsers.add_parser("sync", help="extract [IC] messages (never fetching [OOC] channels)")

    commands_parser = subparsers.add_parser(
        "commands", help="synchronize guild-scoped Slash Commands"
    )
    commands_sub = commands_parser.add_subparsers(dest="commands_action")
    commands_sync = commands_sub.add_parser(
        "sync", help="bulk overwrite guild Slash Commands for the manifest locale"
    )
    commands_sync.add_argument("--client-id", default=None)

    subparsers.add_parser(
        "daemon",
        help="run the optional Discord Gateway v10 daemon (requires theVoid[daemon])",
    )

    subparsers.add_parser(
        "mirror-sync", help="commit and push new [IC] mirror changes to main"
    )

    return parser


def _split_ids(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        for part in str(value).split(","):
            stripped = part.strip()
            if stripped:
                result.append(stripped)
    return result


def _api_client(manifest_path: str | None) -> tuple[Any, Any, DiscordClient]:
    manifest = require_manifest(manifest_path)
    credentials = require_credentials(manifest)
    return manifest, credentials, DiscordClient(credentials.bot_token)


def _handle_doctor(manifest_path: str | None) -> int:
    manifest = require_manifest(manifest_path)
    cred_path = credentials_path(manifest.slug)
    preflight = DoctorReport()
    check = credential_check(cred_path)
    preflight.checks.append(check)
    if not check.passed:
        print(format_report(preflight))
        return 1
    credentials = require_credentials(manifest)
    client = DiscordClient(credentials.bot_token)
    report = run_doctor(manifest, credentials, client)
    print(format_report(report))
    return 0 if report.ok else 1


def _handle_channel(args: argparse.Namespace) -> int:
    if args.channel_action == "create":
        manifest, _, client = _api_client(args.manifest)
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
        print(f"created channel: {channel_id} ({created.get('name') if isinstance(created, dict) else ''})")
        return 0
    if args.channel_action == "mark":
        manifest, _, client = _api_client(args.manifest)
        normalize_mark(args.mark)
        updated = mark_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            mark=args.mark,
        )
        print(f"marked channel: {args.channel_id} ({updated.get('name') if isinstance(updated, dict) else ''})")
        return 0
    if args.channel_action == "rename":
        manifest, _, client = _api_client(args.manifest)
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
        manifest, _, client = _api_client(args.manifest)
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
        manifest, _, client = _api_client(args.manifest)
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
        manifest, _, client = _api_client(args.manifest)
        require_guild_id(manifest)
        result = copy_channel_messages(
            client,
            manifest,
            source_channel_id=args.source_channel_id,
            target_channel_id=args.target_channel_id,
            dry_run=args.dry_run,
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
    if args.channel_action == "delete":
        manifest, _, client = _api_client(args.manifest)
        require_guild_id(manifest)
        result = delete_managed_channel(
            client,
            manifest,
            channel_id=args.channel_id,
            confirm=args.confirm,
            dry_run=args.dry_run,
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
        "channel requires an action: create, mark, rename, move, read-only, copy or delete"
    )


def _handle_messages(args: argparse.Namespace) -> int:
    action = args.messages_action
    if action not in ("render", "publish", "list", "delete"):
        raise ConfigError(
            "messages requires an action: render, publish, list or delete"
        )
    if action == "render":
        locale = args.locale
        if locale is None:
            manifest = optional_manifest(args.manifest)
            locale = manifest.locale if manifest is not None else "en"
        content = render_message(
            args.message_type,
            locale,
            server_name=args.server_name,
            intro=args.intro,
            ranks=args.ranks,
            area=args.area,
            purpose=args.purpose,
            title=args.title,
            body=args.body,
        )
        if args.json_output:
            payload = {
                "type": args.message_type,
                "locale": locale,
                "content": content,
            }
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(content)
        return 0
    if action == "publish":
        manifest, _, client = _api_client(args.manifest)
        result = publish_managed_message(
            client,
            manifest,
            channel_id=args.channel_id,
            message_type=args.message_type,
            locale=args.locale,
            message_id=args.message_id,
            dry_run=args.dry_run,
            server_name=args.server_name,
            intro=args.intro,
            ranks=args.ranks,
            area=args.area,
            purpose=args.purpose,
            title=args.title,
            body=args.body,
        )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            prefix = (
                "would update"
                if result["action"] == "would_update"
                else "would publish"
                if result["action"] == "would_publish"
                else "updated"
                if result["action"] == "updated"
                else "published"
            )
            target = (
                f"message {result['message_id']}"
                if result["message_id"] is not None
                else "message"
            )
            print(
                f"{prefix} {target} in channel {result['channel_id']} "
                f"({result['message_type']}/{result['locale']})"
            )
            if result["dry_run"]:
                print(result["content"])
        return 0
    if action == "list":
        manifest, _, client = _api_client(args.manifest)
        result = list_channel_messages(
            client,
            manifest,
            channel_id=args.channel_id,
            limit=args.limit,
            after=args.after,
        )
        if args.json_output:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            if not result["messages"]:
                print(f"no messages found in channel {result['channel_id']}")
            for message in result["messages"]:
                preview = " ".join(message["content"].split())
                if len(preview) > 80:
                    preview = preview[:77] + "..."
                print(
                    f"{message['id']} {message.get('timestamp') or ''} "
                    f"{preview}".rstrip()
                )
        return 0
    manifest, _, client = _api_client(args.manifest)
    result = delete_managed_messages(
        client,
        manifest,
        channel_id=args.channel_id,
        message_ids=_split_ids(args.message_ids),
        confirm=args.confirm,
        dry_run=args.dry_run,
    )
    if args.json_output:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        if result["dry_run"]:
            print(
                f"would delete {len(result['would_delete'])} message(s) from "
                f"channel {result['channel_id']}: "
                f"{', '.join(result['would_delete'])}"
            )
        else:
            print(
                f"deleted {len(result['deleted'])} message(s) from channel "
                f"{result['channel_id']}: {', '.join(result['deleted'])}"
            )
    return 0


def _handle_access(args: argparse.Namespace) -> int:
    if args.access_action not in ("grant", "revoke"):
        raise ConfigError("access requires an action: grant or revoke")
    _, _, client = _api_client(args.manifest)
    users = _split_ids(args.users)
    if args.access_action == "grant":
        grant_access(client, channel_id=args.channel_id, user_ids=users)
        print(f"granted VIEW_CHANNEL on channel {args.channel_id} to {', '.join(users)}")
    else:
        revoke_access(client, channel_id=args.channel_id, user_ids=users)
        print(f"revoked VIEW_CHANNEL on channel {args.channel_id} from {', '.join(users)}")
    return 0


def _handle_roles(args: argparse.Namespace) -> int:
    if args.roles_action not in ("list", "ensure"):
        raise ConfigError("roles requires an action: list or ensure")
    manifest, _, client = _api_client(args.manifest)
    if args.roles_action == "list":
        entries = list_rank_roles(client, manifest)
        payload = {"guild_id": manifest.guild_id, "ranks": entries}
        if args.json_output:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            if not entries:
                print("no rank roles configured under 'ranks' in manifest")
            for entry in entries:
                line = (
                    f"rank {entry['key']}: status={entry['status']} "
                    f"role_id={entry['role_id'] or '(none)'} name={entry['name']}"
                )
                if entry["issues"]:
                    line += f" issues={'; '.join(entry['issues'])}"
                print(line)
        return 0
    result = ensure_rank_roles(client, manifest, dry_run=args.dry_run)
    if args.json_output:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        if not result["ranks"]:
            print("no rank roles configured under 'ranks' in manifest")
        for key, role_id in result["ranks"].items():
            print(f"rank {key}: {role_id or '(pending dry-run creation)'}")
        for entry in result["created"]:
            action = "would create" if entry.get("would_create") else "created"
            print(f"{action} role {entry['name']!r}: {entry['role_id'] or '(dry-run)'}")
        for entry in result["updated"]:
            action = "would normalize" if entry.get("would_update") else "normalized"
            print(f"{action} role {entry['name']!r} ({entry['role_id']}) permissions=0")
        for entry in result["existing"]:
            print(f"unchanged role {entry['name']!r} ({entry['role_id']})")
    return 0


def _handle_visibility(args: argparse.Namespace) -> int:
    if args.visibility_action not in ("apply", "audit"):
        raise ConfigError("visibility requires an action: apply or audit")
    manifest, _, client = _api_client(args.manifest)
    require_guild_id(manifest)
    channels = _split_ids(args.channels)
    if not channels:
        raise ConfigError("visibility requires at least one --channel ID")
    ranks = _split_ids(args.ranks)
    if args.visibility_action == "apply":
        results = [
            apply_channel_visibility(
                client,
                manifest,
                channel_id=channel_id,
                rank_keys=ranks,
                restricted=args.restricted,
                cleanup_residual_overwrites=args.cleanup_residual_overwrites,
                dry_run=args.dry_run,
            )
            for channel_id in channels
        ]
        payload = {
            "restricted": bool(args.restricted),
            "cleanup_residual_overwrites": bool(args.cleanup_residual_overwrites),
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
                    f"{state} restricted={result['restricted']}"
                )
        return 0

    reports = [
        audit_channel_visibility(
            client,
            manifest,
            channel_id=channel_id,
            rank_keys=ranks,
            restricted=args.restricted,
        )
        for channel_id in channels
    ]
    ok = all(report["ok"] for report in reports)
    payload = {
        "restricted": bool(args.restricted),
        "ok": ok,
        "ranks": ranks,
        "channels": reports,
    }
    if args.json_output:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for report in reports:
            status = "OK" if report["ok"] else "FAIL"
            print(
                f"channel {report['channel_id']} ({report.get('name')}): {status} "
                f"restricted={report['restricted']}"
            )
            for issue in report["issues"]:
                print(f"  issue: {issue}")
    return 0 if ok else 1


def _handle_init(args: argparse.Namespace) -> int:
    if args.public_flag and args.private_flag:
        raise ConfigError("--public and --private are mutually exclusive")
    visibility = args.mirror_visibility
    if args.private_flag:
        visibility = "private"
    elif args.public_flag:
        visibility = "public"
    updates = {
        "slug": args.slug,
        "name": args.name,
        "guild_id": args.guild_id,
        "client_id": args.client_id,
        "owner_id": args.owner_id,
        "locale": args.locale,
        "mirror_visibility": visibility,
        "mirror_path": args.mirror_path,
    }
    result = initialize(
        resolve_manifest_path(args.manifest),
        updates=updates,
        migrate_env=args.migrate_env,
        skip_mirror=args.skip_mirror,
        client_factory=DiscordClient,
    )
    print(result.output)
    return 0 if result.ok else 1


def _handle_sync(args: argparse.Namespace) -> int:
    manifest, _, client = _api_client(args.manifest)
    result = run_sync(manifest, client)
    print(result.render())
    return 0


def _handle_commands(args: argparse.Namespace) -> int:
    if args.commands_action != "sync":
        raise SlashCommandError("commands requires an action: sync")
    manifest, credentials, client = _api_client(args.manifest)
    synced = sync_guild_commands(
        client,
        manifest,
        credentials=credentials,
        application_id=args.client_id,
    )
    names = ", ".join(
        f"/{entry.get('name')}" for entry in synced if isinstance(entry, dict)
    ) or "none"
    print(
        f"synced {len(synced)} guild command(s) for guild {manifest.guild_id} "
        f"({manifest.locale}): {names}"
    )
    return 0


async def _run_daemon(gateway: Any) -> None:
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, gateway.stop)
            installed.append(sig)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await gateway.run()
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)


def _handle_daemon(args: argparse.Namespace) -> int:
    manifest = require_manifest(args.manifest)
    credentials = require_credentials(manifest)
    client = DiscordClient(credentials.bot_token)
    gateway = GatewayClient(client, credentials.bot_token)
    register_slash_command_handlers(
        gateway, client, manifest, credentials=credentials
    )
    asyncio.run(_run_daemon(gateway))
    return 0


def _handle_mirror_sync(args: argparse.Namespace) -> int:
    manifest = require_manifest(args.manifest)
    result = mirror_sync(manifest)
    if not result["changed"]:
        print(f"mirror-sync: no changes in {result['path']}")
        return 0
    print(f"mirror-sync: committed and pushed to main in {result['path']}")
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "status":
        status = build_status(args.manifest)
        if args.json_output:
            print(json.dumps(status, indent=2, sort_keys=True))
        else:
            print(render_status(status))
        return 0

    if args.command == "invite-url":
        manifest = optional_manifest(args.manifest)
        url = invite_url_command(
            client_id=args.client_id,
            sync_install_params=args.sync_install_params,
            manifest=manifest,
        )
        print(url)
        return 0

    if args.command == "doctor":
        return _handle_doctor(args.manifest)

    if args.command == "bot-profile":
        manifest, _, client = _api_client(args.manifest)
        guild_id = require_guild_id(manifest)
        if args.sync:
            username = args.username
            application_name = args.application_name
            nick = args.nick
            if args.name is not None:
                if username is None:
                    username = args.name
                if application_name is None:
                    application_name = args.name
                if nick is None:
                    nick = args.name
            profile = sync_bot_profile(
                client,
                guild_id,
                username=username,
                application_name=application_name,
                nick=nick,
            )
        else:
            if any(
                value is not None
                for value in (args.name, args.username, args.application_name, args.nick)
            ):
                raise ConfigError(
                    "profile target values were provided without --sync; "
                    "use `bot-profile --sync ...` to update Discord"
                )
            profile = get_bot_profile(client, guild_id)
        print(render_bot_profile(profile))
        return 0

    if args.command == "channel":
        return _handle_channel(args)

    if args.command == "messages":
        return _handle_messages(args)

    if args.command == "access":
        return _handle_access(args)

    if args.command == "roles":
        return _handle_roles(args)

    if args.command == "visibility":
        return _handle_visibility(args)

    if args.command == "init":
        return _handle_init(args)

    if args.command == "sync":
        return _handle_sync(args)

    if args.command == "commands":
        return _handle_commands(args)

    if args.command == "mirror-sync":
        return _handle_mirror_sync(args)

    if args.command == "daemon":
        return _handle_daemon(args)

    raise ConfigError("no command provided; run `theVoid --help`")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return 0
    try:
        return _dispatch(args)
    except (
        ConfigError,
        ChannelError,
        MessageError,
        DiscordAPIError,
        GatewayError,
        SlashCommandError,
        SyncError,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
