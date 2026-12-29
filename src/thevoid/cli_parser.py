from __future__ import annotations

import argparse
from typing import Any


def register_subparsers(subparsers: Any) -> None:
    status_parser = subparsers.add_parser("status", help="report manifest, credentials and mirror status")
    status_parser.add_argument("--json", action="store_true", dest="json_output")

    snapshot_parser = subparsers.add_parser(
        "snapshot", help="export a read-only structural snapshot (guild, roles, channels)"
    )
    snapshot_parser.add_argument("--output", default=None, help="write snapshot JSON to this file path")
    snapshot_parser.add_argument("--json", action="store_true", dest="json_output")

    invite_parser = subparsers.add_parser("invite-url", help="print the Least-Privilege OAuth2 invite URL")
    invite_parser.add_argument("--sync-install-params", action="store_true")
    invite_parser.add_argument("--client-id", default=None)

    doctor_parser = subparsers.add_parser(
        "doctor", help="audit Developer Portal, permissions, hierarchy and 0600 credentials"
    )
    doctor_parser.add_argument("--json", action="store_true", dest="json_output")

    profile_parser = subparsers.add_parser(
        "bot-profile",
        help="query or synchronize username, application name, guild nick and avatar",
    )
    profile_parser.add_argument("--sync", action="store_true")
    profile_parser.add_argument("--name", default=None)
    profile_parser.add_argument("--username", default=None)
    profile_parser.add_argument("--application-name", default=None)
    profile_parser.add_argument("--nick", default=None)
    profile_parser.add_argument("--avatar", default=None)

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

    channel_migrate_forum = channel_sub.add_parser(
        "migrate-forum",
        help="migrate a text channel to a Guild Forum with tags, threads and archive",
    )
    channel_migrate_forum.add_argument(
        "--source",
        "--source-channel",
        "--channel",
        "--channel-id",
        dest="source_channel_id",
        required=True,
    )
    channel_migrate_forum.add_argument(
        "--target", "--target-channel", dest="target_channel_id", default=None
    )
    channel_migrate_forum.add_argument("--name", default=None)
    channel_migrate_forum.add_argument(
        "--category", "--category-id", dest="category", default=None
    )
    channel_migrate_forum.add_argument("--mark", "--kind", dest="mark", default=None)
    channel_migrate_forum.add_argument("--layout", default="1")
    channel_migrate_forum.add_argument("--sort", default="1")
    channel_migrate_forum.add_argument(
        "--admin-role", dest="admin_role", default=None
    )
    channel_migrate_forum.add_argument("--dry-run", action="store_true")
    channel_migrate_forum.add_argument("--json", action="store_true", dest="json_output")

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
    roles_list.add_argument(
        "--all",
        action="store_true",
        dest="all_roles",
        help="list all guild roles sorted by descending position",
    )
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

    maintenance_parser = subparsers.add_parser(
        "maintenance", help="enable or disable reversible read-only maintenance mode"
    )
    maintenance_sub = maintenance_parser.add_subparsers(dest="maintenance_action")
    for action, help_text in (
        (
            "on",
            "snapshot permission overwrites, make the server read-only and announce it",
        ),
        ("off", "restore the saved permission overwrites and announce the end"),
    ):
        action_parser = maintenance_sub.add_parser(action, help=help_text)
        action_parser.add_argument("--dry-run", action="store_true")
        action_parser.add_argument("--json", action="store_true", dest="json_output")
        action_parser.add_argument("--status-channel", default=None)
        action_parser.add_argument("--reason", default=None)
        action_parser.add_argument("--state-dir", default=None)
        if action == "on":
            action_parser.add_argument(
                "--admin-role",
                dest="admin_role",
                default=None,
                help="Admin role ID excluded from maintenance denies",
            )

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

    changelog_parser = subparsers.add_parser(
        "changelog", help="manage the private #changelog channel"
    )
    changelog_sub = changelog_parser.add_subparsers(dest="changelog_action")
    changelog_ensure = changelog_sub.add_parser(
        "ensure", help="create or normalize the private [OOC] #changelog channel"
    )
    changelog_ensure.add_argument("--json", action="store_true", dest="json_output")

    bug_reports_parser = subparsers.add_parser(
        "bug-reports", help="manage the always-writable #bug-reports channel"
    )
    bug_reports_sub = bug_reports_parser.add_subparsers(dest="bug_reports_action")
    bug_reports_ensure = bug_reports_sub.add_parser(
        "ensure",
        help="create or normalize the top-level always-writable [OOC] #bug-reports channel",
    )
    bug_reports_ensure.add_argument("--dry-run", action="store_true")
    bug_reports_ensure.add_argument("--json", action="store_true", dest="json_output")

    subparsers.add_parser("sync", help="extract [IC] messages (never fetching [OOC] channels)")

    commands_parser = subparsers.add_parser(
        "commands", help="synchronize guild-scoped Slash Commands"
    )
    commands_sub = commands_parser.add_subparsers(dest="commands_action")
    commands_sync = commands_sub.add_parser(
        "sync", help="bulk overwrite guild Slash Commands for the manifest locale"
    )
    commands_sync.add_argument("--client-id", default=None)

    daemon_parser = subparsers.add_parser(
        "daemon",
        help="run the optional Discord Gateway v10 daemon (requires theVoid[daemon])",
    )
    daemon_parser.add_argument(
        "--skip-command-sync",
        action="store_true",
        dest="skip_command_sync",
        help=(
            "skip the one-time startup Slash Command sync for debugging "
            "(also available via THEVOID_SKIP_COMMAND_SYNC=1)"
        ),
    )

    subparsers.add_parser(
        "mirror-sync", help="commit and push new [IC] mirror changes to main"
    )
