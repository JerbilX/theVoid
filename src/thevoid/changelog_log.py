# Ref: docs/adr/0002-binary-ic-ooc-taxonomy-and-mirror.md
from __future__ import annotations

import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from thevoid.changelog import CHANGELOG_CHANNEL_NAME
from thevoid.config import Manifest

_LOGGING_ACTIVE: ContextVar[bool] = ContextVar(
    "thevoid_changelog_logging_active", default=False
)

_ACTION_TEMPLATES = {
    "en": {
        "channel_created": "Created channel '{name}'",
        "channel_marked": "Marked channel '{name}' as '{mark}'",
        "channel_renamed": "Renamed channel '{previous_name}' to '{name}'",
        "channel_moved": "Moved channel '{name}' to category '{category}'",
        "channel_updated": "Updated channel '{name}' ({details})",
        "channel_read_only": "Set channel '{name}' to read-only",
        "channel_copied": (
            "Copied {count} message(s) from channel '{source}' to channel '{target}'"
        ),
        "forum_migrated": "Migrated channel '{source}' to forum '{name}'",
        "channel_deleted": "Deleted channel '{name}'",
        "role_created": "Created role '{name}'",
        "role_updated": (
            "Changed role '{name}' permissions from {previous_permissions} "
            "to {permissions}"
        ),
        "visibility_restricted": (
            "Updated visibility for channel '{name}' (restricted; ranks: {ranks})"
        ),
        "visibility_unrestricted": (
            "Updated visibility for channel '{name}' (unrestricted; ranks: {ranks})"
        ),
        "access_granted": "Granted access for @{user} to #{channel}",
        "access_revoked": "Revoked access for @{user} from #{channel}",
        "message_published": (
            "Published message ({message_type}/{locale}) in channel '{channel}'"
        ),
        "message_updated": (
            "Updated message {message_id} in channel '{channel}' "
            "({message_type}/{locale})"
        ),
        "message_deleted": "Deleted message {message_id} from channel '{channel}'",
        "maintenance_enabled": "Enabled maintenance mode",
        "maintenance_disabled": "Disabled maintenance mode",
        "bot_profile_updated": "Updated bot profile: {changes}",
        "commands_synced": "Synchronized {count} guild command(s): {names}",
    },
    "es": {
        "channel_created": "Se creó el canal '{name}'",
        "channel_marked": "Se marcó el canal '{name}' como '{mark}'",
        "channel_renamed": "Se renombró el canal '{previous_name}' a '{name}'",
        "channel_moved": "Se movió el canal '{name}' a la categoría '{category}'",
        "channel_updated": "Se actualizó el canal '{name}' ({details})",
        "channel_read_only": "Se configuró el canal '{name}' como solo lectura",
        "channel_copied": (
            "Se copiaron {count} mensaje(s) del canal '{source}' al canal '{target}'"
        ),
        "forum_migrated": "Se migró el canal '{source}' al foro '{name}'",
        "channel_deleted": "Se eliminó el canal '{name}'",
        "role_created": "Se creó el rol '{name}'",
        "role_updated": (
            "Se cambió el rol '{name}': permisos de {previous_permissions} "
            "a {permissions}"
        ),
        "visibility_restricted": (
            "Se actualizó la visibilidad del canal '{name}' "
            "(restringido; rangos: {ranks})"
        ),
        "visibility_unrestricted": (
            "Se actualizó la visibilidad del canal '{name}' "
            "(sin restricción; rangos: {ranks})"
        ),
        "access_granted": "Se otorgó acceso a @{user} en #{channel}",
        "access_revoked": "Se revocó el acceso a @{user} en #{channel}",
        "message_published": (
            "Se publicó un mensaje ({message_type}/{locale}) en el canal '{channel}'"
        ),
        "message_updated": (
            "Se actualizó el mensaje {message_id} en el canal '{channel}' "
            "({message_type}/{locale})"
        ),
        "message_deleted": (
            "Se eliminó el mensaje {message_id} del canal '{channel}'"
        ),
        "maintenance_enabled": "Se activó el modo mantenimiento",
        "maintenance_disabled": "Se desactivó el modo mantenimiento",
        "bot_profile_updated": "Se actualizó el perfil del bot: {changes}",
        "commands_synced": (
            "Se sincronizaron {count} comando(s) del gremio: {names}"
        ),
    },
}

_BOT_PROFILE_LABELS = {
    "en": {
        "username": "username",
        "application_name": "application name",
        "nick": "nick",
        "avatar": "avatar",
    },
    "es": {
        "username": "usuario",
        "application_name": "nombre de la aplicación",
        "nick": "apodo",
        "avatar": "avatar",
    },
}


class ChangelogLogError(Exception):
    pass


def _client_secrets(client: Any) -> list[str]:
    secrets: list[str] = []
    for attribute in ("_token", "token", "bot_token"):
        value = getattr(client, attribute, None)
        if isinstance(value, str) and value and value not in secrets:
            secrets.append(value)
    return secrets


def _redact(text: str, client: Any) -> str:
    redacted = text
    for secret in _client_secrets(client):
        redacted = redacted.replace(secret, "[redacted]")
    return redacted


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def format_changelog_entry(
    entry_locale: str,
    action: str,
    *,
    timestamp: str | None = None,
    **details: Any,
) -> str:
    templates = _ACTION_TEMPLATES.get(entry_locale)
    if templates is None:
        raise ChangelogLogError(
            f"unsupported changelog locale {entry_locale!r}; expected one of "
            f"{tuple(_ACTION_TEMPLATES)}"
        )
    template = templates.get(action)
    if template is None:
        raise ChangelogLogError(
            f"unknown changelog action {action!r}; expected one of {tuple(templates)}"
        )
    try:
        message = template.format(**details)
    except KeyError as exc:
        raise ChangelogLogError(
            f"missing detail {exc} for changelog action {action!r} "
            f"in locale {entry_locale!r}"
        ) from exc
    stamp = timestamp if timestamp is not None else _utc_timestamp()
    return f"[{stamp}] {message}"


def bot_profile_changes(locale: str, profile: dict[str, Any]) -> str:
    labels = _BOT_PROFILE_LABELS.get(locale)
    if labels is None:
        raise ChangelogLogError(
            f"unsupported changelog locale {locale!r}; expected one of "
            f"{tuple(_BOT_PROFILE_LABELS)}"
        )
    parts: list[str] = []
    for key in ("username", "application_name", "nick", "avatar"):
        value = profile.get(key)
        if value is not None:
            parts.append(f"{labels[key]}={value!r}")
    fallback = "sin cambios" if locale == "es" else "no changes"
    return ", ".join(parts) or fallback


class ChangelogLogger:
    def __init__(self, client: Any, manifest: Manifest, *, command: str) -> None:
        self._client = client
        self._manifest = manifest
        self._command = command
        self._warned_missing = False

    def log(self, action: str, **details: Any) -> bool:
        if _LOGGING_ACTIVE.get():
            return False
        channel_id = str(
            getattr(self._manifest, "changelog_channel_id", None) or ""
        ).strip()
        if not channel_id:
            if not self._warned_missing:
                manifest_path = getattr(self._manifest, "path", "(unknown manifest)")
                print(
                    f"warning: manifest {manifest_path} is missing "
                    f"'changelog_channel_id'; skipping #{CHANGELOG_CHANNEL_NAME} log for "
                    f"command '{self._command}'. Run `theVoid changelog ensure` to "
                    "configure it.",
                    file=sys.stderr,
                )
                self._warned_missing = True
            return False
        message = format_changelog_entry(self._manifest.locale, action, **details)
        return self._send(channel_id, message)

    def _send(self, channel_id: str, message: str) -> bool:
        content = _redact(message, self._client)
        guard_token = _LOGGING_ACTIVE.set(True)
        try:
            response = self._client.create_message(channel_id, content)
        except Exception as exc:
            detail = _redact(str(exc), self._client)
            raise ChangelogLogError(
                f"failed to write #{CHANGELOG_CHANNEL_NAME} log for command "
                f"'{self._command}' to channel {channel_id}: {detail}. Run "
                "`theVoid changelog ensure` or `theVoid doctor` to verify the "
                "changelog channel."
            ) from exc
        finally:
            _LOGGING_ACTIVE.reset(guard_token)
        if not isinstance(response, dict) or not response.get("id"):
            raise ChangelogLogError(
                f"failed to write #{CHANGELOG_CHANNEL_NAME} log for command "
                f"'{self._command}' to channel {channel_id}: create_message returned "
                f"{response!r} without a message id. Run `theVoid changelog ensure` "
                "or `theVoid doctor` to verify the changelog channel."
            )
        return True
