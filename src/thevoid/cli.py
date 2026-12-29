from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from typing import Any, Sequence

from thevoid import __version__
from thevoid.bootstrap import initialize
from thevoid.changelog_log import (
    ChangelogLogError,
    ChangelogLogger,
    bot_profile_changes,
)
from thevoid.channels import (
    ChannelError,
    apply_channel_visibility,
    audit_channel_visibility,
    copy_channel_messages,
    create_managed_channel,
    delete_managed_channel,
    ensure_rank_roles,
    grant_access,
    list_guild_roles,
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
from thevoid.commands_guide import sync_commands_guide
from thevoid.config import (
    ConfigError,
    credentials_path,
    persist_manifest_commands_guide_channel_id,
    persist_manifest_ranks,
    resolve_manifest_path,
)
from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.doctor import (
    DoctorReport,
    credential_check,
    format_report,
    report_to_dict,
    run_doctor,
)
from thevoid.gateway import GatewayClient, GatewayError
from thevoid.maintenance import MaintenanceError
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
from thevoid.snapshot import build_snapshot, write_snapshot
from thevoid.sync import SyncError, mirror_sync, run_sync
from thevoid.cli_handlers import (
    _handle_bug_reports,
    _handle_changelog,
    _handle_channel,
    _handle_maintenance,
    _split_ids,
    redact_discord_error,
    skip_command_sync_requested,
    sync_daemon_commands,
)
from thevoid.cli_parser import register_subparsers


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
    register_subparsers(subparsers)

    return parser

def _api_client(manifest_path: str | None) -> tuple[Any, Any, DiscordClient]:
    manifest = require_manifest(manifest_path)
    credentials = require_credentials(manifest)
    return manifest, credentials, DiscordClient(credentials.bot_token)


def _handle_snapshot(args: argparse.Namespace) -> int:
    manifest, _, client = _api_client(args.manifest)
    snapshot = build_snapshot(client, manifest)
    rendered = json.dumps(snapshot, indent=2, sort_keys=True)
    if args.output:
        path = write_snapshot(snapshot, args.output)
        if args.json_output:
            print(rendered)
        else:
            print(
                f"snapshot written to {path} "
                f"(guild={snapshot['guild']['id']}, "
                f"roles={len(snapshot['roles'])}, "
                f"channels={len(snapshot['channels'])})"
            )
        return 0
    print(rendered)
    return 0


def _handle_doctor(manifest_path: str | None, *, json_output: bool = False) -> int:
    manifest = require_manifest(manifest_path)
    cred_path = credentials_path(manifest.slug)
    preflight = DoctorReport()
    check = credential_check(cred_path)
    preflight.checks.append(check)
    if not check.passed:
        if json_output:
            print(json.dumps(report_to_dict(preflight), indent=2, sort_keys=True))
        else:
            print(format_report(preflight))
        return 1
    credentials = require_credentials(manifest)
    client = DiscordClient(credentials.bot_token)
    report = run_doctor(manifest, credentials, client)
    if json_output:
        print(json.dumps(report_to_dict(report), indent=2, sort_keys=True))
    else:
        print(format_report(report))
    return 0 if report.ok else 1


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
        if not result["dry_run"]:
            logger = ChangelogLogger(
                client, manifest, command="messages publish"
            )
            if result["action"] == "updated":
                logger.log(
                    "message_updated",
                    message_id=result["message_id"],
                    channel=result["channel_id"],
                    message_type=result["message_type"],
                    locale=result["locale"],
                )
            else:
                logger.log(
                    "message_published",
                    channel=result["channel_id"],
                    message_type=result["message_type"],
                    locale=result["locale"],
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
    if not result["dry_run"]:
        logger = ChangelogLogger(client, manifest, command="messages delete")
        for message_id in result["deleted"]:
            logger.log(
                "message_deleted",
                message_id=message_id,
                channel=result["channel_id"],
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
    manifest, _, client = _api_client(args.manifest)
    users = _split_ids(args.users)
    logger = ChangelogLogger(
        client, manifest, command=f"access {args.access_action}"
    )
    if args.access_action == "grant":
        grant_access(client, channel_id=args.channel_id, user_ids=users)
        for user_id in users:
            logger.log(
                "access_granted", user=user_id, channel=args.channel_id
            )
        print(f"granted VIEW_CHANNEL on channel {args.channel_id} to {', '.join(users)}")
    else:
        revoke_access(client, channel_id=args.channel_id, user_ids=users)
        for user_id in users:
            logger.log(
                "access_revoked", user=user_id, channel=args.channel_id
            )
        print(f"revoked VIEW_CHANNEL on channel {args.channel_id} from {', '.join(users)}")
    return 0


def _handle_roles(args: argparse.Namespace) -> int:
    if args.roles_action not in ("list", "ensure"):
        raise ConfigError("roles requires an action: list or ensure")
    manifest, _, client = _api_client(args.manifest)
    if args.roles_action == "list":
        if args.all_roles:
            roles = list_guild_roles(client, manifest)
            payload = {"guild_id": manifest.guild_id, "roles": roles}
            if args.json_output:
                print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                if not roles:
                    print(f"no roles found in guild {manifest.guild_id}")
                for role in roles:
                    flags = []
                    if role["is_everyone"]:
                        flags.append("@everyone")
                    if role["managed"]:
                        flags.append("managed")
                    flag_suffix = f" [{', '.join(flags)}]" if flags else ""
                    print(
                        f"pos={role['position']} role_id={role['id']} "
                        f"name={role['name']!r} permissions={role['permissions']} "
                        f"color=#{role['color']:06x}{flag_suffix}"
                    )
            return 0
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
    if not args.dry_run:
        persist_manifest_ranks(manifest, result["ranks"])
        if result["created"] or result["updated"]:
            logger = ChangelogLogger(client, manifest, command="roles ensure")
            for entry in result["created"]:
                logger.log("role_created", name=entry["name"])
            for entry in result["updated"]:
                logger.log(
                    "role_updated",
                    name=entry["name"],
                    previous_permissions=entry.get("previous_permissions", "unknown"),
                    permissions=entry.get("permissions", "0"),
                )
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
        if not args.dry_run:
            logger = ChangelogLogger(
                client, manifest, command="visibility apply"
            )
            for result in results:
                if not result["applied"]:
                    continue
                action = (
                    "visibility_restricted"
                    if result["restricted"]
                    else "visibility_unrestricted"
                )
                logger.log(
                    action,
                    name=str(result.get("name") or result["channel_id"]),
                    ranks=", ".join(result["rank_keys"]) or "none",
                )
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


def _persist_guide_channel_if_writable(manifest: Any, channel_id: str) -> bool:
    path = os.fspath(manifest.path)
    if not os.path.isfile(path) or not os.access(path, os.W_OK):
        return False
    parent = os.path.dirname(os.path.abspath(path))
    if not os.access(parent, os.W_OK):
        return False
    return persist_manifest_commands_guide_channel_id(manifest, channel_id)


def _handle_commands(args: argparse.Namespace) -> int:
    if args.commands_action != "sync":
        raise SlashCommandError("commands requires an action: sync")
    manifest, credentials, client = _api_client(args.manifest)
    try:
        synced = sync_guild_commands(
            client,
            manifest,
            credentials=credentials,
            application_id=args.client_id,
        )
        guide = sync_commands_guide(client, manifest)
    except DiscordAPIError as exc:
        raise redact_discord_error(exc, credentials.bot_token) from None
    except (SlashCommandError, ChannelError) as exc:
        message = str(exc)
        if credentials.bot_token:
            message = message.replace(credentials.bot_token, "[REDACTED]")
        raise type(exc)(message) from None
    _persist_guide_channel_if_writable(manifest, guide["channel_id"])
    names = ", ".join(
        f"/{entry.get('name')}" for entry in synced if isinstance(entry, dict)
    ) or "none"
    ChangelogLogger(client, manifest, command="commands sync").log(
        "commands_synced", count=len(synced), names=names
    )
    print(
        f"synced {len(synced)} guild command(s) for guild {manifest.guild_id} "
        f"({manifest.locale}): {names}"
    )
    print(
        f"commands guide forum #{guide['forum']['name']} ({guide['channel_id']}): "
        f"{guide['action']}; threads created={len(guide['created_threads'])}, "
        f"updated={len(guide['updated_threads'])}, "
        f"archived={len(guide['archived_threads'])}"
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
    if skip_command_sync_requested(bool(getattr(args, "skip_command_sync", False))):
        print(
            "skipping startup Slash Command sync "
            "(--skip-command-sync or THEVOID_SKIP_COMMAND_SYNC)"
        )
    else:
        synced = sync_daemon_commands(manifest, credentials, client)
        names = ", ".join(
            f"/{entry.get('name')}" for entry in synced if isinstance(entry, dict)
        ) or "none"
        print(
            f"synced {len(synced)} guild command(s) for guild {manifest.guild_id} "
            f"({manifest.locale}): {names}"
        )
    gateway = GatewayClient(client, credentials.bot_token)
    register_slash_command_handlers(
        gateway, client, manifest, credentials=credentials
    )
    try:
        asyncio.run(_run_daemon(gateway))
    except DiscordAPIError as exc:
        raise redact_discord_error(exc, credentials.bot_token) from None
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

    if args.command == "snapshot":
        return _handle_snapshot(args)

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
        return _handle_doctor(args.manifest, json_output=args.json_output)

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
                avatar_path=args.avatar,
            )
            ChangelogLogger(client, manifest, command="bot-profile --sync").log(
                "bot_profile_updated",
                changes=bot_profile_changes(manifest.locale, profile),
            )
        else:
            if any(
                value is not None
                for value in (
                    args.name,
                    args.username,
                    args.application_name,
                    args.nick,
                    args.avatar,
                )
            ):
                raise ConfigError(
                    "profile target values were provided without --sync; "
                    "use `bot-profile --sync ...` to update Discord"
                )
            profile = get_bot_profile(client, guild_id)
        print(render_bot_profile(profile))
        return 0

    if args.command == "changelog":
        return _handle_changelog(args, _api_client)

    if args.command == "bug-reports":
        return _handle_bug_reports(args, _api_client)

    if args.command == "channel":
        return _handle_channel(args, _api_client)

    if args.command == "messages":
        return _handle_messages(args)

    if args.command == "access":
        return _handle_access(args)

    if args.command == "roles":
        return _handle_roles(args)

    if args.command == "visibility":
        return _handle_visibility(args)

    if args.command == "maintenance":
        return _handle_maintenance(args, _api_client)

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
        ChangelogLogError,
        MaintenanceError,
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
