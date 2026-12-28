from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlencode

from thevoid import __version__

API_BASE = "https://discord.com/api/v10"
USER_AGENT = f"DiscordBot (theVoid, {__version__})"


def _require_nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


MESSAGE_CONTENT_LIMIT = 2000


def _validate_message_content(content: Any) -> str:
    if not isinstance(content, str) or not content.strip():
        raise ValueError("message content must be a non-empty string")
    if len(content) > MESSAGE_CONTENT_LIMIT:
        raise ValueError(
            f"message content exceeds Discord's {MESSAGE_CONTENT_LIMIT}-character "
            f"limit ({len(content)} chars)"
        )
    return content

_STATUS_HINTS = {
    401: "bot token rejected; verify DISCORD_BOT_TOKEN (docs/DISCORD_BOT_SETUP.md §1 Application Basics)",
    403: (
        "missing permission or privileged intent; verify the bot role bitmask and "
        "docs/DISCORD_BOT_SETUP.md §2 Privileged Gateway Intents (Message Content Intent, "
        "Server Members Intent)"
    ),
    404: "resource not found; verify the guild, channel or user ID",
}


class DiscordAPIError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: int | None = None,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        self.message = message
        self.status = status
        self.code = code
        self.method = method
        self.path = path
        parts = []
        if status is not None:
            parts.append(f"HTTP {status}")
        if method and path:
            parts.append(f"{method} {path}")
        parts.append(message)
        if code is not None:
            parts.append(f"discord_code={code}")
        hint = _STATUS_HINTS.get(status)
        if hint:
            parts.append(hint)
        super().__init__(": ".join(parts))


class DiscordClient:
    def __init__(
        self,
        bot_token: str,
        *,
        base_url: str = API_BASE,
        timeout: float = 30.0,
        max_retries: int = 3,
        sleep: Any = time.sleep,
        urlopen: Any = urllib.request.urlopen,
    ) -> None:
        if not isinstance(bot_token, str) or not bot_token.strip():
            raise ValueError("bot_token must be a non-empty string")
        self._token = bot_token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries
        self._sleep = sleep
        self._urlopen = urlopen

    def _error_from_http(self, exc: urllib.error.HTTPError, method: str, path: str) -> DiscordAPIError:
        body = b""
        try:
            body = exc.read()
        except Exception:
            body = b""
        finally:
            close = getattr(exc, "close", None)
            if callable(close):
                close()
        message = f"Discord API request failed ({exc.reason})"
        code: int | None = None
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                if isinstance(parsed.get("message"), str):
                    message = parsed["message"]
                if isinstance(parsed.get("code"), int):
                    code = parsed["code"]
                if "errors" in parsed and parsed["errors"]:
                    message = f"{message}: {json.dumps(parsed['errors'], sort_keys=True)}"
        return DiscordAPIError(
            message,
            status=exc.code,
            code=code,
            method=method,
            path=path,
        )

    def _retry_after(
        self,
        exc: urllib.error.HTTPError,
        body: bytes,
        method: str = "",
        path: str = "",
    ) -> float:
        header = exc.headers.get("Retry-After") if exc.headers else None
        candidates: list[Any] = [header]
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
                if isinstance(parsed, dict):
                    candidates.append(parsed.get("retry_after"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        for candidate in candidates:
            if candidate is None:
                continue
            try:
                value = float(candidate)
            except (TypeError, ValueError):
                continue
            if value >= 0:
                return value
        raise DiscordAPIError(
            "HTTP 429 without a valid Retry-After value",
            status=429,
            method=method,
            path=path,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | list[Any] | None = None,
        query: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> Any:
        url = f"{self._base_url}/{path.lstrip('/')}"
        if query:
            encoded = urlencode(
                {key: value for key, value in query.items() if value is not None},
                doseq=True,
            )
            if encoded:
                url = f"{url}?{encoded}"
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if auth:
            headers["Authorization"] = f"Bot {self._token}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        attempt = 0
        while True:
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                response = self._urlopen(request, timeout=self._timeout)
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    body = b""
                    try:
                        body = exc.read()
                    except Exception:
                        body = b""
                    finally:
                        close = getattr(exc, "close", None)
                        if callable(close):
                            close()
                    if attempt >= self._max_retries:
                        raise DiscordAPIError(
                            f"rate limit exceeded after {self._max_retries} retries",
                            status=429,
                            method=method,
                            path=path,
                        ) from exc
                    retry_after = self._retry_after(exc, body, method, path)
                    self._sleep(retry_after)
                    attempt += 1
                    continue
                raise self._error_from_http(exc, method, path) from exc
            except urllib.error.URLError as exc:
                raise DiscordAPIError(
                    f"network error: {exc.reason}",
                    method=method,
                    path=path,
                ) from exc

            try:
                raw = response.read()
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
            if not raw:
                return None
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise DiscordAPIError(
                    f"Discord API returned invalid JSON: {exc}",
                    method=method,
                    path=path,
                ) from exc

    def get_current_user(self) -> dict[str, Any]:
        return self.request("GET", "/users/@me")

    def modify_current_user(
        self,
        username: str | None = None,
        *,
        avatar: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if username is not None:
            if not username.strip():
                raise ValueError("username must be a non-empty string")
            payload["username"] = username
        if avatar is not None:
            if not isinstance(avatar, str) or not avatar.startswith("data:image/"):
                raise ValueError(
                    "avatar must be a data:image/<mime>;base64,... Data URI string"
                )
            payload["avatar"] = avatar
        if not payload:
            raise ValueError("modify_current_user requires username or avatar")
        return self.request("PATCH", "/users/@me", payload=payload)

    def get_current_application(self) -> dict[str, Any]:
        return self.request("GET", "/applications/@me")

    def _sanitize_interaction_error(self, exc: DiscordAPIError, token: str) -> DiscordAPIError:
        def scrub(value: str | None) -> str | None:
            if value is None or not token:
                return value
            return value.replace(token, "[redacted]")

        return DiscordAPIError(
            scrub(exc.message) or "Discord API request failed",
            status=exc.status,
            code=exc.code,
            method=exc.method,
            path=scrub(exc.path),
        )

    def bulk_overwrite_guild_commands(
        self,
        application_id: str,
        guild_id: str,
        commands: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        application_id = _require_nonempty_str(application_id, "application_id")
        guild_id = _require_nonempty_str(guild_id, "guild_id")
        if not isinstance(commands, list):
            raise ValueError("commands must be a list")
        if any(not isinstance(command, dict) for command in commands):
            raise ValueError("commands entries must be JSON objects")
        path = f"/applications/{application_id}/guilds/{guild_id}/commands"
        response = self.request("PUT", path, payload=commands)
        if not isinstance(response, list):
            raise DiscordAPIError(
                "guild commands response must be a JSON array",
                method="PUT",
                path=path,
            )
        return response

    def create_interaction_response(
        self,
        interaction_id: str,
        interaction_token: str,
        payload: dict[str, Any],
    ) -> Any:
        interaction_id = _require_nonempty_str(interaction_id, "interaction_id")
        interaction_token = _require_nonempty_str(interaction_token, "interaction_token")
        if not isinstance(payload, dict) or not payload:
            raise ValueError("interaction response payload must be a non-empty JSON object")
        path = f"/interactions/{interaction_id}/{interaction_token}/callback"
        try:
            return self.request("POST", path, payload=payload, auth=False)
        except DiscordAPIError as exc:
            raise self._sanitize_interaction_error(exc, interaction_token) from None

    def edit_original_interaction_response(
        self,
        application_id: str,
        interaction_token: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        application_id = _require_nonempty_str(application_id, "application_id")
        interaction_token = _require_nonempty_str(interaction_token, "interaction_token")
        if not isinstance(payload, dict) or not payload:
            raise ValueError("original interaction response payload must be a non-empty JSON object")
        path = f"/webhooks/{application_id}/{interaction_token}/messages/@original"
        try:
            response = self.request("PATCH", path, payload=payload, auth=False)
        except DiscordAPIError as exc:
            raise self._sanitize_interaction_error(exc, interaction_token) from None
        if not isinstance(response, dict):
            raise DiscordAPIError(
                "original interaction response must be a JSON object",
                method="PATCH",
                path=path.replace(interaction_token, "[redacted]"),
            )
        return response

    def create_followup_message(
        self,
        application_id: str,
        interaction_token: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        application_id = _require_nonempty_str(application_id, "application_id")
        interaction_token = _require_nonempty_str(interaction_token, "interaction_token")
        if not isinstance(payload, dict) or not payload:
            raise ValueError("interaction follow-up payload must be a non-empty JSON object")
        path = f"/webhooks/{application_id}/{interaction_token}"
        try:
            response = self.request("POST", path, payload=payload, auth=False)
        except DiscordAPIError as exc:
            raise self._sanitize_interaction_error(exc, interaction_token) from None
        if not isinstance(response, dict):
            raise DiscordAPIError(
                "interaction follow-up response must be a JSON object",
                method="POST",
                path=path.replace(interaction_token, "[redacted]"),
            )
        return response

    def get_gateway_bot(self) -> dict[str, Any]:
        response = self.request("GET", "/gateway/bot")
        if not isinstance(response, dict):
            raise DiscordAPIError(
                "gateway bot response must be a JSON object",
                method="GET",
                path="/gateway/bot",
            )
        return response

    def modify_current_application(
        self,
        *,
        name: str | None = None,
        install_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if name is not None:
            if not name.strip():
                raise ValueError("application name must be a non-empty string")
            payload["name"] = name
        if install_params is not None:
            payload["install_params"] = install_params
        if not payload:
            raise ValueError("modify_current_application requires name or install_params")
        return self.request("PATCH", "/applications/@me", payload=payload)

    def get_guild(self, guild_id: str) -> dict[str, Any]:
        return self.request("GET", f"/guilds/{guild_id}")

    def get_guild_roles(self, guild_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/guilds/{guild_id}/roles")

    def create_guild_role(self, guild_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = _require_nonempty_str(guild_id, "guild_id")
        if not isinstance(payload, dict) or not payload:
            raise ValueError("create_guild_role requires a non-empty payload")
        return self.request("POST", f"/guilds/{guild_id}/roles", payload=payload)

    def modify_guild_role(
        self, guild_id: str, role_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        guild_id = _require_nonempty_str(guild_id, "guild_id")
        role_id = _require_nonempty_str(role_id, "role_id")
        if not isinstance(payload, dict) or not payload:
            raise ValueError("modify_guild_role requires a non-empty payload")
        return self.request("PATCH", f"/guilds/{guild_id}/roles/{role_id}", payload=payload)

    def get_guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/guilds/{guild_id}/channels")

    def get_guild_member(self, guild_id: str, user_id: str) -> dict[str, Any]:
        return self.request("GET", f"/guilds/{guild_id}/members/{user_id}")

    def modify_current_member(self, guild_id: str, nick: str) -> dict[str, Any]:
        if nick is None:
            raise ValueError("nick must be a string")
        return self.request("PATCH", f"/guilds/{guild_id}/members/@me", payload={"nick": nick})

    def get_guild_members(self, guild_id: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        if not 1 <= limit <= 1000:
            raise ValueError(f"limit must be between 1 and 1000, got {limit}")
        members: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            query: dict[str, Any] = {"limit": limit}
            if after is not None:
                query["after"] = after
            page = self.request("GET", f"/guilds/{guild_id}/members", query=query)
            if not isinstance(page, list):
                raise DiscordAPIError(
                    "guild members response must be a list",
                    method="GET",
                    path=f"/guilds/{guild_id}/members",
                )
            members.extend(page)
            if len(page) < limit:
                return members
            last_user = page[-1].get("user", {}) if isinstance(page[-1], dict) else {}
            last_id = last_user.get("id") if isinstance(last_user, dict) else None
            if not last_id or last_id == after:
                raise DiscordAPIError(
                    "guild member pagination did not advance",
                    method="GET",
                    path=f"/guilds/{guild_id}/members",
                )
            after = str(last_id)

    def get_channel(self, channel_id: str) -> dict[str, Any]:
        return self.request("GET", f"/channels/{channel_id}")

    def get_active_guild_threads(self, guild_id: str) -> dict[str, Any]:
        guild_id = _require_nonempty_str(guild_id, "guild_id")
        return self.request("GET", f"/guilds/{guild_id}/threads/active")

    def get_archived_public_threads(
        self,
        channel_id: str,
        *,
        before: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        if not 1 <= limit <= 100:
            raise ValueError(f"limit must be between 1 and 100, got {limit}")
        query: dict[str, Any] = {"limit": limit}
        if before is not None:
            query["before"] = str(before)
        return self.request(
            "GET",
            f"/channels/{channel_id}/threads/archived/public",
            query=query,
        )

    def create_channel(self, guild_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", f"/guilds/{guild_id}/channels", payload=payload)

    def create_forum_thread(
        self,
        channel_id: str,
        *,
        name: str,
        content: str,
        applied_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("forum thread name must be a non-empty string")
        if len(name) > 100:
            raise ValueError(
                f"forum thread name exceeds Discord's 100-character limit ({len(name)} chars)"
            )
        validated_content = _validate_message_content(content)
        thread_payload: dict[str, Any] = {
            "name": name,
            "message": {"content": validated_content},
        }
        if applied_tags is not None:
            if not isinstance(applied_tags, (list, tuple)):
                raise ValueError("applied_tags must be a list of snowflake strings")
            tags = [
                _require_nonempty_str(tag, "applied_tags entry")
                for tag in applied_tags
            ]
            if tags:
                thread_payload["applied_tags"] = tags
        return self.request(
            "POST", f"/channels/{channel_id}/threads", payload=thread_payload
        )

    def modify_channel(self, channel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not payload:
            raise ValueError("modify_channel requires at least one field")
        return self.request("PATCH", f"/channels/{channel_id}", payload=payload)

    def delete_channel(self, channel_id: str) -> None:
        return self.request("DELETE", f"/channels/{channel_id}")

    def create_message(self, channel_id: str, content: str) -> dict[str, Any]:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        content = _validate_message_content(content)
        return self.request(
            "POST", f"/channels/{channel_id}/messages", payload={"content": content}
        )

    def edit_message(
        self, channel_id: str, message_id: str, content: str
    ) -> dict[str, Any]:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        message_id = _require_nonempty_str(message_id, "message_id")
        content = _validate_message_content(content)
        return self.request(
            "PATCH",
            f"/channels/{channel_id}/messages/{message_id}",
            payload={"content": content},
        )

    def delete_message(self, channel_id: str, message_id: str) -> None:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        message_id = _require_nonempty_str(message_id, "message_id")
        return self.request(
            "DELETE", f"/channels/{channel_id}/messages/{message_id}"
        )

    def pin_message(self, channel_id: str, message_id: str) -> None:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        message_id = _require_nonempty_str(message_id, "message_id")
        return self.request("PUT", f"/channels/{channel_id}/pins/{message_id}")

    def unpin_message(self, channel_id: str, message_id: str) -> None:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        message_id = _require_nonempty_str(message_id, "message_id")
        return self.request("DELETE", f"/channels/{channel_id}/pins/{message_id}")

    def get_pinned_messages(self, channel_id: str) -> list[dict[str, Any]]:
        channel_id = _require_nonempty_str(channel_id, "channel_id")
        return self.request("GET", f"/channels/{channel_id}/pins")

    def get_messages(
        self,
        channel_id: str,
        *,
        after: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError(f"limit must be between 1 and 100, got {limit}")
        query: dict[str, Any] = {"limit": limit}
        if after is not None:
            query["after"] = str(after)
        return self.request("GET", f"/channels/{channel_id}/messages", query=query)
