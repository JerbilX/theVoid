import unittest

from thevoid.channels import ChannelError, grant_access, revoke_access
from thevoid.permissions import BOT_OVERWRITE_ALLOW, SEND_MESSAGES, VIEW_CHANNEL


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if str(overwrite["id"]) == str(target_id) and int(overwrite["type"]) == target_type:
            return overwrite
    return None


class FakeAccessClient:
    def __init__(self, overwrites=None):
        self.calls = []
        self.channel = {
            "id": "chan1",
            "guild_id": "guild1",
            "type": 0,
            "name": "room",
            "permission_overwrites": overwrites or [],
        }

    def get_current_user(self):
        return {"id": "bot1"}

    def get_channel(self, channel_id):
        self.calls.append(("GET", channel_id, None))
        return dict(self.channel)

    def modify_channel(self, channel_id, payload):
        self.calls.append(("PATCH", channel_id, payload))
        self.channel["permission_overwrites"] = payload["permission_overwrites"]
        return {"id": channel_id, **payload}


class AccessTests(unittest.TestCase):
    def test_grant_denies_everyone_allows_bot_and_invited_users(self):
        client = FakeAccessClient(
            overwrites=[
                {"id": "roleX", "type": 0, "allow": str(SEND_MESSAGES), "deny": "0"},
                {
                    "id": "user1",
                    "type": 1,
                    "allow": str(SEND_MESSAGES),
                    "deny": str(VIEW_CHANNEL),
                },
            ]
        )
        grant_access(client, channel_id="chan1", user_ids=["user1", "user2"])
        self.assertEqual(len(client.calls), 2)
        method, channel_id, payload = client.calls[1]
        self.assertEqual((method, channel_id), ("PATCH", "chan1"))
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & VIEW_CHANNEL, 0)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertEqual(int(bot["allow"]), BOT_OVERWRITE_ALLOW)
        user1 = overwrite_for(overwrites, "user1", 1)
        self.assertEqual(int(user1["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(user1["allow"]) & SEND_MESSAGES, SEND_MESSAGES)
        self.assertEqual(int(user1["deny"]) & VIEW_CHANNEL, 0)
        user2 = overwrite_for(overwrites, "user2", 1)
        self.assertEqual(int(user2["allow"]), VIEW_CHANNEL)
        self.assertIsNotNone(overwrite_for(overwrites, "roleX", 0))

    def test_grant_requires_users(self):
        client = FakeAccessClient()
        with self.assertRaisesRegex(ChannelError, "at least one user"):
            grant_access(client, channel_id="chan1", user_ids=[])
        self.assertEqual(client.calls, [])

    def test_revoke_removes_view_channel_and_preserves_other_permissions(self):
        client = FakeAccessClient(
            overwrites=[
                {"id": "guild1", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                {"id": "bot1", "type": 1, "allow": str(BOT_OVERWRITE_ALLOW), "deny": "0"},
                {"id": "user1", "type": 1, "allow": str(VIEW_CHANNEL), "deny": "0"},
                {
                    "id": "user2",
                    "type": 1,
                    "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                    "deny": "0",
                },
            ]
        )
        revoke_access(client, channel_id="chan1", user_ids=["user1", "user2", "missing"])
        _, _, payload = client.calls[1]
        overwrites = payload["permission_overwrites"]
        self.assertIsNone(overwrite_for(overwrites, "user1", 1))
        user2 = overwrite_for(overwrites, "user2", 1)
        self.assertIsNotNone(user2)
        self.assertEqual(int(user2["allow"]), SEND_MESSAGES)
        self.assertEqual(int(user2["allow"]) & VIEW_CHANNEL, 0)
        self.assertIsNone(overwrite_for(overwrites, "missing", 1))
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertEqual(int(bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)

    def test_revoke_enforces_restricted_invariants_when_missing(self):
        client = FakeAccessClient(
            overwrites=[
                {"id": "user1", "type": 1, "allow": str(VIEW_CHANNEL), "deny": "0"},
            ]
        )
        revoke_access(client, channel_id="chan1", user_ids=["user1"])
        _, _, payload = client.calls[1]
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertIsNotNone(overwrite_for(overwrites, "bot1", 1))
        self.assertIsNone(overwrite_for(overwrites, "user1", 1))

    def test_revoke_requires_users(self):
        client = FakeAccessClient()
        with self.assertRaisesRegex(ChannelError, "at least one user"):
            revoke_access(client, channel_id="chan1", user_ids=[])
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
