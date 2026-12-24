import unittest

from thevoid.commands import get_bot_profile, sync_bot_profile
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

    def modify_current_user(self, username):
        self.calls.append(("PATCH /users/@me", {"username": username}))
        self.user = {**self.user, "username": username}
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


if __name__ == "__main__":
    unittest.main()
