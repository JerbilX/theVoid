from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from thevoid.commands import (
    get_bot_profile,
    invite_url_command,
    render_bot_profile,
    require_guild_id,
)
from thevoid.config import (
    ConfigError,
    DEFAULT_MIRROR_VISIBILITY,
    Manifest,
    _parse_env_file,
    credentials_path,
    load_credentials,
    load_manifest,
)
from thevoid.discord_client import DiscordClient
from thevoid.doctor import DOCS_SETUP, format_report, run_doctor

# Ref: docs/adr/0003-skill-cli-self-bootstrap.md
# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md

_MANIFEST_FIELDS = (
    "slug",
    "name",
    "guild_id",
    "client_id",
    "owner_id",
    "locale",
    "mirror_visibility",
    "mirror_path",
)


@dataclass(frozen=True)
class InitResult:
    ok: bool
    output: str


def _run_checked(command: list[str], *, runner: Any = None) -> subprocess.CompletedProcess:
    if runner is not None:
        result = runner(command)
    else:
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise ConfigError(
                f"required CLI not found: {command[0]}. Install it or pass --skip-mirror."
            ) from exc
    if getattr(result, "returncode", 1) != 0:
        detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        raise ConfigError(f"command failed ({' '.join(command)}): {detail}")
    return result


def write_manifest(
    manifest_path: Path,
    updates: dict[str, Any] | None = None,
) -> Manifest:
    payload: dict[str, Any] = {}
    if manifest_path.exists():
        payload.update(load_manifest(manifest_path).raw)
    for key, value in (updates or {}).items():
        if key not in _MANIFEST_FIELDS:
            continue
        if value is None:
            continue
        payload[key] = value
    if not payload.get("slug"):
        raise ConfigError(
            "init requires a server slug: pass --slug <slug> or provide an existing .thevoid.json"
        )
    if not payload.get("mirror_visibility"):
        payload["mirror_visibility"] = DEFAULT_MIRROR_VISIBILITY
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return load_manifest(manifest_path)


def _write_private_env(target: Path, content: str) -> None:
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(target, 0o600)


def ensure_credentials(slug: str, migrate_env: str | Path | None = None) -> Path:
    target = credentials_path(slug)
    target.parent.mkdir(parents=True, exist_ok=True)
    if migrate_env is not None:
        source = Path(migrate_env)
        if not source.is_file():
            raise ConfigError(f"legacy env file not found: {source}")
        values = _parse_env_file(source)
        if not values.get("DISCORD_BOT_TOKEN", "").strip():
            raise ConfigError(
                f"legacy env file {source} is missing DISCORD_BOT_TOKEN; cannot migrate"
            )
        # ADR-0003: migrate without ever echoing secret values.
        _write_private_env(target, source.read_text(encoding="utf-8"))
        return target
    if not target.exists():
        raise ConfigError(
            f"credential file not found: {target}. Pass --migrate-env <path> to migrate a "
            "legacy .env or create it with mode 0600 containing DISCORD_BOT_TOKEN "
            "(see docs/DISCORD_BOT_SETUP.md §1 Application Basics)."
        )
    os.chmod(target, 0o600)
    return target


def ensure_mirror(
    manifest: Manifest,
    *,
    skip_mirror: bool = False,
    runner: Any = None,
) -> dict[str, Any]:
    mirror_path = manifest.mirror_path
    if skip_mirror:
        return {
            "path": str(mirror_path),
            "action": "skipped",
            "visibility": manifest.mirror_visibility,
        }
    if (mirror_path / ".git").exists():
        try:
            _run_checked(
                ["git", "-C", str(mirror_path), "remote", "get-url", "origin"],
                runner=runner,
            )
        except ConfigError as exc:
            raise ConfigError(
                f"mirror repository {mirror_path} has no 'origin' remote; add it with "
                f"`git -C {mirror_path} remote add origin <url>` and rerun init"
            ) from exc
        return {
            "path": str(mirror_path),
            "action": "existing",
            "visibility": manifest.mirror_visibility,
        }
    if mirror_path.exists() and any(mirror_path.iterdir()):
        raise ConfigError(
            f"mirror directory {mirror_path} exists but is not a git repository; "
            "remove it or pass --skip-mirror"
        )
    mirror_path.mkdir(parents=True, exist_ok=True)
    _run_checked(["git", "-C", str(mirror_path), "init", "-b", "main"], runner=runner)
    readme = mirror_path / "README.md"
    readme.write_text(
        f"# rp-mirror--{manifest.slug}\n\n"
        "[IC] roleplay mirror generated by theVoid (ADR-0002). "
        "Lines and channels marked [OOC] are never stored here.\n",
        encoding="utf-8",
    )
    _run_checked(["git", "-C", str(mirror_path), "add", "README.md"], runner=runner)
    _run_checked(
        [
            "git",
            "-C",
            str(mirror_path),
            "-c",
            "user.name=theVoid",
            "-c",
            "user.email=thevoid@localhost",
            "commit",
            "-m",
            "chore: initialize [IC] mirror",
        ],
        runner=runner,
    )
    visibility_flag = "--private" if manifest.mirror_visibility == "private" else "--public"
    _run_checked(
        [
            "gh",
            "repo",
            "create",
            f"rp-mirror--{manifest.slug}",
            visibility_flag,
            "--source",
            str(mirror_path),
            "--remote",
            "origin",
            "--push",
        ],
        runner=runner,
    )
    return {
        "path": str(mirror_path),
        "action": "created",
        "visibility": manifest.mirror_visibility,
    }


def initialize(
    manifest_path: Path,
    *,
    updates: dict[str, Any] | None = None,
    migrate_env: str | Path | None = None,
    skip_mirror: bool = False,
    client_factory: Callable[[str], Any] | None = None,
    runner: Any = None,
) -> InitResult:
    manifest = write_manifest(manifest_path, updates)
    cred_path = ensure_credentials(manifest.slug, migrate_env)
    mirror_info = ensure_mirror(manifest, skip_mirror=skip_mirror, runner=runner)
    credentials = load_credentials(cred_path)
    factory = client_factory if client_factory is not None else DiscordClient
    client = factory(credentials.bot_token)

    lines = [
        f"manifest: {manifest.path}",
        f"credentials: {cred_path} (mode 0600)",
        f"mirror: {manifest.mirror_path} ({mirror_info['action']}, "
        f"visibility={manifest.mirror_visibility})",
    ]

    report = run_doctor(manifest, credentials, client)
    if not report.ok:
        lines.append(format_report(report))
        try:
            url = invite_url_command(manifest=manifest)
        except ConfigError as exc:
            lines.append(f"invite-url: unavailable ({exc})")
        else:
            lines.append(f"invite-url: {url}")
        remediations: list[str] = []
        for check in report.checks:
            if not check.passed and check.remediation and check.remediation not in remediations:
                remediations.append(check.remediation)
        if remediations:
            lines.append(f"manual setup required: {'; '.join(remediations)}")
        lines.append(f"docs: {DOCS_SETUP}")
        lines.append("bootstrap: FAILED (complete manual setup before certifying)")
        return InitResult(ok=False, output="\n".join(lines))

    lines.append(format_report(report))
    guild_id = require_guild_id(manifest)
    profile = get_bot_profile(client, guild_id)
    lines.append(render_bot_profile(profile))
    lines.append("bootstrap: OK")
    return InitResult(ok=True, output="\n".join(lines))
