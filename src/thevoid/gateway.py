# Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
from __future__ import annotations

import asyncio
from collections import deque
import importlib.util
import inspect
import json
import random
import sys
import threading
from typing import Any, Callable, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from thevoid.discord_client import DiscordAPIError

GATEWAY_API_VERSION = 10
GATEWAY_ENCODING = "json"
DEFAULT_INTENTS = 0
DEFAULT_BACKOFF_BASE = 1.0
DEFAULT_BACKOFF_CAP = 60.0
DEFAULT_DRAIN_TIMEOUT = 5.0
FATAL_CLOSE_CODES = frozenset({4004, 4010, 4011, 4012, 4013, 4014})
SESSION_RESET_CLOSE_CODES = frozenset({4007, 4009})
FATAL_CLOSE_HINTS = {
    4004: "authentication failed; verify DISCORD_BOT_TOKEN in the 0600 credential file",
    4010: "invalid shard",
    4011: "sharding required",
    4012: "unsupported Discord Gateway API version",
    4013: "invalid Gateway intents",
    4014: "disallowed Gateway intents",
}

_STOP = object()
_WAKE = object()


def _ensure_websockets_available() -> None:
    if "websockets" in sys.modules:
        available = sys.modules["websockets"] is not None
    else:
        try:
            available = importlib.util.find_spec("websockets") is not None
        except (ImportError, ValueError):
            available = False
    if not available:
        raise GatewayError(
            "theVoid daemon requires the optional 'websockets' dependency; "
            "install it with: pip install 'theVoid[daemon]'"
        )


class GatewayError(Exception):
    pass


class GatewayConnectionClosed(Exception):
    def __init__(self, code: int | None = None, reason: str = "") -> None:
        self.code = code
        self.reason = reason
        detail = f"connection closed (code={code})"
        if reason:
            detail = f"{detail}: {reason}"
        super().__init__(detail)


class GatewayTransport(Protocol):
    async def connect(self, url: str) -> None: ...

    async def recv(self) -> str | bytes: ...

    async def send(self, data: str) -> None: ...

    async def close(self, code: int = 1000) -> None: ...


class WebsocketsTransport:
    def __init__(self, redact: Callable[[str], str] | None = None) -> None:
        self._connection: Any = None
        self._redact = redact if redact is not None else (lambda message: message)
        self._websockets: Any = None

    def _network_exception_types(self) -> tuple[type[BaseException], ...]:
        types: tuple[type[BaseException], ...] = (OSError, TimeoutError)
        websocket_exception = self._websocket_exception_type()
        if websocket_exception is not None:
            types = (*types, websocket_exception)
        return types

    def _websocket_exception_type(self) -> type[BaseException] | None:
        exceptions = getattr(self._websockets, "exceptions", None)
        websocket_exception = getattr(exceptions, "WebSocketException", None)
        if isinstance(websocket_exception, type) and issubclass(
            websocket_exception, BaseException
        ):
            return websocket_exception
        return None

    async def connect(self, url: str) -> None:
        try:
            import websockets
        except ImportError as exc:
            raise GatewayError(
                "theVoid daemon requires the optional 'websockets' dependency; "
                "install it with: pip install 'theVoid[daemon]'"
            ) from exc
        self._websockets = websockets
        error_types = self._network_exception_types()
        try:
            self._connection = await websockets.connect(url, compression=None)
        except error_types as exc:
            raise GatewayConnectionClosed(
                reason=self._redact(str(exc))
            ) from None

    async def recv(self) -> str:
        if self._connection is None:
            raise GatewayError("gateway transport is not connected")
        try:
            frame = await self._connection.recv()
        except (OSError, TimeoutError) as exc:
            raise GatewayConnectionClosed(
                reason=self._redact(str(exc))
            ) from None
        except Exception as exc:
            rcvd = getattr(exc, "rcvd", None)
            if rcvd is not None or type(exc).__name__ == "ConnectionClosed":
                code = getattr(rcvd, "code", None)
                reason = getattr(rcvd, "reason", "") or ""
                if code is None:
                    sent = getattr(exc, "sent", None)
                    code = getattr(sent, "code", None)
                raise GatewayConnectionClosed(
                    code=code,
                    reason=self._redact(str(reason)),
                ) from None
            websocket_exception = self._websocket_exception_type()
            if websocket_exception is not None and isinstance(
                exc, websocket_exception
            ):
                raise GatewayConnectionClosed(
                    reason=self._redact(str(exc))
                ) from None
            raise
        if isinstance(frame, bytes):
            return frame.decode("utf-8")
        if not isinstance(frame, str):
            raise GatewayError(
                f"gateway transport received unexpected frame type {type(frame).__name__}"
            )
        return frame

    async def send(self, data: str) -> None:
        if self._connection is None:
            raise GatewayError("gateway transport is not connected")
        await self._connection.send(data)

    async def close(self, code: int = 1000) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            await connection.close(code=code)


def normalize_gateway_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "wss" or not parts.netloc:
        raise GatewayError(
            f"invalid Gateway URL {url!r}; expected a wss:// URL with a host"
        )
    extra = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key not in ("v", "encoding")
    ]
    query = urlencode(
        [("v", str(GATEWAY_API_VERSION)), ("encoding", GATEWAY_ENCODING), *extra]
    )
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class GatewayClient:
    def __init__(
        self,
        client: Any,
        bot_token: str,
        *,
        intents: int = DEFAULT_INTENTS,
        transport: GatewayTransport | None = None,
        rand: Any = None,
        sleep: Callable[[float], Any] | None = None,
        error_stream: Any = None,
        drain_timeout: float = DEFAULT_DRAIN_TIMEOUT,
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        backoff_cap: float = DEFAULT_BACKOFF_CAP,
    ) -> None:
        if not isinstance(bot_token, str) or not bot_token.strip():
            raise ValueError("bot_token must be a non-empty string")
        if isinstance(intents, bool) or not isinstance(intents, int) or intents < 0:
            raise ValueError(f"intents must be a non-negative integer, got {intents!r}")
        if drain_timeout <= 0:
            raise ValueError(f"drain_timeout must be positive, got {drain_timeout!r}")
        if backoff_base <= 0:
            raise ValueError(f"backoff_base must be positive, got {backoff_base!r}")
        if backoff_cap < backoff_base:
            raise ValueError(
                f"backoff_cap must be >= backoff_base, got {backoff_cap!r} < {backoff_base!r}"
            )
        self._client = client
        self._bot_token = bot_token
        self._intents = intents
        self._transport = (
            transport if transport is not None else WebsocketsTransport(redact=self._redact)
        )
        self._rand = rand if rand is not None else random.Random()
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._error_stream = error_stream
        self._drain_timeout = min(float(drain_timeout), DEFAULT_DRAIN_TIMEOUT)
        self._backoff_base = float(backoff_base)
        self._backoff_cap = float(backoff_cap)

        self.session_id: str | None = None
        self.resume_gateway_url: str | None = None
        self.last_seq: int | None = None
        self.handler_errors: deque[str] = deque(maxlen=100)

        self._primary_url: str | None = None
        self._handlers: dict[str, list[Callable[[Any], Any]]] = {}
        self._in_flight: set[asyncio.Task[Any]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._stop_flag = threading.Event()
        self._wakeup: asyncio.Event | None = None
        self._awaiting_ack = False
        self._attempt = 0
        self._needs_reset_wait = False

    def on(
        self, event_name: str, handler: Callable[[Any], Any]
    ) -> Callable[[Any], Any]:
        if not isinstance(event_name, str) or not event_name.strip():
            raise ValueError("event_name must be a non-empty string")
        if not callable(handler):
            raise ValueError("handler must be callable")
        self._handlers.setdefault(event_name.strip().upper(), []).append(handler)
        return handler

    def stop(self) -> None:
        self._stop_flag.set()
        loop = self._loop
        event = self._stop_event
        if loop is not None and event is not None and not loop.is_closed():
            loop.call_soon_threadsafe(event.set)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        self._stop_event = stop_event
        self._loop = loop
        if self._stop_flag.is_set():
            stop_event.set()
        self._attempt = 0
        self._needs_reset_wait = False
        try:
            if self._is_stopped():
                return
            if isinstance(self._transport, WebsocketsTransport):
                _ensure_websockets_available()
            primary_url = await self._discover_endpoint_with_retry()
            if primary_url is None or self._is_stopped():
                return
            self._primary_url = primary_url
            while not self._is_stopped():
                if self._needs_reset_wait:
                    self._needs_reset_wait = False
                    if await self._sleep_or_stop(self._rand.uniform(1.0, 5.0)):
                        break
                resume = self._can_resume()
                url = self.resume_gateway_url if resume else self._primary_url
                outcome = "recoverable"
                try:
                    outcome = await self._run_connection(url, resume)
                except GatewayError:
                    raise
                except GatewayConnectionClosed as exc:
                    outcome = self._classify_close(exc)
                except (OSError, TimeoutError):
                    outcome = "recoverable"
                if self._is_stopped() or outcome == "stop":
                    break
                if outcome == "reset":
                    self._clear_session()
                    self._needs_reset_wait = True
                    continue
                if outcome == "resume" and self._can_resume():
                    if self._attempt == 0:
                        self._attempt += 1
                        continue
                if self.session_id is not None and not self._can_resume():
                    self._clear_session()
                delay = self._backoff_delay(self._attempt)
                self._attempt += 1
                if await self._sleep_or_stop(delay):
                    break
        finally:
            await self._drain_handlers()

    def _is_stopped(self) -> bool:
        event = self._stop_event
        return self._stop_flag.is_set() or (event is not None and event.is_set())

    def _redact(self, message: str) -> str:
        if not self._bot_token:
            return message
        return message.replace(self._bot_token, "[REDACTED]")

    def _emit_error(self, line: str) -> None:
        stream = self._error_stream if self._error_stream is not None else sys.stderr
        print(self._redact(line), file=stream, flush=True)

    async def _discover_endpoint_with_retry(self) -> str | None:
        attempt = 0
        while not self._is_stopped():
            try:
                return self._discover_endpoint()
            except DiscordAPIError as exc:
                if exc.status is not None or not exc.message.startswith("network error:"):
                    raise
                delay = self._backoff_delay(attempt)
                attempt += 1
                self._emit_error(
                    f"warning: GET /gateway/bot transient network error ({exc.message}); "
                    f"retrying in {delay:.1f}s"
                )
                if await self._sleep_or_stop(delay):
                    return None
        return None

    def _discover_endpoint(self) -> str:
        response = self._client.get_gateway_bot()
        if not isinstance(response, dict):
            raise GatewayError(
                "GET /gateway/bot must return a JSON object, "
                f"got {type(response).__name__}"
            )
        url = response.get("url")
        if not isinstance(url, str) or not url.strip():
            raise GatewayError(
                f"GET /gateway/bot returned invalid url {url!r}; expected a wss:// URL"
            )
        parsed = urlsplit(url)
        if parsed.scheme != "wss" or not parsed.netloc:
            raise GatewayError(
                f"GET /gateway/bot returned invalid url {url!r}; expected a wss:// URL"
            )
        limit = response.get("session_start_limit")
        if not isinstance(limit, dict):
            raise GatewayError(
                "GET /gateway/bot response is missing the session_start_limit object"
            )
        remaining = limit.get("remaining")
        if isinstance(remaining, bool) or not isinstance(remaining, int):
            raise GatewayError(
                self._redact(
                    "GET /gateway/bot session_start_limit.remaining must be an integer, "
                    f"got {remaining!r}"
                )
            )
        if remaining <= 0:
            raise GatewayError(
                "Discord Gateway session_start_limit is exhausted "
                f"(remaining={remaining}, reset_after={limit.get('reset_after')} ms); "
                "wait for the reset window before starting the daemon"
            )
        return url.strip()

    def _can_resume(self) -> bool:
        return bool(self.session_id and self.resume_gateway_url)

    def _clear_session(self) -> None:
        self.session_id = None
        self.resume_gateway_url = None
        self.last_seq = None

    def _classify_close(self, exc: GatewayConnectionClosed) -> str:
        code = exc.code
        if code in FATAL_CLOSE_CODES:
            hint = FATAL_CLOSE_HINTS.get(code, "fatal Gateway close code")
            detail = hint
            if exc.reason:
                detail = f"{detail}; reason={exc.reason!r}"
            raise GatewayError(
                self._redact(
                    f"Discord Gateway closed with fatal code {code}: {detail}"
                )
            )
        if code in SESSION_RESET_CLOSE_CODES:
            self._clear_session()
            return "reset"
        return "recoverable"

    def _backoff_delay(self, attempt: int) -> float:
        ceiling = min(
            self._backoff_cap,
            self._backoff_base * (2 ** min(attempt, 60)),
        )
        return self._rand.uniform(0.0, ceiling)

    def _initial_heartbeat_jitter(self) -> float:
        method = getattr(self._rand, "random", None)
        if callable(method):
            return float(method())
        return float(self._rand.uniform(0.0, 1.0))

    async def _sleep_or_stop(self, delay: float) -> bool:
        if self._is_stopped():
            return True
        stop_event = self._stop_event
        assert stop_event is not None
        sleep_task = asyncio.create_task(_maybe_await(self._sleep(delay)))
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                (sleep_task, stop_task), return_when=asyncio.FIRST_COMPLETED
            )
            if stop_task in done:
                return True
            if sleep_task in done:
                sleep_task.result()
            return self._is_stopped()
        finally:
            for task in (sleep_task, stop_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(sleep_task, stop_task, return_exceptions=True)

    async def _next_frame(self, transport: GatewayTransport) -> Any:
        stop_event = self._stop_event
        wakeup = self._wakeup
        assert stop_event is not None
        assert wakeup is not None
        recv_task = asyncio.create_task(_maybe_await(transport.recv()))
        stop_task = asyncio.create_task(stop_event.wait())
        wake_task = asyncio.create_task(wakeup.wait())
        try:
            done, _ = await asyncio.wait(
                (recv_task, stop_task, wake_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done:
                return _STOP
            if wake_task in done:
                return _WAKE
            return recv_task.result()
        finally:
            for task in (recv_task, stop_task, wake_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(recv_task, stop_task, wake_task, return_exceptions=True)

    async def _safe_close(self, transport: GatewayTransport, code: int) -> None:
        try:
            await _maybe_await(transport.close(code))
        except Exception:
            pass

    async def _send_json(self, transport: GatewayTransport, payload: dict[str, Any]) -> None:
        data = json.dumps(payload)
        try:
            await _maybe_await(transport.send(data))
        except GatewayError as exc:
            raise GatewayError(self._redact(str(exc))) from None
        except Exception as exc:
            raise GatewayConnectionClosed(reason=self._redact(str(exc))) from None

    def _decode_payload(self, frame: Any) -> dict[str, Any]:
        if isinstance(frame, bytes):
            try:
                frame = frame.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise GatewayError(
                    self._redact(f"gateway frame is not valid UTF-8: {exc}")
                ) from exc
        if not isinstance(frame, str):
            raise GatewayError(
                f"gateway frame must be text, got {type(frame).__name__}"
            )
        try:
            payload = json.loads(frame)
        except json.JSONDecodeError as exc:
            raise GatewayError(
                self._redact(f"gateway frame is not valid JSON: {exc}")
            ) from exc
        if not isinstance(payload, dict):
            raise GatewayError(
                f"gateway payload must be a JSON object, got {type(payload).__name__}"
            )
        return payload

    async def _run_connection(self, url: str, resume: bool) -> str:
        transport = self._transport
        self._wakeup = asyncio.Event()
        self._awaiting_ack = False
        heartbeat_task: asyncio.Task[Any] | None = None
        closed = False
        connected = False

        try:
            await _maybe_await(transport.connect(normalize_gateway_url(url)))
            connected = True
            frame = await self._next_frame(transport)
            if frame is _STOP:
                await self._drain_handlers()
                await self._safe_close(transport, 1000)
                closed = True
                return "stop"
            if frame is _WAKE:
                closed = True
                return "recoverable"
            hello = self._decode_payload(frame)
            if hello.get("op") != 10:
                raise GatewayError(
                    self._redact(
                        f"expected Gateway HELLO (op 10), got op {hello.get('op')!r}"
                    )
                )
            data = hello.get("d")
            if not isinstance(data, dict):
                raise GatewayError("Gateway HELLO is missing its data object")
            interval_ms = data.get("heartbeat_interval")
            if (
                isinstance(interval_ms, bool)
                or not isinstance(interval_ms, (int, float))
                or interval_ms <= 0
            ):
                raise GatewayError(
                    self._redact(
                        "Gateway HELLO heartbeat_interval must be a positive number, "
                        f"got {interval_ms!r}"
                    )
                )

            if resume:
                await self._send_json(
                    transport,
                    {
                        "op": 6,
                        "d": {
                            "token": self._bot_token,
                            "session_id": self.session_id,
                            "seq": self.last_seq,
                        },
                    },
                )
            else:
                await self._send_json(
                    transport,
                    {
                        "op": 2,
                        "d": {
                            "token": self._bot_token,
                            "intents": self._intents,
                            "properties": {
                                "os": sys.platform,
                                "browser": "theVoid",
                                "device": "theVoid",
                            },
                        },
                    },
                )
            heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(transport, interval_ms / 1000.0)
            )

            while True:
                frame = await self._next_frame(transport)
                if frame is _STOP:
                    await self._stop_heartbeat(heartbeat_task)
                    heartbeat_task = None
                    await self._drain_handlers()
                    await self._safe_close(transport, 1000)
                    closed = True
                    return "stop"
                if frame is _WAKE:
                    await self._stop_heartbeat(heartbeat_task)
                    heartbeat_task = None
                    closed = True
                    return "recoverable"
                payload = self._decode_payload(frame)
                op = payload.get("op")
                if op == 0:
                    self._handle_dispatch(payload)
                    self._attempt = 0
                elif op == 11:
                    self._awaiting_ack = False
                    self._attempt = 0
                elif op == 1:
                    await self._send_json(transport, {"op": 1, "d": self.last_seq})
                elif op == 7:
                    await self._stop_heartbeat(heartbeat_task)
                    heartbeat_task = None
                    await self._safe_close(transport, 4000)
                    closed = True
                    return "resume"
                elif op == 9:
                    await self._stop_heartbeat(heartbeat_task)
                    heartbeat_task = None
                    await self._safe_close(transport, 4000)
                    closed = True
                    if payload.get("d") is True:
                        return "resume"
                    self._clear_session()
                    return "reset"
        finally:
            if heartbeat_task is not None:
                await self._stop_heartbeat(heartbeat_task)
            if connected and not closed:
                await self._safe_close(transport, 1000 if self._is_stopped() else 4000)

    async def _stop_heartbeat(self, task: asyncio.Task[Any] | None) -> None:
        if task is None:
            return
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _heartbeat_loop(
        self, transport: GatewayTransport, interval_seconds: float
    ) -> None:
        initial_jitter = self._initial_heartbeat_jitter()
        if await self._sleep_or_stop(interval_seconds * initial_jitter):
            return
        while not self._is_stopped():
            wakeup = self._wakeup
            if wakeup is not None and wakeup.is_set():
                return
            if self._awaiting_ack:
                await self._safe_close(transport, 4000)
                if wakeup is not None:
                    wakeup.set()
                return
            try:
                await self._send_json(transport, {"op": 1, "d": self.last_seq})
            except Exception:
                await self._safe_close(transport, 4000)
                if wakeup is not None:
                    wakeup.set()
                return
            self._awaiting_ack = True
            if await self._sleep_or_stop(interval_seconds):
                return

    def _handle_dispatch(self, payload: dict[str, Any]) -> None:
        sequence = payload.get("s")
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            self.last_seq = sequence
        event_name = payload.get("t")
        if not isinstance(event_name, str) or not event_name:
            raise GatewayError(
                self._redact(
                    f"Gateway DISPATCH is missing event type, got {event_name!r}"
                )
            )
        data = payload.get("d")
        if event_name == "READY":
            if not isinstance(data, dict):
                raise GatewayError("Gateway READY dispatch is missing its data object")
            session_id = data.get("session_id")
            if isinstance(session_id, str) and session_id:
                self.session_id = session_id
            resume_url = data.get("resume_gateway_url")
            if resume_url is not None:
                if not isinstance(resume_url, str):
                    raise GatewayError(
                        "Gateway READY resume_gateway_url must be a string, "
                        f"got {type(resume_url).__name__}"
                    )
                parsed = urlsplit(resume_url)
                if parsed.scheme != "wss" or not parsed.netloc:
                    raise GatewayError(
                        self._redact(
                            f"Gateway READY resume_gateway_url {resume_url!r} must be a wss:// URL"
                        )
                    )
                self.resume_gateway_url = resume_url
        self._schedule_handlers(event_name, data)

    def _schedule_handlers(self, event_name: str, data: Any) -> None:
        key = event_name.upper()
        for handler in list(self._handlers.get(key, ())):
            task = asyncio.create_task(self._invoke_handler(handler, data))
            self._in_flight.add(task)
            task.add_done_callback(
                lambda completed, name=key: self._handler_done(completed, name)
            )

    async def _invoke_handler(self, handler: Callable[[Any], Any], data: Any) -> None:
        result = handler(data)
        if inspect.isawaitable(result):
            await result

    def _handler_done(self, task: asyncio.Task[Any], event_name: str) -> None:
        self._in_flight.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            detail = self._redact(f"{type(exc).__name__}: {exc}")
            line = self._redact(
                f"error: gateway handler for {event_name} failed: {detail}"
            )
            self.handler_errors.append(line)
            self._emit_error(line)

    async def _drain_handlers(self) -> None:
        if not self._in_flight:
            return
        pending = set(self._in_flight)
        _, still = await asyncio.wait(pending, timeout=self._drain_timeout)
        if still:
            for task in still:
                task.cancel()
            await asyncio.gather(*still, return_exceptions=True)
