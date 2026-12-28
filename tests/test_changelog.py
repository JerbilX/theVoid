import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.changelog import CHANGELOG_BOT_ALLOW, ensure_changelog_channel
from thevoid.channel_core import ChannelError, notice_text, parse_topic_mark
from thevoid.cli import main
from thevoid.config import Manifest, load_manifest
from thevoid.permissions import (
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


def make_manifest(
    *,
    locale="en",
    guild_id="100",
    owner_id="owner1",
    changelog_channel_id=None,
    path=None,
):
    return Manifest(
        path=path or Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="200",
        owner_id=owner_id,
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        changelog_channel_id=changelog_channel_id,
    )


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if (
            str(overwrite["id"]) == str(target_id)
            and int(overwrite["type"]) == target_type
        ):
            return overwrite
    return None


class FakeChangelogClient:
    def __init__(self, channels=None):
        self.channels = list(channels or [])
        self.created = []
        self.modified = []
        self.messages = []
        self.pinned = []
        self.unpinned = []
        self.pinned_messages = {}
        self.messages_by_id = {}
        self.next_channel_id = "900000000000000001"

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def get_guild_channels(self, guild_id):
        return list(self.channels)

    def get_channel(self, channel_id):
        for channel in self.channels:
            if str(channel.get("id")) == str(channel_id):
                return dict(channel)
        return dict(self.channel) if getattr(self, "channel", None) else None

    def create_channel(self, guild_id, payload):
        self.created.append((guild_id, payload))
        channel = {
            "id": self.next_channel_id,
            "guild_id": guild_id,
            "name": payload["name"],
            "type": payload.get("type", 0),
            "topic": payload.get("topic"),
            "permission_overwrites": payload.get("permission_overwrites", []),
        }
        self.channels.append(channel)
        return dict(channel)

    def modify_channel(self, channel_id, payload):
        self.modified.append((channel_id, payload))
        for index, channel in enumerate(self.channels):
            if str(channel.get("id")) == str(channel_id):
                updated = {**channel, **payload}
                self.channels[index] = updated
                return dict(updated)
        updated = {**getattr(self, "channel", {"id": channel_id}), **payload}
        self.channel = updated
        return dict(updated)

    def create_message(self, channel_id, content):
        self.messages.append((channel_id, content))
        message_id = f"msg{len(self.messages)}"
        self.messages_by_id[message_id] = {
            "id": message_id,
            "channel_id": channel_id,
            "content": content,
            "author": {"id": "bot1", "username": "theVoidBot"},
        }
        return {"id": message_id}

    def pin_message(self, channel_id, message_id):
        self.pinned.append((channel_id, message_id))
        message = self.messages_by_id.get(message_id)
        if message is None:
            message = {
                "id": message_id,
                "channel_id": channel_id,
                "content": "",
                "author": {"id": "bot1", "username": "theVoidBot"},
            }
        pinned = self.pinned_messages.setdefault(channel_id, [])
        if all(str(item.get("id")) != str(message_id) for item in pinned):
            pinned.append(dict(message))

    def unpin_message(self, channel_id, message_id):
        self.unpinned.append((channel_id, message_id))
        self.pinned_messages[channel_id] = [
            item
            for item in self.pinned_messages.get(channel_id, [])
            if str(item.get("id")) != str(message_id)
        ]

    def get_pinned_messages(self, channel_id):
        return [dict(item) for item in self.pinned_messages.get(channel_id, [])]


class ChangelogEnsureTests(unittest.TestCase):
    def test_creates_private_changelog_with_dual_mark_and_strict_overwrites(self):
        client = FakeChangelogClient()
        result = ensure_changelog_channel(client, make_manifest(locale="en"))
        self.assertTrue(result["created"])
        self.assertEqual(result["action"], "created")
        self.assertEqual(len(client.created), 1)
        guild_id, payload = client.created[0]
        self.assertEqual(guild_id, "100")
        self.assertEqual(payload["name"], "changelog")
        self.assertEqual(payload["type"], 0)
        self.assertTrue(payload["topic"].startswith("[OOC]"))
        self.assertEqual(parse_topic_mark(payload["topic"]), "ooc")
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "100", 0)
        self.assertIsNotNone(everyone)
        self.assertTrue(int(everyone["deny"]) & VIEW_CHANNEL)
        self.assertFalse(int(everyone["allow"]) & VIEW_CHANNEL)
        bot_overwrite = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot_overwrite)
        self.assertEqual(
            int(bot_overwrite["allow"]) & CHANGELOG_BOT_ALLOW,
            CHANGELOG_BOT_ALLOW,
        )
        owner = overwrite_for(overwrites, "owner1", 1)
        self.assertIsNotNone(owner)
        self.assertEqual(
            int(owner["allow"]) & (VIEW_CHANNEL | READ_MESSAGE_HISTORY),
            VIEW_CHANNEL | READ_MESSAGE_HISTORY,
        )
        self.assertFalse(int(owner["allow"]) & SEND_MESSAGES)
        self.assertTrue(int(owner["deny"]) & SEND_MESSAGES)
        self.assertIn("bot1", str(overwrites))
        self.assertEqual(len(client.messages), 1)
        self.assertEqual(client.messages[0][1], notice_text("en", "ooc"))
        self.assertEqual(client.pinned, [(result["channel_id"], "msg1")])

    def test_creation_uses_spanish_pinned_notice_for_es_locale(self):
        client = FakeChangelogClient()
        ensure_changelog_channel(client, make_manifest(locale="es"))
        self.assertIn("[OOC]", client.messages[0][1])
        self.assertIn("solo coordinación", client.messages[0][1])
        self.assertIn("Guardá silencio aquí", client.messages[0][1])
        self.assertNotIn("Coordination only", client.messages[0][1])

    def test_normalizes_existing_channel_and_is_idempotent(self):
        client = FakeChangelogClient(
            channels=[
                {
                    "id": "900000000000000002",
                    "guild_id": "100",
                    "name": "changelog",
                    "type": 0,
                    "topic": "[IC] Old changelog",
                    "permission_overwrites": [
                        {"id": "100", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
                        {"id": "bot1", "type": 1, "allow": "0", "deny": "0"},
                        {"id": "owner1", "type": 1, "allow": str(SEND_MESSAGES), "deny": "0"},
                    ],
                }
            ]
        )
        manifest = make_manifest(
            changelog_channel_id="900000000000000002"
        )
        first = ensure_changelog_channel(client, manifest)
        self.assertEqual(first["channel_id"], "900000000000000002")
        self.assertEqual(first["action"], "updated")
        self.assertEqual(len(client.created), 0)
        self.assertEqual(len(client.modified), 1)
        channel_id, payload = client.modified[0]
        self.assertEqual(channel_id, "900000000000000002")
        self.assertEqual(payload["topic"], "[OOC] Old changelog")
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "100", 0)
        self.assertFalse(int(everyone["allow"]) & VIEW_CHANNEL)
        self.assertTrue(int(everyone["deny"]) & VIEW_CHANNEL)
        bot_overwrite = overwrite_for(overwrites, "bot1", 1)
        self.assertEqual(
            int(bot_overwrite["allow"]) & CHANGELOG_BOT_ALLOW,
            CHANGELOG_BOT_ALLOW,
        )
        owner = overwrite_for(overwrites, "owner1", 1)
        self.assertFalse(int(owner["allow"]) & SEND_MESSAGES)
        self.assertTrue(int(owner["deny"]) & SEND_MESSAGES)
        self.assertEqual(len(client.messages), 1)

        second = ensure_changelog_channel(client, manifest)
        self.assertEqual(second["action"], "unchanged")
        self.assertFalse(second["changed"])
        self.assertEqual(len(client.modified), 1)
        self.assertEqual(len(client.messages), 1)

    def test_normalization_removes_third_party_overwrites(self):
        client = FakeChangelogClient(
            channels=[
                {
                    "id": "900000000000000005",
                    "guild_id": "100",
                    "name": "changelog",
                    "type": 0,
                    "topic": "[OOC]",
                    "permission_overwrites": [
                        {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                        {
                            "id": "third-party-role",
                            "type": 0,
                            "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                            "deny": "0",
                        },
                        {
                            "id": "third-party-user",
                            "type": 1,
                            "allow": str(VIEW_CHANNEL),
                            "deny": "0",
                        },
                    ],
                }
            ]
        )
        result = ensure_changelog_channel(
            client, make_manifest(changelog_channel_id="900000000000000005")
        )
        self.assertEqual(result["action"], "updated")
        self.assertEqual(len(client.modified), 1)
        overwrites = client.modified[0][1]["permission_overwrites"]
        keys = {(str(item["id"]), int(item["type"])) for item in overwrites}
        self.assertEqual(
            keys,
            {("100", 0), ("bot1", 1), ("owner1", 1)},
        )
        self.assertIsNone(overwrite_for(overwrites, "third-party-role", 0))
        self.assertIsNone(overwrite_for(overwrites, "third-party-user", 1))

    def test_finds_existing_changelog_by_name_when_id_not_configured(self):
        client = FakeChangelogClient(
            channels=[
                {
                    "id": "900000000000000003",
                    "guild_id": "100",
                    "name": "changelog",
                    "type": 0,
                    "topic": "[OOC]",
                    "permission_overwrites": [],
                }
            ]
        )
        result = ensure_changelog_channel(client, make_manifest())
        self.assertEqual(result["channel_id"], "900000000000000003")
        self.assertEqual(result["action"], "updated")
        self.assertEqual(len(client.created), 0)

    def test_missing_owner_id_fails_loud_without_api_calls(self):
        client = FakeChangelogClient()
        with self.assertRaisesRegex(ChannelError, "owner_id"):
            ensure_changelog_channel(client, make_manifest(owner_id=None))
        self.assertEqual(client.created, [])
        self.assertEqual(client.messages, [])

    def test_configured_channel_in_wrong_guild_fails_loud(self):
        client = FakeChangelogClient(
            channels=[
                {
                    "id": "900000000000000004",
                    "guild_id": "999",
                    "name": "changelog",
                    "type": 0,
                    "topic": "[OOC]",
                    "permission_overwrites": [],
                }
            ]
        )
        with self.assertRaisesRegex(ChannelError, "belongs to guild"):
            ensure_changelog_channel(
                client, make_manifest(changelog_channel_id="900000000000000004")
            )


class ChangelogCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.config_dir = self.home / ".config" / "thevoid"
        self.config_dir.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        self.old_cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, self.old_cwd)
        patcher = mock.patch.dict(
            os.environ,
            {"HOME": str(self.home), "THEVOID_CONFIG_DIR": str(self.config_dir)},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("THEVOID_MANIFEST", None)
        self.manifest_path = self.project / ".thevoid.json"
        self.manifest_path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "100",
                    "client_id": "200",
                    "owner_id": "owner1",
                    "locale": "en",
                }
            ),
            encoding="utf-8",
        )
        env_path = self.config_dir / "srv.env"
        env_path.write_text(
            "DISCORD_BOT_TOKEN=changelog-secret-token\nDISCORD_CLIENT_ID=200\n",
            encoding="utf-8",
        )
        os.chmod(env_path, 0o600)

        self.fake = FakeChangelogClient()
        patcher_client = mock.patch("thevoid.cli.DiscordClient", return_value=self.fake)
        patcher_client.start()
        self.addCleanup(patcher_client.stop)

    def test_cli_changelog_ensure_json_persists_channel_id_without_secrets(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["changelog", "ensure", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["channel_id"], "900000000000000001")
        self.assertEqual(payload["action"], "created")
        self.assertEqual(payload["mark"], "ooc")
        self.assertNotIn("changelog-secret-token", out.getvalue())
        stored = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["changelog_channel_id"], "900000000000000001")
        self.assertNotIn("changelog-secret-token", self.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(load_manifest(self.manifest_path).changelog_channel_id, "900000000000000001")

    def test_cli_changelog_requires_ensure_action(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["changelog"])
        self.assertEqual(code, 1)
        self.assertIn("ensure", err.getvalue())


if __name__ == "__main__":
    unittest.main()
