import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.channel_core import ChannelError, READ_ONLY_DENY
from thevoid.cli import main
from thevoid.commands_guide import (
    COMMANDS_GUIDE_CHANNEL_NAME,
    CommandsGuideError,
    ensure_commands_guide_forum,
    sync_commands_guide,
)
from thevoid.config import Manifest, load_manifest
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    LEAST_PRIVILEGE,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    VIEW_CHANNEL,
)
from thevoid.slash_commands import build_command_schemas


def make_manifest(
    *,
    locale="en",
    guild_id="100",
    enabled_commands=(),
    commands_guide_channel_id=None,
    path=None,
):
    return Manifest(
        path=path or Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="200",
        owner_id="300",
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        enabled_commands=enabled_commands,
        commands_guide_channel_id=commands_guide_channel_id,
    )


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if (
            str(overwrite["id"]) == str(target_id)
            and int(overwrite["type"]) == target_type
        ):
            return overwrite
    return None


class FakeGuideClient:
    def __init__(self, channels=None, threads=None):
        self.channels = {
            str(key): dict(value) for key, value in (channels or {}).items()
        }
        self.threads = [dict(thread) for thread in (threads or [])]
        self.created_channels = []
        self.modified_channels = []
        self.thread_creates = []
        self.edited_messages = []
        self.starter_contents = {}
        self._next_channel_id = 9000
        self._next_thread_id = 5000

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def get_guild_channels(self, guild_id):
        return [
            dict(channel)
            for channel in self.channels.values()
            if str(channel.get("guild_id")) == str(guild_id)
        ]

    def get_channel(self, channel_id):
        channel = self.channels.get(str(channel_id))
        if channel is not None:
            return dict(channel)
        for thread in self.threads:
            if str(thread.get("id")) == str(channel_id):
                return dict(thread)
        return None

    def create_channel(self, guild_id, payload):
        self.created_channels.append((guild_id, dict(payload)))
        self._next_channel_id += 1
        channel_id = str(self._next_channel_id)
        channel = {
            "id": channel_id,
            "guild_id": guild_id,
            **payload,
        }
        self.channels[channel_id] = channel
        return dict(channel)

    def modify_channel(self, channel_id, payload):
        channel_id = str(channel_id)
        self.modified_channels.append((channel_id, dict(payload)))
        if channel_id in self.channels:
            updated = {**self.channels[channel_id], **payload}
            self.channels[channel_id] = updated
            return dict(updated)
        for index, thread in enumerate(self.threads):
            if str(thread.get("id")) == channel_id:
                updated = {**thread, **payload}
                metadata = dict(updated.get("thread_metadata") or {})
                if "archived" in payload:
                    metadata["archived"] = bool(payload["archived"])
                if metadata:
                    updated["thread_metadata"] = metadata
                self.threads[index] = updated
                return dict(updated)
        raise AssertionError(f"unknown channel {channel_id}")

    def get_active_guild_threads(self, guild_id):
        return {
            "threads": [
                dict(thread)
                for thread in self.threads
                if not bool(
                    (thread.get("thread_metadata") or {}).get("archived", False)
                )
            ]
        }

    def get_archived_public_threads(self, channel_id, *, before=None, limit=100):
        return {
            "threads": [
                dict(thread)
                for thread in self.threads
                if str(thread.get("parent_id")) == str(channel_id)
                and bool((thread.get("thread_metadata") or {}).get("archived", False))
            ],
            "has_more": False,
        }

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
        thread = {
            "id": thread_id,
            "guild_id": "100",
            "parent_id": str(channel_id),
            "type": 11,
            "name": name,
            "thread_metadata": {"archived": False},
        }
        self.threads.append(thread)
        self.starter_contents[thread_id] = content
        return dict(thread)

    def edit_message(self, channel_id, message_id, content):
        self.edited_messages.append(
            (str(channel_id), str(message_id), content)
        )
        self.starter_contents[str(message_id)] = content
        return {
            "id": str(message_id),
            "channel_id": str(channel_id),
            "content": content,
        }


def seeded_forum(channel_id="777"):
    return {
        str(channel_id): {
            "id": str(channel_id),
            "guild_id": "100",
            "type": 15,
            "name": COMMANDS_GUIDE_CHANNEL_NAME,
            "topic": "[OOC] slash-commands",
            "permission_overwrites": [
                {
                    "id": "100",
                    "type": 0,
                    "allow": str(VIEW_CHANNEL | READ_MESSAGE_HISTORY),
                    "deny": str(READ_ONLY_DENY),
                },
                {
                    "id": "bot1",
                    "type": 1,
                    "allow": str(BOT_OVERWRITE_ALLOW),
                    "deny": "0",
                },
            ],
        }
    }


class EnsureCommandsGuideForumTests(unittest.TestCase):
    def test_creates_forum_with_ooc_mark_and_adr0001_overwrites(self):
        client = FakeGuideClient()
        result = ensure_commands_guide_forum(client, make_manifest(locale="en"))
        self.assertTrue(result["created"])
        self.assertEqual(result["action"], "created")
        self.assertEqual(len(client.created_channels), 1)
        guild_id, payload = client.created_channels[0]
        self.assertEqual(guild_id, "100")
        self.assertEqual(payload["name"], "slash-commands")
        self.assertEqual(payload["type"], 15)
        self.assertEqual(payload["topic"], "[OOC] slash-commands")
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "100", 0)
        self.assertIsNotNone(everyone)
        self.assertTrue(int(everyone["allow"]) & VIEW_CHANNEL)
        self.assertTrue(int(everyone["allow"]) & READ_MESSAGE_HISTORY)
        self.assertFalse(int(everyone["allow"]) & READ_ONLY_DENY)
        self.assertEqual(int(everyone["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["deny"]), 0)
        self.assertEqual(
            int(bot["allow"]) & BOT_OVERWRITE_ALLOW,
            BOT_OVERWRITE_ALLOW,
        )
        for overwrite in overwrites:
            bits = int(overwrite["allow"]) | int(overwrite["deny"])
            self.assertEqual(bits & ~LEAST_PRIVILEGE, 0)
            self.assertEqual(bits & (1 << 6), 0)  # ADD_REACTIONS never granted

    def test_is_idempotent_on_repeated_runs(self):
        client = FakeGuideClient()
        manifest = make_manifest(locale="es")
        first = ensure_commands_guide_forum(client, manifest)
        second = ensure_commands_guide_forum(client, manifest)
        self.assertEqual(first["action"], "created")
        self.assertEqual(second["action"], "unchanged")
        self.assertFalse(second["changed"])
        self.assertEqual(len(client.created_channels), 1)
        self.assertEqual(client.modified_channels, [])

    def test_reuses_configured_forum_channel_id(self):
        client = FakeGuideClient(channels=seeded_forum("777"))
        manifest = make_manifest(commands_guide_channel_id="777")
        result = ensure_commands_guide_forum(client, manifest)
        self.assertEqual(result["channel_id"], "777")
        self.assertEqual(result["action"], "unchanged")
        self.assertEqual(client.created_channels, [])
        self.assertEqual(client.modified_channels, [])

    def test_reuses_existing_named_forum_without_configured_id(self):
        client = FakeGuideClient(channels=seeded_forum("888"))
        result = ensure_commands_guide_forum(client, make_manifest())
        self.assertEqual(result["channel_id"], "888")
        self.assertEqual(result["action"], "unchanged")
        self.assertEqual(client.created_channels, [])

    def test_configured_channel_must_be_forum_in_same_guild(self):
        wrong_type = {
            "777": {
                "id": "777",
                "guild_id": "100",
                "type": 0,
                "name": "slash-commands",
                "topic": "[OOC] slash-commands",
                "permission_overwrites": [],
            }
        }
        with self.assertRaisesRegex(CommandsGuideError, "forum channel"):
            ensure_commands_guide_forum(
                FakeGuideClient(channels=wrong_type),
                make_manifest(commands_guide_channel_id="777"),
            )
        wrong_guild = seeded_forum("777")
        wrong_guild["777"]["guild_id"] = "999"
        with self.assertRaisesRegex(CommandsGuideError, "belongs to guild"):
            ensure_commands_guide_forum(
                FakeGuideClient(channels=wrong_guild),
                make_manifest(commands_guide_channel_id="777"),
            )

    def test_multiple_named_forums_fail_loud(self):
        channels = seeded_forum("777")
        channels["888"] = {
            **seeded_forum("888")["888"],
        }
        with self.assertRaisesRegex(CommandsGuideError, "multiple"):
            ensure_commands_guide_forum(
                FakeGuideClient(channels=channels), make_manifest()
            )


class SyncCommandsGuideThreadsTests(unittest.TestCase):
    def test_creates_one_localized_thread_per_enabled_command(self):
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                client = FakeGuideClient()
                result = sync_commands_guide(
                    client,
                    make_manifest(
                        locale=locale,
                        enabled_commands=("create", "invite", "profile"),
                    ),
                )
                self.assertEqual(
                    [entry["name"] for entry in client.thread_creates],
                    ["/create", "/invite", "/profile"],
                )
                self.assertEqual(len(result["created_threads"]), 3)
                contents = {
                    entry["command"]: entry["content"]
                    for entry in result["created_threads"]
                }
                schemas = {
                    schema["name"]: schema
                    for schema in build_command_schemas(
                        locale,
                        enabled_commands=("create", "invite", "profile"),
                    )
                }
                for command, schema in schemas.items():
                    content = contents[command]
                    self.assertIn(f"## /{command}", content)
                    self.assertIn(schema["description"], content)
                self.assertIn("name", contents["create"])
                self.assertIn("template", contents["create"])
                self.assertIn("restricted", contents["create"])
                self.assertIn("topic", contents["create"])
                self.assertIn("claim", contents["profile"])
                self.assertIn("message_id", contents["profile"])
                if locale == "en":
                    self.assertIn("Description", contents["create"])
                    self.assertIn("Parameters", contents["create"])
                    self.assertIn("Who can use it", contents["create"])
                    self.assertIn("Examples", contents["create"])
                    self.assertIn("Any member", contents["create"])
                    self.assertIn("shadows", contents["create"].lower())
                    self.assertIn("/create name:", contents["create"])
                else:
                    self.assertIn("Descripción", contents["create"])
                    self.assertIn("Parámetros", contents["create"])
                    self.assertIn("Quién puede usarlo", contents["create"])
                    self.assertIn("Ejemplos", contents["create"])
                    self.assertIn("Cualquier miembro", contents["create"])
                    self.assertIn("sombras", contents["create"].lower())
                    self.assertIn("/create name:", contents["create"])

    def test_rerun_updates_starter_messages_without_duplicate_threads(self):
        client = FakeGuideClient()
        manifest = make_manifest(enabled_commands=("create",))
        first = sync_commands_guide(client, manifest)
        self.assertEqual(len(client.thread_creates), 1)
        self.assertEqual(len(first["created_threads"]), 1)
        thread_id = first["created_threads"][0]["thread_id"]
        client.edited_messages.clear()

        second = sync_commands_guide(client, manifest)
        self.assertEqual(len(client.thread_creates), 1)
        self.assertEqual(len(second["updated_threads"]), 1)
        self.assertEqual(second["updated_threads"][0]["thread_id"], thread_id)
        self.assertEqual(len(client.edited_messages), 1)
        channel_id, message_id, content = client.edited_messages[0]
        self.assertEqual(channel_id, thread_id)
        self.assertEqual(message_id, thread_id)
        self.assertIn("## /create", content)

    def test_existing_command_thread_is_reused_and_archived_disabled(self):
        forum_id = "777"
        threads = [
            {
                "id": "501",
                "guild_id": "100",
                "parent_id": forum_id,
                "type": 11,
                "name": "/create",
                "thread_metadata": {"archived": False},
            },
            {
                "id": "502",
                "guild_id": "100",
                "parent_id": forum_id,
                "type": 11,
                "name": "/invite",
                "thread_metadata": {"archived": False},
            },
            {
                "id": "503",
                "guild_id": "100",
                "parent_id": forum_id,
                "type": 11,
                "name": "/profile",
                "thread_metadata": {"archived": True},
            },
        ]
        client = FakeGuideClient(channels=seeded_forum(forum_id), threads=threads)
        result = sync_commands_guide(
            client, make_manifest(enabled_commands=("create",))
        )
        self.assertEqual(client.thread_creates, [])
        self.assertEqual(client.edited_messages[0][0], "501")
        self.assertEqual(client.edited_messages[0][1], "501")
        self.assertEqual(
            [(thread_id, payload) for thread_id, payload in client.modified_channels],
            [("502", {"archived": True})],
        )
        self.assertEqual([entry["thread_id"] for entry in result["archived_threads"]], ["502"])

        client.modified_channels.clear()
        client.edited_messages.clear()
        again = sync_commands_guide(
            client, make_manifest(enabled_commands=("create",))
        )
        self.assertEqual(client.modified_channels, [])
        self.assertEqual(again["archived_threads"], [])

    def test_archived_enabled_thread_is_unarchived_and_updated(self):
        thread = {
            "id": "501",
            "guild_id": "100",
            "parent_id": "777",
            "type": 11,
            "name": "/create",
            "thread_metadata": {"archived": True},
        }
        client = FakeGuideClient(
            channels=seeded_forum("777"), threads=[thread]
        )
        result = sync_commands_guide(
            client, make_manifest(enabled_commands=("create",))
        )
        self.assertEqual(
            client.modified_channels,
            [("501", {"archived": False})],
        )
        self.assertTrue(result["updated_threads"][0]["unarchived"])
        self.assertEqual(len(client.edited_messages), 1)

    def test_disabling_all_commands_archives_existing_command_threads(self):
        threads = [
            {
                "id": "501",
                "guild_id": "100",
                "parent_id": "777",
                "type": 11,
                "name": "/create",
                "thread_metadata": {"archived": False},
            },
            {
                "id": "504",
                "guild_id": "100",
                "parent_id": "777",
                "type": 11,
                "name": "staff-notes",
                "thread_metadata": {"archived": False},
            },
        ]
        client = FakeGuideClient(
            channels=seeded_forum("777"), threads=threads
        )
        result = sync_commands_guide(client, make_manifest(enabled_commands=()))
        self.assertEqual(
            client.modified_channels, [("501", {"archived": True})]
        )
        self.assertEqual(result["created_threads"], [])
        self.assertEqual(
            [entry["thread_id"] for entry in result["archived_threads"]],
            ["501"],
        )

    def test_invalid_locale_fails_loud(self):
        client = FakeGuideClient()
        with self.assertRaisesRegex(CommandsGuideError, "unsupported locale"):
            sync_commands_guide(client, make_manifest(locale="fr"))
        self.assertEqual(client.created_channels, [])


class TempWorkspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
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
        os.environ.pop("THEVOID_SKIP_COMMAND_SYNC", None)

    def write_manifest(self, payload):
        path = self.project / ".thevoid.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def write_env(self):
        path = self.config_dir / "srv.env"
        path.write_text(
            "DISCORD_BOT_TOKEN=very-secret-token\nDISCORD_CLIENT_ID=200\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        return path


class CommandsGuideCliIntegrationTests(TempWorkspace):
    def _run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _client_with_bulk(self):
        client = FakeGuideClient()
        client.bulk_calls = []

        def bulk_overwrite_guild_commands(application_id, guild_id, commands):
            client.bulk_calls.append((application_id, guild_id, commands))
            return commands

        client.bulk_overwrite_guild_commands = bulk_overwrite_guild_commands
        return client

    def test_commands_sync_creates_guide_and_persists_channel_id(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "guild_id": "100",
                "client_id": "200",
                "owner_id": "300",
                "locale": "en",
                "enabled_commands": ["create"],
            }
        )
        self.write_env()
        client = self._client_with_bulk()
        with mock.patch("thevoid.cli.DiscordClient", return_value=client):
            code, out, err = self._run_cli(["commands", "sync"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(client.bulk_calls), 1)
        self.assertEqual(len(client.created_channels), 1)
        self.assertEqual([entry["name"] for entry in client.thread_creates], ["/create"])
        self.assertIn("commands guide forum", out)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)
        manifest = load_manifest(self.project / ".thevoid.json")
        self.assertEqual(manifest.commands_guide_channel_id, "9001")

    def test_daemon_startup_runs_guide_sync_without_secret_leaks(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "guild_id": "100",
                "client_id": "200",
                "owner_id": "300",
                "locale": "es",
                "enabled_commands": ["create", "invite"],
            }
        )
        self.write_env()
        client = self._client_with_bulk()

        class FakeGateway:
            def __init__(self, client, bot_token):
                self.handlers = {}

            def on(self, event_name, handler):
                self.handlers.setdefault(event_name, []).append(handler)
                return handler

            async def run(self):
                return None

            def stop(self):
                pass

        with mock.patch("thevoid.cli.DiscordClient", return_value=client), mock.patch(
            "thevoid.cli.GatewayClient", FakeGateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(client.created_channels), 1)
        self.assertEqual(
            [entry["name"] for entry in client.thread_creates],
            ["/create", "/invite"],
        )
        self.assertIn("Descripción", client.thread_creates[0]["content"])
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)


if __name__ == "__main__":
    unittest.main()
