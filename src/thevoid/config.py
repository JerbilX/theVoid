from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

MANIFEST_FILENAME = ".thevoid.json"
DEFAULT_MIRROR_VISIBILITY = "public"
VALID_MIRROR_VISIBILITIES = ("public", "private")
DEFAULT_LOCALE = "en"
VALID_LOCALES = ("en", "es")
VALID_COMMANDS = ("create", "invite", "profile")
SECRET_KEY_HINTS = ("token", "secret", "password")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SNOWFLAKE_RE = re.compile(r"^\d{1,20}$")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Manifest:
    path: Path
    slug: str
    guild_id: str | None
    client_id: str | None
    owner_id: str | None
    locale: str
    mirror_visibility: str
    mirror_path: Path
    name: str | None = None
    enabled_commands: tuple[str, ...] = ()
    ranks: Mapping[str, str] = field(default_factory=dict)
    changelog_channel_id: str | None = None
    commands_guide_channel_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class Credentials:
    path: Path
    bot_token: str = field(repr=False)
    client_id: str | None = None
    guild_id: str | None = None
    values: dict[str, str] = field(default_factory=dict, repr=False, compare=False)


def config_dir() -> Path:
    override = os.environ.get("THEVOID_CONFIG_DIR")
    if override:
        return Path(override)
    return Path.home() / ".config" / "thevoid"


def credentials_path(slug: str) -> Path:
    return config_dir() / f"{slug}.env"


def resolve_manifest_path(explicit: str | Path | None = None, start: Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env_path = os.environ.get("THEVOID_MANIFEST")
    if env_path:
        return Path(env_path)
    base = Path.cwd() if start is None else Path(start)
    for candidate_dir in (base, *base.parents):
        candidate = candidate_dir / MANIFEST_FILENAME
        if candidate.exists():
            return candidate
    return base / MANIFEST_FILENAME


def _looks_like_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in SECRET_KEY_HINTS)


def _optional_str(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ConfigError(f"manifest field '{key}' must be a string, got {type(value).__name__}")
    text = str(value).strip()
    if not text:
        raise ConfigError(f"manifest field '{key}' must not be empty")
    return text


def _find_secret_keys(value: Any, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(key, str) and _looks_like_secret_key(key):
                found.append(path)
            found.extend(_find_secret_keys(nested, path))
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            found.extend(_find_secret_keys(nested, f"{prefix}[{index}]"))
    return found


def _parse_enabled_commands(raw: dict[str, Any], manifest_path: Path) -> tuple[str, ...]:
    if "enabled_commands" not in raw:
        return ()
    value = raw["enabled_commands"]
    if not isinstance(value, list):
        raise ConfigError(
            f"manifest {manifest_path} field 'enabled_commands' must be a list of strings "
            f"(allowed: {', '.join(VALID_COMMANDS)}), got {type(value).__name__}"
        )
    normalized: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str):
            raise ConfigError(
                f"manifest {manifest_path} field 'enabled_commands[{index}]' must be a string, "
                f"got {type(entry).__name__}"
            )
        command = entry.strip()
        if command not in VALID_COMMANDS:
            raise ConfigError(
                f"manifest {manifest_path} field 'enabled_commands[{index}]' has unknown command "
                f"{entry!r}; allowed: {', '.join(VALID_COMMANDS)}"
            )
        normalized.append(command)
    return tuple(dict.fromkeys(normalized))


# Ref: docs/adr/0005-rank-visibility-guided-messages-and-private-config.md
def _parse_ranks(raw: dict[str, Any], manifest_path: Path) -> dict[str, str]:
    if "ranks" not in raw:
        return {}
    value = raw["ranks"]
    if not isinstance(value, dict):
        raise ConfigError(
            f"manifest {manifest_path} field 'ranks' must be an object mapping rank keys "
            f"to Discord role IDs, got {type(value).__name__}"
        )
    ranks: dict[str, str] = {}
    for key, entry in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ConfigError(
                f"manifest {manifest_path} field 'ranks' keys must be non-empty strings, "
                f"got {key!r}"
            )
        rank_key = key.strip()
        if rank_key in ranks:
            raise ConfigError(
                f"manifest {manifest_path} field 'ranks' has duplicate rank key {rank_key!r}"
            )
        if entry is None:
            ranks[rank_key] = ""
            continue
        if not isinstance(entry, str):
            raise ConfigError(
                f"manifest {manifest_path} field 'ranks[{rank_key!r}]' must be a Discord "
                f"snowflake string or empty, got {type(entry).__name__}"
            )
        role_id = entry.strip()
        if role_id and not _SNOWFLAKE_RE.match(role_id):
            raise ConfigError(
                f"manifest {manifest_path} field 'ranks[{rank_key!r}]' must be a Discord "
                f"snowflake (digits) or empty during provisioning, got {entry!r}"
            )
        ranks[rank_key] = role_id
    return ranks


def _parse_snowflake_field(
    raw: dict[str, Any], key: str, manifest_path: Path
) -> str | None:
    if key not in raw or raw[key] is None:
        return None
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ConfigError(
            f"manifest {manifest_path} field '{key}' must be a Discord snowflake "
            f"string, got {type(value).__name__}"
        )
    text = str(value).strip()
    if not text or not _SNOWFLAKE_RE.match(text):
        raise ConfigError(
            f"manifest {manifest_path} field '{key}' must be a Discord snowflake "
            f"string (digits), got {value!r}"
        )
    return text


def load_manifest(path: str | Path) -> Manifest:
    manifest_path = Path(path)
    if not manifest_path.exists():
        raise ConfigError(
            f"manifest not found: {manifest_path}. Create a public {MANIFEST_FILENAME} "
            "(no secrets) in the server directory."
        )
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"manifest {manifest_path} is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"manifest {manifest_path} could not be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"manifest {manifest_path} must contain a JSON object")

    secret_keys = _find_secret_keys(raw)
    if secret_keys:
        raise ConfigError(
            f"manifest {manifest_path} must not contain secrets; offending fields: "
            f"{', '.join(secret_keys)}. Store secrets in {config_dir()}/<slug>.env (0600)."
        )

    slug_value = raw.get("slug", raw.get("server_slug"))
    if not isinstance(slug_value, str) or not _SLUG_RE.match(slug_value):
        raise ConfigError(
            f"manifest {manifest_path} field 'slug' must match {_SLUG_RE.pattern!r}, "
            f"got {slug_value!r}"
        )

    locale_value = raw.get("locale", DEFAULT_LOCALE)
    if not isinstance(locale_value, str) or locale_value not in VALID_LOCALES:
        raise ConfigError(
            f"manifest {manifest_path} field 'locale' must be one of "
            f"{VALID_LOCALES}, got {locale_value!r}"
        )

    visibility_value = raw.get("mirror_visibility", DEFAULT_MIRROR_VISIBILITY)
    if not isinstance(visibility_value, str) or visibility_value not in VALID_MIRROR_VISIBILITIES:
        raise ConfigError(
            f"manifest {manifest_path} field 'mirror_visibility' must be one of "
            f"{VALID_MIRROR_VISIBILITIES}, got {visibility_value!r}"
        )

    mirror_path_value = raw.get("mirror_path")
    if mirror_path_value is None:
        mirror_path = manifest_path.parent / f"rp-mirror--{slug_value}"
    elif isinstance(mirror_path_value, str) and mirror_path_value.strip():
        candidate = Path(mirror_path_value)
        mirror_path = candidate if candidate.is_absolute() else manifest_path.parent / candidate
    else:
        raise ConfigError(
            f"manifest {manifest_path} field 'mirror_path' must be a non-empty string"
        )

    name_value = raw.get("name")
    if name_value is not None and not isinstance(name_value, str):
        raise ConfigError(f"manifest {manifest_path} field 'name' must be a string")

    enabled_commands = _parse_enabled_commands(raw, manifest_path)
    ranks = _parse_ranks(raw, manifest_path)
    changelog_channel_id = _parse_snowflake_field(
        raw, "changelog_channel_id", manifest_path
    )
    commands_guide_channel_id = _parse_snowflake_field(
        raw, "commands_guide_channel_id", manifest_path
    )

    return Manifest(
        path=manifest_path,
        slug=slug_value,
        guild_id=_optional_str(raw, "guild_id"),
        client_id=_optional_str(raw, "client_id"),
        owner_id=_optional_str(raw, "owner_id"),
        locale=locale_value,
        mirror_visibility=visibility_value,
        mirror_path=mirror_path,
        name=name_value,
        enabled_commands=enabled_commands,
        ranks=ranks,
        changelog_channel_id=changelog_channel_id,
        commands_guide_channel_id=commands_guide_channel_id,
        raw=raw,
    )


def _parse_env_file(path: Path) -> dict[str, str]:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"credential file {path} could not be read: {exc}") from exc
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            raise ConfigError(
                f"credential file {path} line {line_number} is malformed; expected KEY=VALUE"
            )
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not _ENV_KEY_RE.match(key):
            raise ConfigError(
                f"credential file {path} line {line_number} has an invalid key name"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in values:
            raise ConfigError(
                f"credential file {path} defines key '{key}' more than once"
            )
        values[key] = value
    return values


def _check_credentials_mode(path: Path) -> int:
    if not path.exists():
        raise ConfigError(
            f"credential file not found: {path}. Create it with mode 0600 containing "
            "DISCORD_BOT_TOKEN (see docs/DISCORD_BOT_SETUP.md §1 Application Basics)."
        )
    try:
        info = path.stat()
    except OSError as exc:
        raise ConfigError(f"credential file {path} could not be inspected: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"credential file {path} must be a regular file")
    mode = stat.S_IMODE(info.st_mode)
    if mode != 0o600:
        raise ConfigError(
            f"credential file {path} has mode {mode:04o}; expected 0600 strictly. "
            f"Run: chmod 600 {path}"
        )
    return mode


def load_credentials(path: str | Path) -> Credentials:
    credential_path = Path(path)
    _check_credentials_mode(credential_path)
    values = _parse_env_file(credential_path)
    bot_token = values.get("DISCORD_BOT_TOKEN", "").strip()
    if not bot_token:
        raise ConfigError(
            f"credential file {credential_path} is missing DISCORD_BOT_TOKEN "
            "(see docs/DISCORD_BOT_SETUP.md §1 Application Basics)."
        )
    client_id = values.get("DISCORD_CLIENT_ID") or values.get("DISCORD_APPLICATION_ID")
    guild_id = values.get("DISCORD_GUILD_ID")
    return Credentials(
        path=credential_path,
        bot_token=bot_token,
        client_id=client_id.strip() if isinstance(client_id, str) and client_id.strip() else None,
        guild_id=guild_id.strip() if isinstance(guild_id, str) and guild_id.strip() else None,
        values=values,
    )


def inspect_credentials(path: str | Path) -> dict[str, Any]:
    credential_path = Path(path)
    info: dict[str, Any] = {
        "path": str(credential_path),
        "present": credential_path.exists(),
        "valid": False,
        "mode": None,
        "mode_ok": False,
        "has_bot_token": False,
        "has_client_id": False,
        "error": None,
    }
    if not info["present"]:
        info["error"] = (
            f"credential file not found: {credential_path}; create it with mode 0600 "
            "(docs/DISCORD_BOT_SETUP.md §1 Application Basics)"
        )
        return info

    try:
        file_info = credential_path.stat()
        mode = stat.S_IMODE(file_info.st_mode)
        info["mode"] = f"{mode:04o}"
        info["mode_ok"] = stat.S_ISREG(file_info.st_mode) and mode == 0o600
    except OSError as exc:
        info["error"] = f"credential file {credential_path} could not be inspected: {exc}"
        return info

    try:
        values = _parse_env_file(credential_path)
        info["has_bot_token"] = bool(values.get("DISCORD_BOT_TOKEN", "").strip())
        info["has_client_id"] = bool(
            values.get("DISCORD_CLIENT_ID", "").strip()
            or values.get("DISCORD_APPLICATION_ID", "").strip()
        )
    except ConfigError as exc:
        info["error"] = str(exc)
        return info

    try:
        _check_credentials_mode(credential_path)
        if not info["has_bot_token"]:
            raise ConfigError(
                f"credential file {credential_path} is missing DISCORD_BOT_TOKEN "
                "(see docs/DISCORD_BOT_SETUP.md §1 Application Basics)."
            )
    except ConfigError as exc:
        info["error"] = str(exc)
        return info

    info["valid"] = True
    return info


def _load_raw_manifest_for_update(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.exists():
        raise ConfigError(f"manifest not found: {manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"manifest {manifest_path} is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"manifest {manifest_path} could not be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"manifest {manifest_path} must contain a JSON object")
    secret_keys = _find_secret_keys(raw)
    if secret_keys:
        raise ConfigError(
            f"manifest {manifest_path} must not contain secrets; offending fields: "
            f"{', '.join(secret_keys)}. Store secrets in {config_dir()}/<slug>.env (0600)."
        )
    return raw


def _write_manifest_raw(manifest_path: Path, raw: dict[str, Any]) -> None:
    serialized = json.dumps(raw, indent=2, ensure_ascii=False) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=manifest_path.parent,
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, manifest_path)
        tmp_path = None
    except OSError as exc:
        raise ConfigError(f"manifest {manifest_path} could not be updated: {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def persist_manifest_ranks(
    manifest: Manifest, resolved_ranks: Mapping[str, str | None]
) -> bool:
    manifest_path = Path(manifest.path)
    raw = _load_raw_manifest_for_update(manifest_path)
    existing_ranks = raw.get("ranks")
    if existing_ranks is None:
        updated_ranks: dict[str, str] = {}
    elif isinstance(existing_ranks, dict):
        updated_ranks = dict(existing_ranks)
    else:
        raise ConfigError(
            f"manifest {manifest_path} field 'ranks' must be an object mapping rank keys "
            f"to Discord role IDs, got {type(existing_ranks).__name__}"
        )
    changed = False
    for key, role_id in resolved_ranks.items():
        if role_id is None:
            continue
        role_text = str(role_id).strip()
        if not role_text:
            continue
        if not _SNOWFLAKE_RE.match(role_text):
            raise ConfigError(
                f"resolved role ID for rank {key!r} must be a Discord snowflake, "
                f"got {role_id!r}"
            )
        if updated_ranks.get(key) != role_text:
            updated_ranks[key] = role_text
            changed = True
    if not changed:
        return False
    raw["ranks"] = updated_ranks
    _write_manifest_raw(manifest_path, raw)
    return True


def persist_manifest_changelog_channel_id(
    manifest: Manifest, channel_id: str | None
) -> bool:
    manifest_path = Path(manifest.path)
    if channel_id is None:
        raise ConfigError("changelog channel id must be a Discord snowflake string")
    channel_text = str(channel_id).strip()
    if not channel_text or not _SNOWFLAKE_RE.match(channel_text):
        raise ConfigError(
            f"changelog channel id must be a Discord snowflake string (digits), "
            f"got {channel_id!r}"
        )
    raw = _load_raw_manifest_for_update(manifest_path)
    if raw.get("changelog_channel_id") == channel_text:
        return False
    raw["changelog_channel_id"] = channel_text
    _write_manifest_raw(manifest_path, raw)
    return True


def persist_manifest_commands_guide_channel_id(
    manifest: Manifest, channel_id: str | None
) -> bool:
    manifest_path = Path(manifest.path)
    if channel_id is None:
        raise ConfigError("commands guide channel id must be a Discord snowflake string")
    channel_text = str(channel_id).strip()
    if not channel_text or not _SNOWFLAKE_RE.match(channel_text):
        raise ConfigError(
            f"commands guide channel id must be a Discord snowflake string (digits), "
            f"got {channel_id!r}"
        )
    raw = _load_raw_manifest_for_update(manifest_path)
    if raw.get("commands_guide_channel_id") == channel_text:
        return False
    raw["commands_guide_channel_id"] = channel_text
    _write_manifest_raw(manifest_path, raw)
    return True


def inspect_mirror(path: Path, visibility: str) -> dict[str, Any]:
    return {
        "path": str(path),
        "present": path.is_dir(),
        "is_git_repo": (path / ".git").exists(),
        "visibility": visibility,
    }
