from __future__ import annotations

import argparse
import json
from typing import Any, Callable, Sequence

from thevoid.channels import (
    copy_channel_messages,
    create_managed_channel,
    delete_managed_channel,
    mark_managed_channel,
    move_managed_channel,
    normalize_mark,
    rename_managed_channel,
    set_channel_read_only,
)
from thevoid.commands import require_guild_id
from thevoid.config import ConfigError


def _split_ids(values: Sequence[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        for part in str(value).split(","):
            stripped = part.strip()
            if stripped:
                result.append(stripped)
    return result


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
        print(f"created channel: {channel_id} ({created.get('name') if isinstance(created, dict) else ''})")
        return 0
    if args.channel_action == "mark":
        manifest, _, client = api_client(args.manifest)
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
        manifest, _, client = api_client(args.manifest)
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
