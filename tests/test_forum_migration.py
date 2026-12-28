import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.channels import migrate_channel_to_forum
from thevoid.channel_core import READ_ONLY_DENY
from thevoid.cli import main
from thevoid.config import Manifest
from thevoid.discord_client import DiscordClient
from thevoid.forum_migration import _format_message_block
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


def make_manifest(guild_id="guild1", ranks=None):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="app1",
        owner_id="owner",
        locale="en",
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        ranks=ranks or {},
    )


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if str(overwrite["id"]) == str(target_id) and int(overwrite["type"]) == target_type:
            return overwrite
    return None


class FakeForumClient:
    def __init__(self, channels=None, message_history=None, roles=None):
        self.channels = {key: dict(value) for key, value in (channels or {}).items()}
        self.message_history = {
            key: [dict(message) for message in value]
            for key, value in (message_history or {}).items()
        }
        self.roles = list(roles or [])
        self.created_channels = []
        self.modified_channels = []
        self.thread_creates = []
        self.messages = []
        self.pins = []
        self.deletes = []
        self._next_channel_id = 100
        self._next_thread_id = 500
        self._next_message_id = 900
        self._tag_counter = 0

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def get_guild_roles(self, guild_id):
        return [dict(role) for role in self.roles]

    def get_channel(self, channel_id):
        channel = self.channels.get(str(channel_id))
        return dict(channel) if isinstance(channel, dict) else {}

    def get_messages(self, channel_id, *, after=None, limit=100):
        items = list(self.message_history.get(str(channel_id), []))
        if after is not None:
            try:
                after_id = int(after)
            except ValueError:
                after_id = -1
            items = [item for item in items if int(str(item["id"])) > after_id]
        return sorted(items, key=lambda item: int(str(item["id"])), reverse=True)

    def _assign_tag_ids(self, tags):
        assigned = []
        for tag in tags or []:
            if not isinstance(tag, dict):
                continue
            updated = dict(tag)
            if not updated.get("id"):
                self._tag_counter += 1
                updated["id"] = f"tag{self._tag_counter}"
            assigned.append(updated)
        return assigned

    def create_channel(self, guild_id, payload):
        self.created_channels.append((guild_id, payload))
        self._next_channel_id += 1
        channel_id = str(self._next_channel_id)
        channel = {
            "id": channel_id,
            "guild_id": guild_id,
            "type": payload.get("type"),
            "name": payload.get("name"),
            "topic": payload.get("topic"),
            "permission_overwrites": payload.get("permission_overwrites", []),
            "default_forum_layout": payload.get("default_forum_layout"),
            "default_sort_order": payload.get("default_sort_order"),
            "available_tags": self._assign_tag_ids(payload.get("available_tags")),
        }
        self.channels[channel_id] = channel
        return dict(channel)

    def modify_channel(self, channel_id, payload):
        channel_id = str(channel_id)
        self.modified_channels.append((channel_id, payload))
        channel = dict(self.channels.get(channel_id, {"id": channel_id}))
        for key, value in payload.items():
            if key == "available_tags":
                value = self._assign_tag_ids(value)
            channel[key] = value
        self.channels[channel_id] = channel
        return dict(channel)

    def create_forum_thread(self, channel_id, *, name, content, applied_tags=None):
        self.thread_creates.append(
            {
                "channel_id": str(channel_id),
                "name": name,
                "content": content,
                "applied_tags": list(applied_tags or []),
            }
        )
        self._next_thread_id += 1
        thread_id = str(self._next_thread_id)
        self.channels[thread_id] = {
            "id": thread_id,
            "parent_id": str(channel_id),
            "type": 11,
            "name": name,
            "flags": 0,
            "applied_tags": list(applied_tags or []),
        }
        return {"id": thread_id, "name": name}

    def create_message(self, channel_id, content):
        self.messages.append((str(channel_id), content))
        self._next_message_id += 1
        return {"id": str(self._next_message_id), "content": content}

    def pin_message(self, channel_id, message_id):
        self.pins.append((str(channel_id), str(message_id)))
        raise AssertionError("migrate-forum must not call PUT /pins")

    def delete_channel(self, channel_id):
        self.deletes.append(str(channel_id))


def base_channels():
    return {
        "src1": {
            "id": "src1",
            "guild_id": "guild1",
            "type": 0,
            "name": "character-profiles",
            "topic": "[OOC] character profiles",
            "permission_overwrites": [
                {"id": "admin1", "type": 0, "allow": str(VIEW_CHANNEL | SEND_MESSAGES), "deny": "0"},
                {"id": "rank1", "type": 0, "allow": str(VIEW_CHANNEL | SEND_MESSAGES), "deny": "0"},
            ],
        },
        "forum1": {
            "id": "forum1",
            "guild_id": "guild1",
            "type": 15,
            "name": "character-profiles",
            "topic": "[OOC] character profiles",
            "default_forum_layout": 0,
            "default_sort_order": 0,
            "permission_overwrites": [],
            "available_tags": [
                {"id": "existing1", "name": "Custom", "moderated": False},
            ],
        },
        "cat1": {
            "id": "cat1",
            "guild_id": "guild1",
            "type": 4,
            "name": "[OOC] characters",
            "permission_overwrites": [],
        },
    }


def base_history():
    return {
        "src1": [
            {
                "id": "1",
                "timestamp": "2024-01-01T10:00:00+00:00",
                "content": "Alice profile intro https://example.com/alice",
                "author": {"id": "u1", "username": "alice", "global_name": "Alicia"},
                "attachments": [
                    {"filename": "portrait.png", "url": "https://cdn.example/portrait.png"}
                ],
                "embeds": [],
            },
            {
                "id": "2",
                "timestamp": "2024-01-01T10:01:00+00:00",
                "content": "Alice second line",
                "author": {"id": "u1", "username": "alice", "global_name": "Alicia"},
                "attachments": [],
                "embeds": [
                    {
                        "title": "Sheet",
                        "url": "https://example.com/sheet",
                        "description": "Stats",
                    }
                ],
            },
            {
                "id": "3",
                "timestamp": "2024-01-01T10:02:00+00:00",
                "content": "Bob profile " + "b" * 2200,
                "author": {"id": "u2", "username": "bob"},
                "attachments": [],
                "embeds": [],
            },
        ]
    }


class ForumMigrationTests(unittest.TestCase):
    def test_dry_run_reports_plan_without_mutating_discord(self):
        client = FakeForumClient(
            channels=base_channels(),
            message_history=base_history(),
            roles=[{"id": "admin1", "name": "Admin"}],
        )
        result = migrate_channel_to_forum(
            client,
            make_manifest(ranks={"initiate": "rank1", "officer": "rank2"}),
            source_channel_id="src1",
            category_id="cat1",
            admin_role="Admin",
            dry_run=True,
        )
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["migrated"])
        self.assertEqual(result["forum"]["action"], "create")
        self.assertEqual(result["forum"]["default_forum_layout"], 1)
        self.assertEqual(result["forum"]["default_sort_order"], 1)
        tag_names = [tag["name"] for tag in result["tags"]]
        self.assertEqual(
            tag_names,
            ["Directory", "initiate", "officer", "Active", "Inactive"],
        )
        self.assertTrue(result["tags"][0]["moderated"])
        self.assertTrue(result["tags"][1]["moderated"])
        self.assertTrue(result["tags"][2]["moderated"])
        self.assertFalse(result["tags"][3]["moderated"])
        self.assertFalse(result["tags"][4]["moderated"])
        self.assertEqual(result["thread_count"], 2)
        self.assertEqual(result["threads"][0]["author"], "Alicia (@alice)")
        self.assertEqual(result["threads"][0]["source_message_ids"], ["1", "2"])
        self.assertEqual(result["threads"][0]["parts"], 1)
        self.assertEqual(result["threads"][1]["parts"], 2)
        directory_names = [entry["name"] for entry in result["directory_entries"]]
        self.assertEqual(directory_names, ["Alicia (@alice)", "bob"])
        for entry in result["directory_entries"]:
            self.assertIn(
                "https://discord.com/channels/guild1/pending-",
                entry["url"],
            )
        self.assertEqual(result["attachments"], 1)
        self.assertEqual(result["urls"], 3)
        archive = result["archive"]
        self.assertTrue(archive["changed"])
        self.assertFalse(archive["applied"])
        self.assertFalse(archive["deleted"])
        everyone = overwrite_for(archive["overwrites"], "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["deny"]) & SEND_MESSAGES, SEND_MESSAGES)
        self.assertEqual(int(everyone["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        rank1 = overwrite_for(archive["overwrites"], "rank1", 0)
        self.assertEqual(int(rank1["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        admin = overwrite_for(archive["overwrites"], "admin1", 0)
        self.assertEqual(int(admin["allow"]), VIEW_CHANNEL | SEND_MESSAGES)
        self.assertEqual(int(admin["deny"]), 0)
        bot = overwrite_for(archive["overwrites"], "bot1", 1)
        self.assertEqual(int(bot["allow"]), BOT_OVERWRITE_ALLOW)
        self.assertEqual(client.created_channels, [])
        self.assertEqual(client.modified_channels, [])
        self.assertEqual(client.thread_creates, [])
        self.assertEqual(client.messages, [])
        self.assertEqual(client.deletes, [])

    def test_migrate_creates_forum_threads_directory_flags_and_archives_source(self):
        client = FakeForumClient(
            channels=base_channels(),
            message_history=base_history(),
            roles=[{"id": "admin1", "name": "Admin"}],
        )
        result = migrate_channel_to_forum(
            client,
            make_manifest(ranks={"initiate": "rank1"}),
            source_channel_id="src1",
            name="character-profiles",
            category_id="cat1",
            mark="ooc",
            admin_role="Admin",
        )
        self.assertFalse(result["dry_run"])
        self.assertTrue(result["migrated"])
        self.assertIsNotNone(result["forum_id"])
        self.assertEqual(len(client.created_channels), 1)
        guild_id, payload = client.created_channels[0]
        self.assertEqual(guild_id, "guild1")
        self.assertEqual(payload["type"], 15)
        self.assertEqual(payload["name"], "character-profiles")
        self.assertEqual(payload["topic"], "[OOC] character profiles")
        self.assertEqual(payload["default_forum_layout"], 1)
        self.assertEqual(payload["default_sort_order"], 1)
        self.assertEqual(payload["parent_id"], "cat1")
        self.assertEqual(
            [(tag["name"], tag["moderated"]) for tag in payload["available_tags"]],
            [
                ("Directory", True),
                ("initiate", True),
                ("Active", False),
                ("Inactive", False),
            ],
        )
        self.assertIsNotNone(
            overwrite_for(payload["permission_overwrites"], "bot1", 1)
        )
        forum = result["forum"]
        self.assertEqual(forum["action"], "create")
        forum_id = result["forum_id"]
        tag_ids = {tag["name"]: tag["id"] for tag in result["tags"]}
        self.assertEqual(len(client.thread_creates), 3)
        profile_threads = client.thread_creates[:2]
        directory_thread = client.thread_creates[2]
        self.assertEqual(profile_threads[0]["channel_id"], forum_id)
        self.assertEqual(profile_threads[0]["name"], "Alicia (@alice)")
        self.assertEqual(profile_threads[0]["applied_tags"], [tag_ids["Active"]])
        self.assertIn("Alice profile intro", profile_threads[0]["content"])
        self.assertIn("@alice", profile_threads[0]["content"])
        self.assertIn("https://cdn.example/portrait.png", profile_threads[0]["content"])
        self.assertIn("Alice second line", profile_threads[0]["content"])
        self.assertIn("[embed] Sheet", profile_threads[0]["content"])
        self.assertEqual(profile_threads[1]["name"], "bob")
        self.assertEqual(profile_threads[1]["applied_tags"], [tag_ids["Active"]])
        self.assertLessEqual(len(profile_threads[1]["content"]), 2000)
        bob_thread_id = result["threads"][1]["thread_id"]
        extra_bob = [
            content for channel_id, content in client.messages if channel_id == bob_thread_id
        ]
        self.assertEqual(len(extra_bob), 1)
        self.assertLessEqual(len(extra_bob[0]), 2000)
        combined_bob = profile_threads[1]["content"] + extra_bob[0]
        self.assertIn("b" * 2200, combined_bob)
        self.assertEqual(directory_thread["name"], "📋 Character Directory")
        self.assertIn(DIRECTORY_NAME, directory_thread["name"])
        self.assertEqual(directory_thread["applied_tags"], [tag_ids["Directory"]])
        directory_id = result["directory"]["thread_id"]
        self.assertIn(
            f"https://discord.com/channels/guild1/{result['threads'][0]['thread_id']}",
            directory_thread["content"],
        )
        self.assertLess(
            directory_thread["content"].index("Alicia"),
            directory_thread["content"].index("bob"),
        )
        directory_patch = [
            payload
            for channel_id, payload in client.modified_channels
            if channel_id == directory_id
        ]
        self.assertEqual(directory_patch, [{"flags": 2}])
        self.assertEqual(client.pins, [])
        self.assertEqual(client.deletes, [])
        self.assertIn("src1", client.channels)
        source_patch = [
            payload
            for channel_id, payload in client.modified_channels
            if channel_id == "src1"
        ]
        self.assertEqual(len(source_patch), 1)
        overwrites = source_patch[0]["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertTrue(int(everyone["deny"]) & VIEW_CHANNEL)
        self.assertTrue(int(everyone["deny"]) & SEND_MESSAGES)
        self.assertEqual(int(everyone["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        rank1 = overwrite_for(overwrites, "rank1", 0)
        self.assertTrue(int(rank1["deny"]) & READ_ONLY_DENY)
        admin = overwrite_for(overwrites, "admin1", 0)
        self.assertEqual(int(admin["allow"]), VIEW_CHANNEL | SEND_MESSAGES)
        self.assertEqual(int(admin["deny"]), 0)
        self.assertEqual(
            int(overwrite_for(overwrites, "bot1", 1)["allow"]), BOT_OVERWRITE_ALLOW
        )
        self.assertTrue(result["archive"]["applied"])

    def test_migrate_reuses_target_forum_and_configures_tags(self):
        client = FakeForumClient(
            channels=base_channels(),
            message_history={"src1": []},
        )
        result = migrate_channel_to_forum(
            client,
            make_manifest(ranks={"member": "rank1"}),
            source_channel_id="src1",
            target_channel_id="forum1",
        )
        self.assertEqual(result["forum"]["action"], "reuse")
        self.assertEqual(result["forum"]["channel_id"], "forum1")
        self.assertEqual(client.created_channels, [])
        forum_patches = [
            payload
            for channel_id, payload in client.modified_channels
            if channel_id == "forum1"
        ]
        self.assertEqual(len(forum_patches), 1)
        patch = forum_patches[0]
        self.assertEqual(patch["default_forum_layout"], 1)
        self.assertEqual(patch["default_sort_order"], 1)
        names = [tag["name"] for tag in patch["available_tags"]]
        self.assertEqual(
            names, ["Custom", "Directory", "member", "Active", "Inactive"]
        )
        existing = patch["available_tags"][0]
        self.assertEqual(existing["id"], "existing1")
        self.assertTrue(result["tags"][1]["moderated"])
        self.assertTrue(result["archive"]["applied"])
        directory_thread = [
            entry for entry in client.thread_creates
            if entry["name"] == "📋 Character Directory"
        ]
        self.assertEqual(len(directory_thread), 1)
        self.assertEqual(len(client.thread_creates), 1)

    def test_ignores_thread_created_system_messages(self):
        history = base_history()
        history["src1"].insert(
            1,
            {
                "id": "4",
                "type": 18,
                "timestamp": "2024-01-01T10:00:30+00:00",
                "content": "The Door Left Ajar https://discord.com/channels/guild1/thread9",
                "author": {"id": "u9", "username": "keeper"},
                "attachments": [],
                "embeds": [],
            },
        )
        client = FakeForumClient(
            channels=base_channels(),
            message_history=history,
        )
        result = migrate_channel_to_forum(
            client,
            make_manifest(ranks={"initiate": "rank1"}),
            source_channel_id="src1",
            dry_run=True,
        )
        self.assertEqual(result["thread_count"], 2)
        self.assertEqual(result["threads"][0]["source_message_ids"], ["1", "2"])
        self.assertEqual(result["threads"][1]["source_message_ids"], ["3"])
        self.assertEqual(result["attachments"], 1)
        self.assertEqual(result["urls"], 3)
        self.assertNotIn(
            "The Door Left Ajar",
            json.dumps(result["threads"], ensure_ascii=False),
        )
        self.assertNotIn(
            "The Door Left Ajar",
            json.dumps(result["directory_entries"], ensure_ascii=False),
        )

    def test_merges_consecutive_author_messages_without_repeating_headers(self):
        client = FakeForumClient(
            channels=base_channels(),
            message_history=base_history(),
        )
        migrate_channel_to_forum(
            client,
            make_manifest(ranks={"initiate": "rank1"}),
            source_channel_id="src1",
        )
        alice_content = client.thread_creates[0]["content"]
        self.assertEqual(alice_content.count("Alicia (@alice):"), 1)
        self.assertEqual(
            alice_content.count("[2024-01-01T10:00:00+00:00]"), 1
        )
        self.assertNotIn("2024-01-01T10:01:00+00:00", alice_content)
        self.assertIn("Alice profile intro https://example.com/alice", alice_content)
        self.assertIn("https://cdn.example/portrait.png", alice_content)
        self.assertIn("Alice second line", alice_content)
        self.assertIn("[embed] Sheet", alice_content)

    def test_rejects_more_than_twenty_tags_before_mutating(self):
        client = FakeForumClient(
            channels=base_channels(),
            message_history={"src1": []},
        )
        ranks = {f"rank{i}": f"role{i}" for i in range(18)}
        with self.assertRaisesRegex(Exception, "at most 20"):
            migrate_channel_to_forum(
                client,
                make_manifest(ranks=ranks),
                source_channel_id="src1",
            )
        self.assertEqual(client.created_channels, [])
        self.assertEqual(client.modified_channels, [])
        self.assertEqual(client.thread_creates, [])

    def test_rejects_wrong_source_and_target_types(self):
        client = FakeForumClient(channels=base_channels(), message_history={})
        with self.assertRaisesRegex(Exception, "must be a text channel"):
            migrate_channel_to_forum(
                client, make_manifest(), source_channel_id="forum1"
            )
        with self.assertRaisesRegex(Exception, "must be a forum channel"):
            migrate_channel_to_forum(
                client,
                make_manifest(),
                source_channel_id="src1",
                target_channel_id="cat1",
            )
        self.assertEqual(client.created_channels, [])
        self.assertEqual(client.modified_channels, [])


DIRECTORY_NAME = "📋 Character Directory"


class FormatMessageBlockTests(unittest.TestCase):
    def message(self):
        return {
            "id": "7",
            "timestamp": "2024-01-01T10:00:00+00:00",
            "content": "Hola 🐉 https://example.com/alice",
            "author": {"id": "u1", "username": "alice", "global_name": "Alicia"},
            "attachments": [
                {
                    "filename": "mapa 🗺️.png",
                    "url": "https://cdn.example/mapa.png",
                }
            ],
            "embeds": [],
        }

    def test_omitting_header_preserves_text_emojis_and_attachment_links(self):
        block, content, annotations = _format_message_block(
            self.message(), "7", include_header=False
        )
        self.assertEqual(content, "Hola 🐉 https://example.com/alice")
        self.assertEqual(
            annotations,
            ["[attachment] mapa 🗺️.png: https://cdn.example/mapa.png"],
        )
        self.assertEqual(
            block,
            "Hola 🐉 https://example.com/alice\n"
            "[attachment] mapa 🗺️.png: https://cdn.example/mapa.png",
        )
        self.assertNotIn("Alicia", block)
        self.assertNotIn("2024-01-01T10:00:00+00:00", block)

    def test_default_header_includes_timestamp_and_author(self):
        block, content, annotations = _format_message_block(self.message(), "7")
        self.assertEqual(content, "Hola 🐉 https://example.com/alice")
        self.assertEqual(len(annotations), 1)
        self.assertTrue(
            block.startswith("[2024-01-01T10:00:00+00:00] Alicia (@alice):\n")
        )
        self.assertIn("Hola 🐉 https://example.com/alice", block)
        self.assertIn("https://cdn.example/mapa.png", block)


class ForumMigrationCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.config_dir = self.home / ".config" / "thevoid"
        self.config_dir.mkdir(parents=True)
        self.project = root / "project"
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

    def write_manifest(self, ranks=None):
        path = self.project / ".thevoid.json"
        path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "guild1",
                    "client_id": "app1",
                    "owner_id": "owner",
                    "locale": "en",
                    "ranks": ranks or {"initiate": "501"},
                }
            ),
            encoding="utf-8",
        )
        return path

    def write_env(self):
        path = self.config_dir / "srv.env"
        path.write_text(
            "DISCORD_BOT_TOKEN=very-secret-token\nDISCORD_CLIENT_ID=app1\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        return path

    def run_cli(self, argv, fake_client):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("thevoid.cli.DiscordClient", return_value=fake_client):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_channel_migrate_forum_cli_dry_run_json(self):
        self.write_manifest()
        self.write_env()
        fake = FakeForumClient(
            channels=base_channels(),
            message_history=base_history(),
            roles=[{"id": "admin1", "name": "Admin"}],
        )
        code, out, err = self.run_cli(
            [
                "channel",
                "migrate-forum",
                "--source",
                "src1",
                "--layout",
                "gallery",
                "--sort",
                "latest",
                "--admin-role",
                "Admin",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["forum"]["default_forum_layout"], 2)
        self.assertEqual(payload["forum"]["default_sort_order"], 0)
        self.assertEqual(payload["thread_count"], 2)
        self.assertEqual(payload["attachments"], 1)
        self.assertNotIn("very-secret-token", out)
        self.assertEqual(fake.created_channels, [])
        self.assertEqual(fake.modified_channels, [])
        self.assertEqual(fake.thread_creates, [])


class CreateForumThreadClientTests(unittest.TestCase):
    def test_create_forum_thread_posts_name_tags_and_message_content(self):
        captured = {}

        class Response:
            def read(self):
                return json.dumps({"id": "thread1", "name": "Alice"}).encode()

            def close(self):
                pass

        def fake_urlopen(request, timeout=None):
            captured["method"] = request.get_method()
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode())
            return Response()

        client = DiscordClient("synthetic-token", urlopen=fake_urlopen)
        result = client.create_forum_thread(
            "forum1",
            name="Alice",
            content="Profile body",
            applied_tags=["tag1"],
        )
        self.assertEqual(result["id"], "thread1")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(
            captured["url"], "https://discord.com/api/v10/channels/forum1/threads"
        )
        self.assertEqual(
            captured["body"],
            {
                "name": "Alice",
                "applied_tags": ["tag1"],
                "message": {"content": "Profile body"},
            },
        )
        with self.assertRaises(ValueError):
            client.create_forum_thread(
                "forum1", name="Alice", content="x" * 2001
            )


if __name__ == "__main__":
    unittest.main()
