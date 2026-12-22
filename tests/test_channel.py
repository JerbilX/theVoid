import unittest
from pathlib import Path

from thevoid.channels import (
    ChannelError,
    apply_mark_to_topic,
    create_managed_channel,
    mark_managed_channel,
    notice_text,
    parse_topic_mark,
)
from thevoid.config import Manifest
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW as EXPECTED_BOT_ALLOW,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


def make_manifest(locale="en", guild_id="guild1"):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="app1",
        owner_id="owner",
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
    )


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if str(overwrite["id"]) == str(target_id) and int(overwrite["type"]) == target_type:
            return overwrite
    return None


class FakeChannelClient:
    def __init__(self):
        self.created = []
        self.messages = []
        self.pinned = []
        self.modified = []
        self.channel = {
            "id": "chan1",
            "guild_id": "guild1",
            "type": 0,
            "name": "roleplay",
            "topic": None,
            "permission_overwrites": [],
        }

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def create_channel(self, guild_id, payload):
        self.created.append((guild_id, payload))
        return {
            "id": "chan1",
            "name": payload["name"],
            "type": payload.get("type"),
            "topic": payload.get("topic"),
            "permission_overwrites": payload.get("permission_overwrites", []),
        }

    def create_message(self, channel_id, content):
        self.messages.append((channel_id, content))
        return {"id": f"msg{len(self.messages)}"}

    def pin_message(self, channel_id, message_id):
        self.pinned.append((channel_id, message_id))

    def get_channel(self, channel_id):
        return dict(self.channel)

    def modify_channel(self, channel_id, payload):
        self.modified.append((channel_id, payload))
        return {**self.channel, **payload, "id": channel_id}


class ChannelCreationTests(unittest.TestCase):
    def test_text_channel_gets_dual_mark_ic_en_and_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="en"),
            name="roleplay",
            mark="ic",
            topic="Sala de rol",
        )
        guild_id, payload = client.created[0]
        self.assertEqual(guild_id, "guild1")
        self.assertEqual(payload["type"], 0)
        self.assertEqual(payload["topic"], "[IC] Sala de rol")
        bot_overwrite = overwrite_for(payload["permission_overwrites"], "bot1", 1)
        self.assertIsNotNone(bot_overwrite)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        self.assertEqual(int(bot_overwrite["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(len(client.messages), 1)
        self.assertEqual(client.messages[0][0], "chan1")
        self.assertIn("[IC]", client.messages[0][1])
        self.assertIn("In-Character", client.messages[0][1])
        self.assertEqual(client.pinned, [("chan1", "msg1")])

    def test_ooc_channel_uses_spanish_notice_for_es_locale(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="es"),
            name="coord",
            mark="ooc",
            topic="Coordinación",
        )
        _, payload = client.created[0]
        self.assertEqual(payload["topic"], "[OOC] Coordinación")
        notice = client.messages[0][1]
        self.assertIn("[OOC]", notice)
        self.assertIn("Solo coordinación", notice)
        self.assertNotIn("Coordination only", notice)

    def test_restricted_channel_denies_everyone_allows_users_and_bot(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(),
            name="private",
            mark="ic",
            restricted=True,
            allow_user_ids=["user1", "user2"],
        )
        _, payload = client.created[0]
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & VIEW_CHANNEL, 0)
        bot_overwrite = overwrite_for(overwrites, "bot1", 1)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        for user_id in ("user1", "user2"):
            user_overwrite = overwrite_for(overwrites, user_id, 1)
            self.assertIsNotNone(user_overwrite)
            self.assertEqual(int(user_overwrite["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
            self.assertEqual(int(user_overwrite["deny"]) & VIEW_CHANNEL, 0)

    def test_category_is_explicitly_marked_and_has_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(),
            name="historias",
            mark="ooc",
            channel_type="category",
            restricted=True,
        )
        _, payload = client.created[0]
        self.assertEqual(payload["type"], 4)
        self.assertEqual(payload["name"], "[OOC] historias")
        self.assertNotIn("topic", payload)
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "guild1", 0))
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])

    def test_category_with_parent_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "cannot have a parent"):
            create_managed_channel(
                client,
                make_manifest(),
                name="cat",
                mark="ic",
                channel_type="category",
                category_id="parent1",
            )

    def test_missing_guild_id_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "guild_id"):
            create_managed_channel(
                client,
                make_manifest(guild_id=None),
                name="roleplay",
                mark="ic",
            )

    def test_invalid_mark_or_locale_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "invalid mark"):
            create_managed_channel(client, make_manifest(), name="x", mark="neutral")
        self.assertEqual(client.created, [])
        with self.assertRaisesRegex(ChannelError, "unsupported locale"):
            notice_text("fr", "ic")


class MarkUpdateTests(unittest.TestCase):
    def test_mark_existing_text_channel_preserves_overwrites_and_injects_bot(self):
        client = FakeChannelClient()
        client.channel["topic"] = "[OOC] old topic"
        client.channel["permission_overwrites"] = [
            {"id": "roleX", "type": 0, "allow": str(SEND_MESSAGES), "deny": "0"}
        ]
        mark_managed_channel(
            client,
            make_manifest(locale="en"),
            channel_id="chan1",
            mark="ic",
        )
        channel_id, payload = client.modified[0]
        self.assertEqual(channel_id, "chan1")
        self.assertEqual(payload["topic"], "[IC] old topic")
        overwrites = payload["permission_overwrites"]
        self.assertIsNotNone(overwrite_for(overwrites, "roleX", 0))
        self.assertIsNotNone(overwrite_for(overwrites, "bot1", 1))
        self.assertEqual(client.pinned, [("chan1", "msg1")])
        self.assertIn("[IC]", client.messages[0][1])

    def test_mark_category_updates_tagged_name_and_bot_overwrite(self):
        client = FakeChannelClient()
        client.channel["type"] = 4
        client.channel["name"] = "historias"
        mark_managed_channel(
            client,
            make_manifest(),
            channel_id="chan1",
            mark="ooc",
        )
        _, payload = client.modified[0]
        self.assertEqual(payload["name"], "[OOC] historias")
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))
        self.assertEqual(client.messages, [])

    def test_topic_mark_helpers(self):
        self.assertEqual(apply_mark_to_topic("ic", "[OOC] story"), "[IC] story")
        self.assertEqual(apply_mark_to_topic("ooc", "[OOC]"), "[OOC]")
        self.assertEqual(parse_topic_mark("[IC] hello"), "ic")
        self.assertEqual(parse_topic_mark("[OOC] hi"), "ooc")
        self.assertIsNone(parse_topic_mark("plain"))


if __name__ == "__main__":
    unittest.main()
