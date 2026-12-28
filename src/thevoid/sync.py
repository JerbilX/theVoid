from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from thevoid.channels import TAG_OOC, parse_topic_mark
from thevoid.config import ConfigError, Manifest

# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

MIRROR_COMMIT_MESSAGE = "chore(mirror): sync [IC] content"
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class SyncError(Exception):
    pass


@dataclass(frozen=True)
class SyncResult:
    channels_scanned: int
    channels_synced: int
    messages_written: int
    lines_written: int
    cursors_path: Path
    mirror_path: Path

    def render(self) -> str:
        return "\n".join(
            [
                f"channels_scanned: {self.channels_scanned}",
                f"channels_synced: {self.channels_synced}",
                f"messages_written: {self.messages_written}",
                f"lines_written: {self.lines_written}",
                f"cursors: {self.cursors_path}",
                f"mirror: {self.mirror_path}",
            ]
        )


def state_dir() -> Path:
    override = os.environ.get("THEVOID_STATE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "state" / "thevoid"


def cursor_path(slug: str) -> Path:
    return state_dir() / f"{slug}.cursors.json"


def load_cursors(slug: str) -> dict[str, str]:
    path = cursor_path(slug)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SyncError(f"could not read cursor state {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SyncError(f"cursor state {path} must contain a JSON object")
    cursors: dict[str, str] = {}
    for channel_id, value in raw.items():
        if isinstance(value, str) and value.strip():
            cursors[str(channel_id)] = value.strip()
        elif isinstance(value, dict) and isinstance(value.get("last_message_id"), str):
            cursors[str(channel_id)] = value["last_message_id"].strip()
        else:
            raise SyncError(f"cursor state {path} has an invalid entry for channel {channel_id!r}")
    return cursors


def save_cursors(slug: str, cursors: dict[str, str]) -> Path:
    path = cursor_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cursors, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def filter_ic_lines(content: str) -> list[str]:
    kept: list[str] = []
    for line in str(content or "").splitlines():
        if line.lstrip().startswith(TAG_OOC):
            continue
        kept.append(line)
    return kept


def _message_sort_key(message: dict[str, Any]) -> tuple[int, str]:
    raw_id = str(message.get("id", ""))
    try:
        return int(raw_id), raw_id
    except ValueError:
        return 0, raw_id


MESSAGES_PAGE_LIMIT = 100


def _fetch_messages(client: Any, channel_id: str, after: str | None) -> list[dict[str, Any]]:
    # Discord returns messages newest-first even with `after`; paginate using the
    # highest snowflake in each page and deduplicate overlaps before sorting.
    collected: dict[str, dict[str, Any]] = {}
    cursor = after if after else "0"
    while True:
        page = client.get_messages(channel_id, after=cursor)
        if page is None:
            page = []
        if not isinstance(page, list):
            raise SyncError(
                f"GET /channels/{channel_id}/messages returned a non-list response"
            )
        page_items = [item for item in page if isinstance(item, dict)]
        for item in page_items:
            message_id = str(item.get("id", "")).strip()
            if not message_id:
                raise SyncError(
                    f"GET /channels/{channel_id}/messages returned a message without id"
                )
            collected[message_id] = item
        if len(page_items) < MESSAGES_PAGE_LIMIT:
            break
        highest = str(max(page_items, key=_message_sort_key).get("id", "")).strip()
        if not highest or highest == cursor:
            raise SyncError(f"message pagination did not advance for channel {channel_id}")
        cursor = highest
    return sorted(collected.values(), key=_message_sort_key)


def _message_block(message: dict[str, Any], content: str) -> str:
    author = message.get("author") if isinstance(message.get("author"), dict) else {}
    username = author.get("username") or author.get("global_name") or author.get("id") or "unknown"
    timestamp = message.get("timestamp") or ""
    header = f"### {timestamp} — {username}".strip()
    return f"{header}\n{content}"


def _channel_document_path(manifest: Manifest, channel_id: str) -> Path:
    safe_id = _SLUG_RE.sub("-", str(channel_id)).strip("-") or "channel"
    return manifest.mirror_path / "channels" / f"{safe_id}.md"


def _write_channel_messages(
    manifest: Manifest,
    channel: dict[str, Any],
    channel_id: str,
    blocks: list[str],
) -> None:
    target = _channel_document_path(manifest, channel_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        name = str(channel.get("name") or channel_id)
        target.write_text(
            f"# [IC] {name}\n\nChannel ID: `{channel_id}`\n",
            encoding="utf-8",
        )
    with target.open("a", encoding="utf-8") as handle:
        for block in blocks:
            handle.write(f"\n{block}\n")
        handle.flush()


def run_sync(manifest: Manifest, client: Any) -> SyncResult:
    if not manifest.guild_id:
        raise ConfigError(
            f"manifest {manifest.path} is missing 'guild_id'; set it in .thevoid.json before syncing"
        )
    channels = client.get_guild_channels(manifest.guild_id)
    if not isinstance(channels, list):
        raise SyncError("GET /guilds/{guild_id}/channels returned a non-list response")

    cursors = load_cursors(manifest.slug)
    cursors_file: Path | None = None
    scanned = 0
    synced = 0
    messages_written = 0
    lines_written = 0

    for channel in channels:
        if not isinstance(channel, dict):
            continue
        channel_id = str(channel.get("id", "")).strip()
        if not channel_id:
            raise SyncError(f"guild channel entry has no id: {channel!r}")
        if manifest.changelog_channel_id and channel_id == str(
            manifest.changelog_channel_id
        ):
            # ADR-0002: the private #changelog channel is never mirrored.
            continue
        try:
            channel_type = int(channel.get("type", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise SyncError(f"channel {channel_id} has invalid type {channel.get('type')!r}") from exc
        if channel_type != 0:
            continue
        mark = parse_topic_mark(channel.get("topic"))
        if mark != "ic":
            # ADR-0002: [OOC] (and unmarked) channels are never fetched.
            continue
        scanned += 1

        after = cursors.get(channel_id)
        messages = _fetch_messages(client, channel_id, after)
        if not messages:
            continue

        blocks: list[str] = []
        channel_lines = 0
        for message in messages:
            kept_lines = filter_ic_lines(message.get("content", ""))
            if not any(line.strip() for line in kept_lines):
                continue
            blocks.append(_message_block(message, "\n".join(kept_lines)))
            channel_lines += len(kept_lines)

        last_id = str(messages[-1].get("id", "")).strip()
        if blocks:
            _write_channel_messages(manifest, channel, channel_id, blocks)
            synced += 1
            messages_written += len(blocks)
            lines_written += channel_lines
        if last_id and last_id != cursors.get(channel_id):
            cursors[channel_id] = last_id
            # Persist per channel right after writing so a later failure cannot
            # re-append the already-mirrored channel on retry.
            cursors_file = save_cursors(manifest.slug, cursors)

    if cursors_file is None:
        cursors_file = save_cursors(manifest.slug, cursors)
    return SyncResult(
        channels_scanned=scanned,
        channels_synced=synced,
        messages_written=messages_written,
        lines_written=lines_written,
        cursors_path=cursors_file,
        mirror_path=manifest.mirror_path,
    )


def _run_git(mirror_path: Path, *args: str, runner: Any = None) -> subprocess.CompletedProcess:
    command = ["git", "-C", str(mirror_path), *args]
    if runner is not None:
        result = runner(command)
    else:
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise SyncError("git CLI not found; install git before running mirror-sync") from exc
    if getattr(result, "returncode", 1) != 0:
        detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        raise SyncError(f"git {' '.join(args)} failed in {mirror_path}: {detail}")
    return result


def mirror_sync(manifest: Manifest, *, runner: Any = None) -> dict[str, Any]:
    mirror_path = manifest.mirror_path
    if not mirror_path.is_dir():
        raise SyncError(
            f"mirror repository not found: {mirror_path}. Run `theVoid init` or pass --skip-mirror "
            "only for local testing."
        )
    if not (mirror_path / ".git").exists():
        raise SyncError(f"mirror directory {mirror_path} is not a git repository")

    status = _run_git(mirror_path, "status", "--porcelain", runner=runner)
    if not (status.stdout or "").strip():
        return {"changed": False, "committed": False, "pushed": False, "path": str(mirror_path)}

    _run_git(mirror_path, "add", "-A", runner=runner)
    _run_git(
        mirror_path,
        "-c",
        "user.name=theVoid",
        "-c",
        "user.email=thevoid@localhost",
        "commit",
        "-m",
        MIRROR_COMMIT_MESSAGE,
        runner=runner,
    )
    _run_git(mirror_path, "push", "origin", "main", runner=runner)
    return {"changed": True, "committed": True, "pushed": True, "path": str(mirror_path)}
