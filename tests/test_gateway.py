import asyncio
import io
import json
import sys
import unittest
from typing import Any
from unittest import mock

from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.gateway import (
    GatewayClient,
    GatewayConnectionClosed,
    GatewayError,
    WebsocketsTransport,
    normalize_gateway_url,
)

TOKEN = "very-secret-token"


def gateway_bot_response(*, remaining: int = 5, url: str = "wss://gateway.test") -> dict[str, Any]:
    return {
        "url": url,
        "shards": 1,
        "session_start_limit": {
            "total": 1000,
            "remaining": remaining,
            "reset_after": 1000,
            "max_concurrency": 1,
        },
    }


def hello(interval_ms: int = 300000) -> dict[str, Any]:
    return {"op": 10, "d": {"heartbeat_interval": interval_ms}}


def ready(*, session_id: str = "session-1", resume_url: str = "wss://resume.test") -> dict[str, Any]:
    return {
        "op": 0,
        "s": 1,
        "t": "READY",
        "d": {"session_id": session_id, "resume_gateway_url": resume_url},
    }


class FakeClient:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response if response is not None else gateway_bot_response()
        self.error = error
        self.calls = 0

    def get_gateway_bot(self) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


class FakeRand:
    def __init__(self, fraction: float = 0.5, uniforms: list[float] | None = None) -> None:
        self.fraction = fraction
        self.uniforms = list(uniforms or [])
        self.uniform_calls: list[tuple[float, float]] = []
        self.random_calls = 0

    def random(self) -> float:
        self.random_calls += 1
        return self.fraction

    def uniform(self, low: float, high: float) -> float:
        self.uniform_calls.append((low, high))
        if self.uniforms:
            return self.uniforms.pop(0)
        return low + (high - low) * self.fraction


class FastSleep:
    def __init__(self, block_threshold: float = 50.0) -> None:
        self.block_threshold = block_threshold
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        if delay >= self.block_threshold:
            await asyncio.Event().wait()
        else:
            await asyncio.sleep(0)


class BackoffSleep:
    def __init__(self, block_threshold: float = 50.0) -> None:
        self.block_threshold = block_threshold
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        if delay >= self.block_threshold:
            await asyncio.Event().wait()
            return
        self.delays.append(delay)
        await asyncio.sleep(0)


class FakeTransport:
    def __init__(
        self,
        scripts: list[list[Any]],
        *,
        auto_ack: int = 0,
        events: list[str] | None = None,
    ) -> None:
        self.scripts = [list(script) for script in scripts]
        self.connect_urls: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.close_codes: list[int] = []
        self.connection_index = -1
        self.auto_ack = auto_ack
        self.events = events if events is not None else []
        self._queue: asyncio.Queue[Any] | None = None

    async def connect(self, url: str) -> None:
        self.connect_urls.append(url)
        self.connection_index += 1
        self._queue = asyncio.Queue()
        if self.connection_index < len(self.scripts):
            for item in self.scripts[self.connection_index]:
                self._queue.put_nowait(item)

    async def recv(self) -> str:
        if self._queue is None:
            raise AssertionError("recv called before connect")
        item = await self._queue.get()
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return item
        return json.dumps(item)

    async def send(self, data: str) -> None:
        payload = json.loads(data)
        self.sent.append(payload)
        if payload.get("op") == 1 and self.auto_ack > 0:
            self.auto_ack -= 1
            self.push({"op": 11})

    async def close(self, code: int = 1000) -> None:
        self.close_codes.append(code)
        self.events.append(f"close:{code}")

    def push(self, item: Any) -> None:
        if self._queue is not None:
            self._queue.put_nowait(item)

    def sent_ops(self, op: int) -> list[dict[str, Any]]:
        return [payload for payload in self.sent if payload.get("op") == op]


async def wait_until(predicate: Any, timeout: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.001)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def _stop_and_await(self, gateway: GatewayClient, task: asyncio.Task[Any]) -> None:
        gateway.stop()
        await asyncio.wait_for(task, timeout=1.0)

    async def test_identify_uses_intents_zero_and_normalizes_url(self):
        transport = FakeTransport([[hello()]])
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=FakeRand(fraction=0.5),
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 1)
            identify = transport.sent_ops(2)[0]
            self.assertEqual(identify["d"]["intents"], 0)
            self.assertEqual(identify["d"]["token"], TOKEN)
            self.assertEqual(
                transport.connect_urls,
                ["wss://gateway.test/?v=10&encoding=json"],
            )
            await self._stop_and_await(gateway, task)
            self.assertIn(1000, transport.close_codes)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_identify_accepts_configured_intents(self):
        transport = FakeTransport([[hello()]])
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            intents=1 << 1,
            transport=transport,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 1)
            identify = transport.sent_ops(2)[0]
            self.assertEqual(identify["d"]["intents"], 1 << 1)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def test_normalize_gateway_url_without_duplicate_query_params(self):
        self.assertEqual(
            normalize_gateway_url("wss://gateway.discord.gg"),
            "wss://gateway.discord.gg/?v=10&encoding=json",
        )
        self.assertEqual(
            normalize_gateway_url("wss://gateway.discord.gg/?v=10&encoding=json"),
            "wss://gateway.discord.gg/?v=10&encoding=json",
        )
        self.assertEqual(
            normalize_gateway_url("wss://gateway.discord.gg/gw?v=9&encoding=json&foo=bar"),
            "wss://gateway.discord.gg/gw?v=10&encoding=json&foo=bar",
        )
        with self.assertRaises(GatewayError):
            normalize_gateway_url("https://gateway.discord.gg")

    async def test_heartbeat_first_delay_uses_jitter_and_tracks_last_seq(self):
        script = [[hello(50), ready()]]
        transport = FakeTransport(script, auto_ack=10)
        sleep_delays: list[float] = []

        async def recording_sleep(delay: float) -> None:
            sleep_delays.append(delay)
            await asyncio.sleep(delay * 0.05)

        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=FakeRand(fraction=0.2),
            sleep=recording_sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(1)) >= 2)
            heartbeats = transport.sent_ops(1)
            self.assertTrue(all(payload["d"] == 1 for payload in heartbeats))
            self.assertAlmostEqual(sleep_delays[0], 50 / 1000.0 * 0.2)
            await self._stop_and_await(gateway, task)
            self.assertNotIn(4000, transport.close_codes)
            self.assertIn(1000, transport.close_codes)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_server_requested_heartbeat_is_answered_immediately(self):
        transport = FakeTransport([[hello(600000), {"op": 1}]])
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=FakeRand(fraction=0.5),
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(1)) == 1)
            self.assertIsNone(transport.sent_ops(1)[0]["d"])
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_zombie_connection_closes_4000_and_resumes(self):
        scripts = [
            [hello(20), ready(session_id="sess-z", resume_url="wss://resume.test")],
            [hello(600000)],
        ]
        transport = FakeTransport(scripts, auto_ack=0)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=FakeRand(fraction=0.0),
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(6)) == 1)
            self.assertEqual(len(transport.connect_urls), 2)
            self.assertEqual(transport.sent_ops(1)[0]["d"], 1)
            self.assertIn(4000, transport.close_codes)
            self.assertEqual(
                transport.connect_urls[1],
                "wss://resume.test/?v=10&encoding=json",
            )
            resume = transport.sent_ops(6)[0]
            self.assertEqual(
                resume["d"],
                {"token": TOKEN, "session_id": "sess-z", "seq": 1},
            )
            await self._stop_and_await(gateway, task)
            self.assertIn(1000, transport.close_codes)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_dispatch_ready_and_interaction_handlers_sync_and_async(self):
        interaction = {"op": 0, "s": 2, "t": "INTERACTION_CREATE", "d": {"id": "interaction-1"}}
        transport = FakeTransport([[hello(), ready(session_id="sess-1"), interaction]])
        events: list[tuple[str, Any]] = []

        async def async_handler(data: Any) -> None:
            await asyncio.sleep(0)
            events.append(("interaction", data))

        def sync_handler(data: Any) -> None:
            events.append(("ready", data))

        gateway = GatewayClient(FakeClient(), TOKEN, transport=transport)
        gateway.on("READY", sync_handler)
        gateway.on("INTERACTION_CREATE", async_handler)
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(events) == 2)
            self.assertEqual(gateway.session_id, "sess-1")
            self.assertEqual(gateway.resume_gateway_url, "wss://resume.test")
            self.assertEqual(gateway.last_seq, 2)
            self.assertIn(("ready", {"session_id": "sess-1", "resume_gateway_url": "wss://resume.test"}), events)
            self.assertIn(("interaction", {"id": "interaction-1"}), events)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_reconnect_op7_resumes_on_resume_url(self):
        scripts = [
            [hello(), ready(session_id="sess-7"), {"op": 7}],
            [hello(600000)],
        ]
        transport = FakeTransport(scripts)
        gateway = GatewayClient(FakeClient(), TOKEN, transport=transport)
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(6)) == 1)
            self.assertEqual(transport.connect_urls[1], "wss://resume.test/?v=10&encoding=json")
            self.assertEqual(transport.sent_ops(6)[0]["d"]["session_id"], "sess-7")
            self.assertEqual(transport.sent_ops(6)[0]["d"]["seq"], 1)
            self.assertIn(4000, transport.close_codes)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_invalid_session_true_resumes(self):
        scripts = [
            [hello(), ready(session_id="sess-true"), {"op": 9, "d": True}],
            [hello(600000)],
        ]
        transport = FakeTransport(scripts)
        gateway = GatewayClient(FakeClient(), TOKEN, transport=transport)
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(6)) == 1)
            self.assertEqual(transport.sent_ops(6)[0]["d"]["session_id"], "sess-true")
            self.assertEqual(len(transport.sent_ops(2)), 1)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_invalid_session_false_clears_session_waits_jitter_and_identifies_primary(self):
        scripts = [
            [hello(), ready(session_id="sess-false"), {"op": 9, "d": False}],
            [hello(300000)],
        ]
        transport = FakeTransport(scripts)
        sleep = FastSleep(block_threshold=50.0)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=FakeRand(fraction=0.25),
            sleep=sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 2)
            self.assertIsNone(gateway.session_id)
            self.assertIsNone(gateway.last_seq)
            self.assertEqual(
                transport.connect_urls[1],
                "wss://gateway.test/?v=10&encoding=json",
            )
            self.assertIn(2.0, sleep.delays)
            self.assertIn(4000, transport.close_codes)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_close_codes_4007_and_4009_reset_to_identify(self):
        for code in (4007, 4009):
            with self.subTest(code=code):
                scripts = [
                    [hello(), ready(session_id="sess-x"), GatewayConnectionClosed(code=code)],
                    [hello(300000)],
                ]
                transport = FakeTransport(scripts)
                sleep = FastSleep(block_threshold=50.0)
                gateway = GatewayClient(
                    FakeClient(),
                    TOKEN,
                    transport=transport,
                    rand=FakeRand(fraction=0.25),
                    sleep=sleep,
                )
                task = asyncio.create_task(gateway.run())
                try:
                    await wait_until(lambda: len(transport.sent_ops(2)) == 2)
                    self.assertEqual(
                        transport.connect_urls[1],
                        "wss://gateway.test/?v=10&encoding=json",
                    )
                    self.assertIn(2.0, sleep.delays)
                    self.assertEqual(len(transport.sent_ops(6)), 0)
                    await self._stop_and_await(gateway, task)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_fatal_close_codes_raise_immediately_without_retry_and_redact_token(self):
        for code in (4004, 4010, 4011, 4012, 4013, 4014):
            with self.subTest(code=code):
                transport = FakeTransport(
                    [[hello(), GatewayConnectionClosed(code=code, reason=f"bad {TOKEN}")]]
                )
                client = FakeClient()
                gateway = GatewayClient(client, TOKEN, transport=transport)
                with self.assertRaises(GatewayError) as ctx:
                    await gateway.run()
                message = str(ctx.exception)
                self.assertIn(str(code), message)
                self.assertNotIn(TOKEN, message)
                self.assertEqual(client.calls, 1)
                self.assertEqual(len(transport.connect_urls), 1)

    async def test_recoverable_close_uses_truncated_exponential_backoff_full_jitter(self):
        failures = [
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
            GatewayConnectionClosed(code=4000),
        ]
        scripts: list[list[Any]] = [[failure] for failure in failures]
        scripts.append([hello(300000)])
        transport = FakeTransport(scripts)
        sleep = FastSleep(block_threshold=50.0)
        rand = FakeRand(fraction=0.5)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=rand,
            sleep=sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 1)
            ceilings = [high for _, high in rand.uniform_calls[:8]]
            self.assertEqual(ceilings, [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0])
            self.assertEqual(
                [round(delay, 6) for delay in sleep.delays[:8]],
                [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0],
            )
            self.assertEqual(len(transport.connect_urls), 9)
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_session_start_limit_remaining_zero_fails_before_connecting(self):
        response = gateway_bot_response(remaining=0)
        client = FakeClient(response)
        transport = FakeTransport([])
        gateway = GatewayClient(client, TOKEN, transport=transport)
        with self.assertRaises(GatewayError) as ctx:
            await gateway.run()
        self.assertIn("session_start_limit", str(ctx.exception))
        self.assertIn("remaining=0", str(ctx.exception))
        self.assertEqual(transport.connect_urls, [])
        self.assertEqual(client.calls, 1)

    async def test_discovery_rejects_non_wss_url(self):
        response = gateway_bot_response(url="https://gateway.test")
        gateway = GatewayClient(
            FakeClient(response),
            TOKEN,
            transport=FakeTransport([]),
        )
        with self.assertRaises(GatewayError) as ctx:
            await gateway.run()
        self.assertIn("wss://", str(ctx.exception))

    async def test_discovery_retries_transient_network_errors_with_backoff_and_redacts_token(self):
        class FlakyClient:
            def __init__(self) -> None:
                self.calls = 0

            def get_gateway_bot(self) -> dict[str, Any]:
                self.calls += 1
                if self.calls <= 2:
                    raise DiscordAPIError(
                        f"network error: [Errno -3] Temporary failure in name resolution ({TOKEN})",
                        method="GET",
                        path="/gateway/bot",
                    )
                return gateway_bot_response()

        client = FlakyClient()
        transport = FakeTransport([[hello()]])
        sleep = BackoffSleep()
        rand = FakeRand(fraction=0.5)
        stderr = io.StringIO()
        gateway = GatewayClient(
            client,
            TOKEN,
            transport=transport,
            rand=rand,
            sleep=sleep,
            error_stream=stderr,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.connect_urls) == 1)
            self.assertEqual(client.calls, 3)
            self.assertEqual(sleep.delays, [0.5, 1.0])
            warnings = stderr.getvalue()
            self.assertIn("transient network error", warnings)
            self.assertIn("[REDACTED]", warnings)
            self.assertNotIn(TOKEN, warnings)
        finally:
            gateway.stop()
            await asyncio.wait_for(task, timeout=2.0)

    async def test_discovery_stops_cleanly_during_network_retry_backoff(self):
        client = FakeClient(
            error=DiscordAPIError(
                "network error: [Errno -3] Temporary failure in name resolution",
                method="GET",
                path="/gateway/bot",
            )
        )
        transport = FakeTransport([])
        stderr = io.StringIO()
        gateway = GatewayClient(
            client,
            TOKEN,
            transport=transport,
            sleep=FastSleep(block_threshold=0.0),
            error_stream=stderr,
        )
        task = asyncio.create_task(gateway.run())
        await wait_until(lambda: client.calls == 1 and "retrying in" in stderr.getvalue())
        gateway.stop()
        await asyncio.wait_for(task, timeout=2.0)
        self.assertEqual(client.calls, 1)
        self.assertEqual(transport.connect_urls, [])

    async def test_discovery_fails_immediately_on_http_401_without_retry(self):
        client = FakeClient(
            error=DiscordAPIError(
                "401: Unauthorized",
                status=401,
                code=0,
                method="GET",
                path="/gateway/bot",
            )
        )
        transport = FakeTransport([])
        sleep = BackoffSleep()
        gateway = GatewayClient(
            client,
            TOKEN,
            transport=transport,
            sleep=sleep,
        )
        with self.assertRaises(DiscordAPIError) as ctx:
            await gateway.run()
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(client.calls, 1)
        self.assertEqual(sleep.delays, [])
        self.assertEqual(transport.connect_urls, [])

    async def test_missing_websockets_dependency_is_actionable_gateway_error(self):
        transport = WebsocketsTransport()
        with mock.patch.dict(sys.modules, {"websockets": None}):
            with self.assertRaises(GatewayError) as ctx:
                await transport.connect("wss://gateway.test/?v=10&encoding=json")
        message = str(ctx.exception)
        self.assertIn("pip install 'theVoid[daemon]'", message)

    async def test_backoff_grows_after_identify_until_dispatch_resets_it(self):
        scripts = [
            [hello(), GatewayConnectionClosed(code=4000)],
            [hello(), GatewayConnectionClosed(code=4000)],
            [hello(), GatewayConnectionClosed(code=4000)],
            [hello(), ready(session_id="sess-reset"), GatewayConnectionClosed(code=4000)],
            [hello(300000)],
        ]
        transport = FakeTransport(scripts)
        sleep = BackoffSleep()
        rand = FakeRand(fraction=0.5)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=rand,
            sleep=sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(
                lambda: len(transport.connect_urls) == 5
                and len(transport.sent_ops(6)) == 1
            )
            ceilings = [high for _, high in rand.uniform_calls]
            self.assertEqual(ceilings, [1.0, 2.0, 4.0, 1.0])
            self.assertEqual(sleep.delays, [0.5, 1.0, 2.0, 0.5])
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_backoff_resets_after_heartbeat_ack(self):
        scripts = [
            [hello(), GatewayConnectionClosed(code=4000)],
            [hello(), {"op": 11}, GatewayConnectionClosed(code=4000)],
            [hello(300000)],
        ]
        transport = FakeTransport(scripts)
        sleep = BackoffSleep()
        rand = FakeRand(fraction=0.5)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=rand,
            sleep=sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 3)
            ceilings = [high for _, high in rand.uniform_calls]
            self.assertEqual(ceilings, [1.0, 1.0])
            self.assertEqual(sleep.delays, [0.5, 0.5])
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_transport_oserror_is_retried_as_recoverable(self):
        scripts = [
            [OSError("temporary network failure")],
            [hello(300000)],
        ]
        transport = FakeTransport(scripts)
        sleep = BackoffSleep()
        rand = FakeRand(fraction=0.5)
        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            rand=rand,
            sleep=sleep,
        )
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(transport.sent_ops(2)) == 1)
            self.assertEqual([high for _, high in rand.uniform_calls], [1.0])
            self.assertEqual(sleep.delays, [0.5])
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_unexpected_programming_error_is_not_swallowed(self):
        class BrokenTransport(FakeTransport):
            async def connect(self, url: str) -> None:
                raise AttributeError("unexpected bug")

        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=BrokenTransport([]),
        )
        with self.assertRaises(AttributeError):
            await gateway.run()

    async def test_handler_error_is_redacted_logged_and_bounded(self):
        stream = io.StringIO()
        transport = FakeTransport([[hello(), ready()]])
        calls = 0

        async def failing_handler(data: Any) -> None:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)
            raise RuntimeError(f"boom {TOKEN}")

        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            error_stream=stream,
        )
        for _ in range(105):
            gateway.on("READY", failing_handler)
        task = asyncio.create_task(gateway.run())
        try:
            await wait_until(lambda: len(stream.getvalue().splitlines()) == 105)
            self.assertEqual(calls, 105)
            self.assertEqual(gateway.handler_errors.maxlen, 100)
            self.assertEqual(len(gateway.handler_errors), 100)
            self.assertIn(
                "error: gateway handler for READY failed",
                gateway.handler_errors[-1],
            )
            self.assertNotIn(TOKEN, " ".join(gateway.handler_errors))
            self.assertIn(
                "error: gateway handler for READY failed",
                stream.getvalue(),
            )
            self.assertNotIn(TOKEN, stream.getvalue())
            await self._stop_and_await(gateway, task)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_clean_shutdown_drains_in_flight_handlers_then_closes_1000(self):
        events: list[str] = []
        transport = FakeTransport([[hello(), ready()]], events=events)
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(data: Any) -> None:
            started.set()
            await release.wait()
            events.append("handler-done")

        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            drain_timeout=1.0,
        )
        gateway.on("READY", slow_handler)
        task = asyncio.create_task(gateway.run())
        try:
            await asyncio.wait_for(started.wait(), timeout=1.0)
            gateway.stop()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            release.set()
            await asyncio.wait_for(task, timeout=1.0)
            self.assertIn("handler-done", events)
            self.assertLess(events.index("handler-done"), events.index("close:1000"))
            self.assertEqual(transport.close_codes[-1], 1000)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_clean_shutdown_bounds_handler_drain_timeout(self):
        transport = FakeTransport([[hello(), ready()]])
        started = asyncio.Event()

        async def stuck_handler(data: Any) -> None:
            started.set()
            await asyncio.Event().wait()

        gateway = GatewayClient(
            FakeClient(),
            TOKEN,
            transport=transport,
            drain_timeout=0.05,
        )
        gateway.on("READY", stuck_handler)
        task = asyncio.create_task(gateway.run())
        try:
            await asyncio.wait_for(started.wait(), timeout=1.0)
            gateway.stop()
            await asyncio.wait_for(task, timeout=1.0)
            self.assertEqual(transport.close_codes[-1], 1000)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class DiscordGatewayBotTests(unittest.TestCase):
    def test_get_gateway_bot_returns_dict(self):
        client = DiscordClient(TOKEN)
        payload = gateway_bot_response()
        with mock.patch.object(client, "request", return_value=payload) as request:
            self.assertEqual(client.get_gateway_bot(), payload)
        request.assert_called_once_with("GET", "/gateway/bot")

    def test_get_gateway_bot_rejects_non_dict(self):
        client = DiscordClient(TOKEN)
        with mock.patch.object(client, "request", return_value=["not", "a", "dict"]):
            with self.assertRaises(DiscordAPIError) as ctx:
                client.get_gateway_bot()
        self.assertIn("JSON object", str(ctx.exception))
        self.assertEqual(ctx.exception.path, "/gateway/bot")


if __name__ == "__main__":
    unittest.main()
