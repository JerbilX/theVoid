import base64
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.changelog_log import bot_profile_changes
from thevoid.commands import (
    get_bot_profile,
    render_bot_profile,
    sync_bot_profile,
)
from thevoid.config import ConfigError


class FakeProfileClient:
    def __init__(self):
        self.calls = []
        self.user = {"id": "bot1", "username": "thevoid_bot"}
        self.application = {"id": "app1", "name": "theVoid"}
        self.member = {"nick": "theVoid"}

    def get_current_user(self):
        self.calls.append(("GET /users/@me", None))
        return self.user

    def get_current_application(self):
        self.calls.append(("GET /applications/@me", None))
        return self.application

    def get_guild_member(self, guild_id, user_id):
        self.calls.append((f"GET /guilds/{guild_id}/members/{user_id}", None))
        return self.member

    def modify_current_user(self, username=None, *, avatar=None):
        payload = {}
        if username is not None:
            payload["username"] = username
            self.user = {**self.user, "username": username}
        if avatar is not None:
            payload["avatar"] = avatar
            self.user = {**self.user, "avatar": "avatar-hash-1"}
        self.calls.append(("PATCH /users/@me", payload))
        return self.user

    def modify_current_application(self, *, name=None, install_params=None):
        self.calls.append(("PATCH /applications/@me", {"name": name, "install_params": install_params}))
        if name is not None:
            self.application = {**self.application, "name": name}
        return self.application

    def modify_current_member(self, guild_id, nick):
        self.calls.append((f"PATCH /guilds/{guild_id}/members/@me", {"nick": nick}))
        self.member = {**self.member, "nick": nick}
        return self.member


class BotProfileTests(unittest.TestCase):
    def test_get_bot_profile_queries_three_surfaces(self):
        client = FakeProfileClient()
        profile = get_bot_profile(client, "guild1")
        self.assertEqual(
            profile,
            {
                "username": "thevoid_bot",
                "application_name": "theVoid",
                "nick": "theVoid",
            },
        )
        self.assertEqual(
            [call[0] for call in client.calls],
            [
                "GET /users/@me",
                "GET /applications/@me",
                "GET /guilds/guild1/members/bot1",
            ],
        )

    def test_get_bot_profile_rejects_invalid_user_response(self):
        client = FakeProfileClient()
        client.user = ["not", "an", "object"]
        with self.assertRaisesRegex(ConfigError, "GET /users/@me.*expected a JSON object") as ctx:
            get_bot_profile(client, "guild1")
        self.assertIn("list", str(ctx.exception))
        self.assertEqual([call[0] for call in client.calls], ["GET /users/@me"])
        self.assertFalse(any("/members/@me" in call[0] for call in client.calls))

    def test_get_bot_profile_rejects_missing_or_empty_user_id(self):
        for bad_user in ({"username": "thevoid_bot"}, {"id": ""}, {"id": "   "}, {"id": None}):
            with self.subTest(user=bad_user):
                client = FakeProfileClient()
                client.user = bad_user
                with self.assertRaisesRegex(
                    ConfigError, "GET /users/@me.*missing or invalid 'id'"
                ) as ctx:
                    get_bot_profile(client, "guild1")
                self.assertIn("guild1", str(ctx.exception))
                self.assertEqual([call[0] for call in client.calls], ["GET /users/@me"])
                self.assertFalse(any("/members/@me" in call[0] for call in client.calls))

    def test_get_bot_profile_rejects_invalid_application_or_member_response(self):
        for field, value in (("application", ["bad"]), ("member", ["bad"])):
            with self.subTest(field=field):
                client = FakeProfileClient()
                setattr(client, field, value)
                with self.assertRaisesRegex(ConfigError, "unexpected response shapes"):
                    get_bot_profile(client, "guild1")
                self.assertFalse(any("/members/@me" in call[0] for call in client.calls))

    def test_sync_bot_profile_patches_three_surfaces(self):
        client = FakeProfileClient()
        profile = sync_bot_profile(
            client,
            "guild1",
            username="new_bot",
            application_name="NewApp",
            nick="NewNick",
        )
        self.assertEqual(profile["username"], "new_bot")
        self.assertEqual(profile["application_name"], "NewApp")
        self.assertEqual(profile["nick"], "NewNick")
        self.assertEqual(
            client.calls,
            [
                ("PATCH /users/@me", {"username": "new_bot"}),
                (
                    "PATCH /applications/@me",
                    {"name": "NewApp", "install_params": None},
                ),
                ("PATCH /guilds/guild1/members/@me", {"nick": "NewNick"}),
            ],
        )

    def test_sync_requires_at_least_one_target(self):
        client = FakeProfileClient()
        with self.assertRaisesRegex(ConfigError, "requires at least one target"):
            sync_bot_profile(client, "guild1")

    def test_sync_bot_profile_avatar_only_and_supported_formats(self):
        payload_bytes = b"\x89PNG\r\n\x1a\nfake"
        expected_b64 = base64.b64encode(payload_bytes).decode("ascii")
        cases = (
            (".png", "image/png"),
            (".jpg", "image/jpeg"),
            (".jpeg", "image/jpeg"),
            (".gif", "image/gif"),
            (".webp", "image/webp"),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            for ext, mime in cases:
                with self.subTest(ext=ext):
                    avatar_file = Path(tmpdir) / f"bot{ext}"
                    avatar_file.write_bytes(payload_bytes)
                    client = FakeProfileClient()
                    profile = sync_bot_profile(
                        client, "guild1", avatar_path=str(avatar_file)
                    )
                    self.assertEqual(profile["avatar"], "avatar-hash-1")
                    self.assertEqual(
                        client.calls,
                        [
                            (
                                "PATCH /users/@me",
                                {"avatar": f"data:{mime};base64,{expected_b64}"},
                            )
                        ],
                    )
                    self.assertIn("avatar: avatar-hash-1", render_bot_profile(profile))

    def test_sync_bot_profile_avatar_combined_with_other_fields(self):
        raw = b"avatar-bytes"
        expected_uri = f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}"
        with tempfile.TemporaryDirectory() as tmpdir:
            avatar_file = Path(tmpdir) / "logo.PNG"
            avatar_file.write_bytes(raw)
            client = FakeProfileClient()
            profile = sync_bot_profile(
                client,
                "guild1",
                username="new_bot",
                application_name="NewApp",
                nick="NewNick",
                avatar_path=str(avatar_file),
            )
            self.assertEqual(profile["avatar"], "avatar-hash-1")
            self.assertEqual(
                client.calls,
                [
                    (
                        "PATCH /users/@me",
                        {"username": "new_bot", "avatar": expected_uri},
                    ),
                    (
                        "PATCH /applications/@me",
                        {"name": "NewApp", "install_params": None},
                    ),
                    ("PATCH /guilds/guild1/members/@me", {"nick": "NewNick"}),
                ],
            )
            self.assertIn(
                "avatar='avatar-hash-1'",
                bot_profile_changes("en", profile),
            )
            self.assertIn(
                "avatar='avatar-hash-1'",
                bot_profile_changes("es", profile),
            )

    def test_sync_bot_profile_rejects_invalid_avatar_before_http(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "missing.png"
            unsupported = Path(tmpdir) / "notes.txt"
            unsupported.write_text("hello", encoding="utf-8")
            empty = Path(tmpdir) / "empty.png"
            empty.write_bytes(b"")
            subdir = Path(tmpdir) / "folder.png"
            subdir.mkdir()

            cases = (
                ("   ", "non-empty"),
                (str(missing), "not found"),
                (str(subdir), "not a regular file"),
                (str(unsupported), "unsupported avatar format"),
                (str(empty), "empty"),
            )
            for path, pattern in cases:
                with self.subTest(path=path):
                    client = FakeProfileClient()
                    with self.assertRaisesRegex(ConfigError, pattern):
                        sync_bot_profile(client, "guild1", avatar_path=path)
                    self.assertEqual(client.calls, [])

            oversized = Path(tmpdir) / "huge.png"
            oversized.write_bytes(b"12345")
            client = FakeProfileClient()
            with mock.patch("thevoid.commands._MAX_AVATAR_BYTES", 4):
                with self.assertRaisesRegex(ConfigError, "exceeds maximum size"):
                    sync_bot_profile(client, "guild1", avatar_path=str(oversized))
            self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
