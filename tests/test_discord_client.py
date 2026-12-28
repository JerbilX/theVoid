import io
import json
import unittest
import urllib.error
from email.message import Message

from thevoid.discord_client import DiscordAPIError, DiscordClient


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (dict, list)):
            self._data = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, bytes):
            self._data = payload
        else:
            self._data = str(payload).encode("utf-8")
        self.closed = False

    def read(self):
        return self._data

    def close(self):
        self.closed = True


def make_http_error(url, code, message, *, body=b"", headers=None):
    return urllib.error.HTTPError(
        url,
        code,
        message,
        Message(headers or {}),
        io.BytesIO(body),
    )


class FakeUrlopen:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class DiscordClientTests(unittest.TestCase):
    def test_get_current_application_sets_bot_auth_header(self):
        opener = FakeUrlopen([FakeResponse({"id": "app1", "name": "theVoid"})])
        client = DiscordClient("secret-token", urlopen=opener)
        result = client.get_current_application()
        self.assertEqual(result["id"], "app1")
        sent = opener.requests[0]
        self.assertEqual(sent.get_method(), "GET")
        self.assertEqual(sent.full_url, "https://discord.com/api/v10/applications/@me")
        self.assertEqual(sent.get_header("Authorization"), "Bot secret-token")
        self.assertIn("theVoid", sent.get_header("User-agent"))

    def test_retries_on_429_using_retry_after_header(self):
        error = make_http_error(
            "https://discord.com/api/v10/applications/@me",
            429,
            "Too Many Requests",
            headers={"Retry-After": "1.25"},
            body=json.dumps({"message": "You are being rate limited", "retry_after": 1.25}).encode(),
        )
        opener = FakeUrlopen([error, FakeResponse({"id": "app1"})])
        sleeps = []
        client = DiscordClient("tok", urlopen=opener, sleep=sleeps.append, max_retries=2)
        self.assertEqual(client.get_current_application()["id"], "app1")
        self.assertEqual(sleeps, [1.25])
        self.assertEqual(len(opener.requests), 2)

    def test_retries_on_429_using_body_retry_after_and_exhausts(self):
        body = json.dumps({"message": "rate limited", "retry_after": 0.5}).encode()
        errors = [
            make_http_error("https://x", 429, "rate", body=body) for _ in range(3)
        ]
        opener = FakeUrlopen(errors)
        sleeps = []
        client = DiscordClient("tok", urlopen=opener, sleep=sleeps.append, max_retries=2)
        with self.assertRaises(DiscordAPIError) as ctx:
            client.get_current_user()
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("rate limit exceeded", str(ctx.exception))
        self.assertEqual(sleeps, [0.5, 0.5])

    def test_http_error_is_actionable_and_does_not_leak_token(self):
        error = make_http_error(
            "https://discord.com/api/v10/guilds/1",
            403,
            "Forbidden",
            body=b'{"message":"Missing Access","code":50001}',
        )
        opener = FakeUrlopen([error])
        client = DiscordClient("super-secret-token", urlopen=opener)
        with self.assertRaises(DiscordAPIError) as ctx:
            client.get_guild("1")
        message = str(ctx.exception)
        self.assertIn("HTTP 403", message)
        self.assertIn("Missing Access", message)
        self.assertIn("discord_code=50001", message)
        self.assertIn("Privileged Gateway Intents", message)
        self.assertNotIn("super-secret-token", message)

    def test_network_error_is_fail_loud(self):
        opener = FakeUrlopen([urllib.error.URLError("dns failure")])
        client = DiscordClient("tok", urlopen=opener)
        with self.assertRaises(DiscordAPIError) as ctx:
            client.get_current_user()
        self.assertIn("network error", str(ctx.exception))

    def test_guild_members_pagination_uses_after(self):
        page1 = [{"user": {"id": "1"}}, {"user": {"id": "2"}}]
        page2 = [{"user": {"id": "3"}}]
        opener = FakeUrlopen([FakeResponse(page1), FakeResponse(page2)])
        client = DiscordClient("tok", urlopen=opener)
        members = client.get_guild_members("g1", limit=2)
        self.assertEqual([m["user"]["id"] for m in members], ["1", "2", "3"])
        self.assertIn("after=2", opener.requests[1].full_url)

    def test_create_and_modify_guild_role_endpoints(self):
        opener = FakeUrlopen(
            [
                FakeResponse({"id": "55", "name": "initiate", "permissions": "0"}),
                FakeResponse({"id": "55", "name": "initiate", "permissions": "0"}),
            ]
        )
        client = DiscordClient("tok", urlopen=opener)
        created = client.create_guild_role("guild1", {"name": "initiate", "permissions": "0"})
        self.assertEqual(created["id"], "55")
        client.modify_guild_role("guild1", "55", {"permissions": "0"})
        posts = opener.requests[0]
        patches = opener.requests[1]
        self.assertEqual(posts.get_method(), "POST")
        self.assertEqual(posts.full_url, "https://discord.com/api/v10/guilds/guild1/roles")
        self.assertEqual(patches.get_method(), "PATCH")
        self.assertEqual(
            patches.full_url, "https://discord.com/api/v10/guilds/guild1/roles/55"
        )

    def test_modify_current_application_install_params_payload(self):
        opener = FakeUrlopen([FakeResponse({"id": "app1"})])
        client = DiscordClient("tok", urlopen=opener)
        client.modify_current_application(
            install_params={"scopes": ["bot", "applications.commands"], "permissions": "1"}
        )
        sent = opener.requests[0]
        self.assertEqual(sent.get_method(), "PATCH")
        payload = json.loads(sent.data.decode("utf-8"))
        self.assertEqual(payload["install_params"]["scopes"], ["bot", "applications.commands"])

    def test_get_guild_member_uses_numeric_user_id_path(self):
        opener = FakeUrlopen([FakeResponse({"nick": "theVoid"})])
        client = DiscordClient("tok", urlopen=opener)
        member = client.get_guild_member("g1", "123456789012345678")
        self.assertEqual(member["nick"], "theVoid")
        sent = opener.requests[0]
        self.assertEqual(sent.get_method(), "GET")
        self.assertEqual(
            sent.full_url,
            "https://discord.com/api/v10/guilds/g1/members/123456789012345678",
        )
        self.assertNotIn("/members/@me", sent.full_url)
        self.assertFalse(hasattr(client, "get_current_member"))

    def test_unpin_message_uses_pins_delete_endpoint(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient("tok", urlopen=opener)
        client.unpin_message("chan1", "msg2")
        sent = opener.requests[0]
        self.assertEqual(sent.get_method(), "DELETE")
        self.assertEqual(
            sent.full_url, "https://discord.com/api/v10/channels/chan1/pins/msg2"
        )

    def test_unpin_message_rejects_empty_ids(self):
        opener = FakeUrlopen([])
        client = DiscordClient("tok", urlopen=opener)
        with self.assertRaisesRegex(ValueError, "channel_id"):
            client.unpin_message("", "msg2")
        with self.assertRaisesRegex(ValueError, "message_id"):
            client.unpin_message("chan1", "  ")
        self.assertEqual(opener.requests, [])

    def test_modify_current_user_supports_username_and_avatar(self):
        avatar_uri = "data:image/png;base64,iVBORw0KGgo="
        opener = FakeUrlopen(
            [
                FakeResponse({"id": "bot1", "username": "new_bot"}),
                FakeResponse({"id": "bot1", "avatar": "hash123"}),
                FakeResponse({"id": "bot1", "username": "both_bot", "avatar": "hash456"}),
            ]
        )
        client = DiscordClient("tok", urlopen=opener)
        client.modify_current_user("new_bot")
        client.modify_current_user(avatar=avatar_uri)
        client.modify_current_user("both_bot", avatar=avatar_uri)

        self.assertEqual(len(opener.requests), 3)
        for req in opener.requests:
            self.assertEqual(req.get_method(), "PATCH")
            self.assertEqual(req.full_url, "https://discord.com/api/v10/users/@me")
        self.assertEqual(
            json.loads(opener.requests[0].data.decode("utf-8")),
            {"username": "new_bot"},
        )
        self.assertEqual(
            json.loads(opener.requests[1].data.decode("utf-8")),
            {"avatar": avatar_uri},
        )
        self.assertEqual(
            json.loads(opener.requests[2].data.decode("utf-8")),
            {"username": "both_bot", "avatar": avatar_uri},
        )

    def test_thread_read_endpoints_and_validation(self):
        opener = FakeUrlopen(
            [
                FakeResponse({"threads": []}),
                FakeResponse({"threads": [], "has_more": False}),
                FakeResponse({"threads": [], "has_more": False}),
            ]
        )
        client = DiscordClient("tok", urlopen=opener)
        self.assertEqual(client.get_active_guild_threads("guild1"), {"threads": []})
        self.assertEqual(
            client.get_archived_public_threads("forum1", limit=50),
            {"threads": [], "has_more": False},
        )
        self.assertEqual(
            client.get_archived_public_threads(
                "forum1", before="2024-01-01T00:00:00+00:00", limit=100
            ),
            {"threads": [], "has_more": False},
        )
        self.assertEqual(
            opener.requests[0].full_url,
            "https://discord.com/api/v10/guilds/guild1/threads/active",
        )
        self.assertEqual(
            opener.requests[1].full_url,
            "https://discord.com/api/v10/channels/forum1/threads/archived/public"
            "?limit=50",
        )
        self.assertIn(
            "before=2024-01-01T00%3A00%3A00%2B00%3A00",
            opener.requests[2].full_url,
        )
        with self.assertRaises(ValueError):
            client.get_active_guild_threads("")
        with self.assertRaises(ValueError):
            client.get_archived_public_threads("forum1", limit=0)
        with self.assertRaises(ValueError):
            client.get_archived_public_threads("forum1", limit=101)

    def test_modify_current_user_rejects_invalid_arguments(self):
        opener = FakeUrlopen([])
        client = DiscordClient("tok", urlopen=opener)
        with self.assertRaisesRegex(ValueError, "requires username or avatar"):
            client.modify_current_user()
        with self.assertRaisesRegex(ValueError, "username must be a non-empty"):
            client.modify_current_user("   ")
        with self.assertRaisesRegex(ValueError, "data:image/"):
            client.modify_current_user(avatar="https://example.com/a.png")
        self.assertEqual(opener.requests, [])


if __name__ == "__main__":
    unittest.main()
