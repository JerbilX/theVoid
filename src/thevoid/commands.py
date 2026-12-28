from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from thevoid.config import (
    ConfigError,
    Credentials,
    Manifest,
    credentials_path,
    inspect_credentials,
    inspect_mirror,
    load_credentials,
    load_manifest,
    resolve_manifest_path,
)
from thevoid.discord_client import DiscordClient
from thevoid.permissions import DEFAULT_SCOPES, LEAST_PRIVILEGE

INVITE_ENDPOINT = "https://discord.com/api/oauth2/authorize"
_AVATAR_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_MAX_AVATAR_BYTES = 10 * 1024 * 1024


def _load_avatar_data_uri(avatar_path: str) -> str:
    raw_path = avatar_path.strip()
    if not raw_path:
        raise ConfigError("avatar path must be a non-empty string")
    path = Path(raw_path).expanduser()
    if not path.exists():
        raise ConfigError(f"avatar file not found: {path}")
    if not path.is_file():
        raise ConfigError(f"avatar path is not a regular file: {path}")
    suffix = path.suffix.lower()
    mime = _AVATAR_MIME_TYPES.get(suffix)
    if mime is None:
        supported = ", ".join(sorted(_AVATAR_MIME_TYPES))
        raise ConfigError(
            f"unsupported avatar format {suffix or '(none)'!r} for {path}; "
            f"expected one of: {supported}"
        )
    file_size = path.stat().st_size
    if file_size == 0:
        raise ConfigError(f"avatar file is empty: {path}")
    if file_size > _MAX_AVATAR_BYTES:
        raise ConfigError(
            f"avatar file {path} exceeds maximum size of "
            f"{_MAX_AVATAR_BYTES} bytes (got {file_size} bytes)"
        )
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def optional_manifest(explicit: str | Path | None = None) -> Manifest | None:
    path = resolve_manifest_path(explicit)
    if explicit and not path.exists():
        raise ConfigError(f"manifest not found: {path}")
    if not path.exists():
        return None
    return load_manifest(path)


def require_manifest(explicit: str | Path | None = None) -> Manifest:
    path = resolve_manifest_path(explicit)
    if not path.exists():
        raise ConfigError(
            f"manifest not found: {path}. Create {'.thevoid.json'} in the server directory "
            "or pass --manifest."
        )
    return load_manifest(path)


def require_credentials(manifest: Manifest) -> Credentials:
    return load_credentials(credentials_path(manifest.slug))


def require_guild_id(manifest: Manifest) -> str:
    guild_id = manifest.guild_id
    if not guild_id:
        raise ConfigError(
            f"manifest {manifest.path} is missing 'guild_id'; set the guild snowflake in .thevoid.json"
        )
    return guild_id


def build_status(explicit_manifest: str | Path | None = None) -> dict[str, Any]:
    manifest_path = resolve_manifest_path(explicit_manifest)
    manifest_info: dict[str, Any] = {
        "path": str(manifest_path),
        "present": manifest_path.exists(),
        "valid": False,
        "error": None,
        "slug": None,
        "name": None,
        "guild_id": None,
        "client_id": None,
        "owner_id": None,
        "locale": None,
        "mirror_visibility": None,
    }
    manifest: Manifest | None = None
    if manifest_info["present"]:
        try:
            manifest = load_manifest(manifest_path)
        except ConfigError as exc:
            manifest_info["error"] = str(exc)
        else:
            manifest_info.update(
                {
                    "valid": True,
                    "slug": manifest.slug,
                    "name": manifest.name,
                    "guild_id": manifest.guild_id,
                    "client_id": manifest.client_id,
                    "owner_id": manifest.owner_id,
                    "locale": manifest.locale,
                    "mirror_visibility": manifest.mirror_visibility,
                }
            )
    else:
        manifest_info["error"] = f"manifest not found: {manifest_path}"

    credentials_info: dict[str, Any]
    mirror_info: dict[str, Any]
    if manifest is None:
        credentials_info = {
            "path": None,
            "present": False,
            "valid": False,
            "mode": None,
            "mode_ok": False,
            "has_bot_token": False,
            "has_client_id": False,
            "error": "manifest missing or invalid; cannot resolve <slug>.env",
        }
        mirror_info = {
            "path": None,
            "present": False,
            "is_git_repo": False,
            "visibility": None,
        }
    else:
        credentials_info = inspect_credentials(credentials_path(manifest.slug))
        mirror_info = inspect_mirror(manifest.mirror_path, manifest.mirror_visibility)

    return {
        "manifest": manifest_info,
        "credentials": credentials_info,
        "mirror": mirror_info,
        "ready": bool(manifest_info["valid"] and credentials_info["valid"]),
    }


def render_status(status: dict[str, Any]) -> str:
    manifest = status["manifest"]
    credentials = status["credentials"]
    mirror = status["mirror"]
    lines = [
        f"manifest: {manifest['path']} present={manifest['present']} valid={manifest['valid']}",
    ]
    if manifest.get("error"):
        lines.append(f"  error: {manifest['error']}")
    if manifest["valid"]:
        lines.append(f"  slug: {manifest['slug']}")
        lines.append(f"  guild_id: {manifest['guild_id']}")
        lines.append(f"  locale: {manifest['locale']}")
        lines.append(f"  mirror_visibility: {manifest['mirror_visibility']}")
    if credentials.get("path"):
        lines.append(
            f"credentials: {credentials['path']} present={credentials['present']} "
            f"valid={credentials['valid']} mode={credentials['mode']} "
            f"mode_ok={credentials['mode_ok']}"
        )
        lines.append(
            f"  has_bot_token={credentials['has_bot_token']} "
            f"has_client_id={credentials['has_client_id']}"
        )
        if credentials.get("error"):
            lines.append(f"  error: {credentials['error']}")
    else:
        lines.append("credentials: unresolved (manifest missing or invalid)")
    if mirror.get("path"):
        lines.append(
            f"mirror: {mirror['path']} present={mirror['present']} "
            f"is_git_repo={mirror['is_git_repo']} visibility={mirror['visibility']}"
        )
    else:
        lines.append("mirror: unresolved (manifest missing or invalid)")
    lines.append(f"ready: {status['ready']}")
    return "\n".join(lines)


def build_invite_url(client_id: str) -> str:
    normalized = str(client_id).strip()
    if not normalized:
        raise ConfigError("client_id must be a non-empty string to build the invite URL")
    params = {
        "client_id": normalized,
        "permissions": str(LEAST_PRIVILEGE),
        "scope": " ".join(DEFAULT_SCOPES),
    }
    return f"{INVITE_ENDPOINT}?{urlencode(params, quote_via=quote)}"


def install_params_payload() -> dict[str, Any]:
    return {
        "scopes": list(DEFAULT_SCOPES),
        "permissions": str(LEAST_PRIVILEGE),
    }


def resolve_client_id(
    client_id_override: str | None,
    manifest: Manifest | None,
) -> str:
    if client_id_override:
        return client_id_override.strip()
    if manifest is not None:
        cred_path = credentials_path(manifest.slug)
        if cred_path.exists():
            credentials = load_credentials(cred_path)
            if credentials.client_id:
                return credentials.client_id
        if manifest.client_id:
            return manifest.client_id
    raise ConfigError(
        "cannot determine client_id; pass --client-id, set 'client_id' in .thevoid.json, "
        "or define DISCORD_CLIENT_ID in ~/.config/thevoid/<slug>.env"
    )


def invite_url_command(
    *,
    client_id: str | None = None,
    sync_install_params: bool = False,
    manifest: Manifest | None = None,
    client: Any = None,
) -> str:
    if sync_install_params:
        if manifest is None:
            raise ConfigError(
                "--sync-install-params requires a valid .thevoid.json to locate credentials"
            )
        credentials = require_credentials(manifest)
        raw_client_id = client_id or credentials.client_id or manifest.client_id
        resolved_client_id = str(raw_client_id).strip() if raw_client_id is not None else ""
        if not resolved_client_id:
            raise ConfigError(
                "cannot determine client_id for PATCH /applications/@me; pass --client-id or "
                "set 'client_id' in .thevoid.json / DISCORD_CLIENT_ID in <slug>.env"
            )
        api_client = client if client is not None else DiscordClient(credentials.bot_token)
        api_client.modify_current_application(install_params=install_params_payload())
        return build_invite_url(resolved_client_id)
    resolved_client_id = resolve_client_id(client_id, manifest)
    return build_invite_url(resolved_client_id)


def get_bot_profile(client: Any, guild_id: str) -> dict[str, Any]:
    user = client.get_current_user()
    if not isinstance(user, dict):
        raise ConfigError(
            "GET /users/@me returned unexpected response shape: expected a JSON object, "
            f"got {type(user).__name__}"
        )
    raw_id = user.get("id")
    bot_user_id = (
        str(raw_id).strip()
        if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool)
        else ""
    )
    if not bot_user_id:
        raise ConfigError(
            f"GET /users/@me returned a missing or invalid 'id': {raw_id!r}; "
            f"cannot resolve bot guild member in guild {guild_id}"
        )
    application = client.get_current_application()
    member = client.get_guild_member(guild_id, bot_user_id)
    if not isinstance(application, dict) or not isinstance(member, dict):
        raise ConfigError(
            "Discord profile endpoints returned unexpected response shapes: "
            f"GET /applications/@me={type(application).__name__}, "
            f"GET /guilds/{guild_id}/members/{bot_user_id}={type(member).__name__}"
        )
    return {
        "username": user.get("username"),
        "application_name": application.get("name"),
        "nick": member.get("nick"),
    }


def sync_bot_profile(
    client: Any,
    guild_id: str,
    *,
    username: str | None = None,
    application_name: str | None = None,
    nick: str | None = None,
    avatar_path: str | None = None,
) -> dict[str, Any]:
    if (
        username is None
        and application_name is None
        and nick is None
        and avatar_path is None
    ):
        raise ConfigError(
            "bot-profile --sync requires at least one target; use --name or "
            "--username/--application-name/--nick/--avatar"
        )
    avatar_data_uri = (
        _load_avatar_data_uri(avatar_path) if avatar_path is not None else None
    )
    result: dict[str, Any] = {
        "username": username,
        "application_name": application_name,
        "nick": nick,
        "avatar": avatar_path if avatar_data_uri is not None else None,
    }
    if username is not None or avatar_data_uri is not None:
        kwargs: dict[str, Any] = {}
        if avatar_data_uri is not None:
            kwargs["avatar"] = avatar_data_uri
        if username is not None:
            response = client.modify_current_user(username, **kwargs)
        else:
            response = client.modify_current_user(**kwargs)
        if isinstance(response, dict):
            if username is not None and response.get("username") is not None:
                result["username"] = response["username"]
            if avatar_data_uri is not None and "avatar" in response:
                result["avatar"] = response["avatar"]
    if application_name is not None:
        response = client.modify_current_application(name=application_name)
        if isinstance(response, dict) and response.get("name") is not None:
            result["application_name"] = response["name"]
    if nick is not None:
        response = client.modify_current_member(guild_id, nick)
        if isinstance(response, dict) and "nick" in response:
            result["nick"] = response["nick"]
    return result


def render_bot_profile(profile: dict[str, Any]) -> str:
    nick = profile.get("nick")
    lines = [
        f"username: {profile.get('username')}",
        f"application_name: {profile.get('application_name')}",
        f"nick: {nick if nick is not None else '(none)'}",
    ]
    if profile.get("avatar") is not None:
        lines.append(f"avatar: {profile['avatar']}")
    return "\n".join(lines)
