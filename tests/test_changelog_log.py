import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from thevoid.changelog_log import (
    ChangelogLogError,
    ChangelogLogger,
    bot_profile_changes,
    format_changelog_entry,
)
from thevoid.cli import main
from thevoid.config import Manifest
from thevoid.permissions import BOT_OVERWRITE_ALLOW
from thevoid.slash_commands import APPLICATION_COMMAND, handle_interaction

TIMESTAMP = "2026-01-02 03:04:05 UTC"
TIMESTAMP_PATTERN = r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\] "


def make_manifest(
    *,
    locale="en",
    changelog_channel_id="900",
    ranks=None,
    enabled_commands=(),
):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id="100",
        client_id="200",
        owner_id="300",
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        ranks=ranks or {},
        enabled_commands=enabled_commands,
        changelog_channel_id=changelog_channel_id,
    )


class FakeDiscord:
    def __init__(self):
        self.token = "very-secret-token"
        self.channels = {
            "chan1": {
                "id": "chan1",
                "guild_id": "100",
                "type": 0,
                "name": "roleplay",
                "topic": "[IC] roleplay",
                "permission_overwrites": [],
            },
            "cat1": {
                "id": "cat1",
                "guild_id": "100",
                "type": 4,
                "name": "[IC] category",
                "permission_overwrites": [],
            },
            "src1": {
                "id": "src1",
                "guild_id": "100",
                "type": 0,
                "name": "source",
                "topic": "[IC] source",
                "permission_overwrites": [],
            },
            "dst1": {
                "id": "dst1",
                "guild_id": "100",
                "type": 0,
                "name": "target",
                "topic": "[IC] target",
                "permission_overwrites": [],
            },
        }
        self.roles = [{"id": "501", "name": "officer", "permissions": "2048"}]
        self.messages = []
        self.pins = {}
        self.history = {
            "src1": [
                {
                    "id": "1",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "hello from source",
                    "author": {"username": "alice"},
                    "attachments": [],
                }
            ],
            "dst1": [],
            "chan1": [],
        }
        self.created_roles = []
        self.modified_roles = []
        self.modified_channels = []
        self.deleted_channels = []
        self.threads = []
        self.bulk_command_calls = []
        self.interaction_callbacks = []
        self.interaction_followups = []
        self.user = {"id": "bot1", "username": "thevoid_bot"}
        self.application = {"id": "200", "name": "theVoid"}
        self.member = {"nick": "theVoid"}
        self.raise_on_message_channel = None
        self._next_id = 1000

    def _next(self):
        self._next_id += 1
        return str(self._next_id)

    def changelog_messages(self):
        return [
            content
            for channel_id, content in self.messages
            if str(channel_id) == "900"
        ]

    def get_current_user(self):
        return dict(self.user)

    def get_current_application(self):
        return dict(self.application)

    def modify_current_user(self, username):
        self.user["username"] = username
        return dict(self.user)

    def modify_current_application(self, *, name=None, install_params=None):
        if name is not None:
            self.application["name"] = name
        return dict(self.application)

    def get_guild_member(self, guild_id, user_id):
        return dict(self.member)

    def modify_current_member(self, guild_id, nick):
        self.member["nick"] = nick
        return dict(self.member)

    def get_guild_roles(self, guild_id):
        return [dict(role) for role in self.roles]

    def create_guild_role(self, guild_id, payload):
        role = {
            "id": self._next(),
            "name": payload["name"],
            "permissions": payload.get("permissions", "0"),
        }
        self.created_roles.append((guild_id, payload))
        self.roles.append(role)
        return dict(role)

    def modify_guild_role(self, guild_id, role_id, payload):
        self.modified_roles.append((guild_id, role_id, payload))
        for role in self.roles:
            if str(role["id"]) == str(role_id):
                role.update(payload)
                return dict(role)
        raise AssertionError(f"unknown role {role_id}")

    def get_channel(self, channel_id):
        channel = self.channels.get(str(channel_id))
        return dict(channel) if isinstance(channel, dict) else None

    def get_guild_channels(self, guild_id):
        return [
            dict(channel)
            for channel in self.channels.values()
            if str(channel.get("guild_id")) == str(guild_id)
        ]

    def create_channel(self, guild_id, payload):
        channel_id = self._next()
        channel = {
            "id": channel_id,
            "guild_id": guild_id,
            "name": payload.get("name"),
            "type": payload.get("type", 0),
            "topic": payload.get("topic"),
            "permission_overwrites": payload.get("permission_overwrites", []),
        }
        for key, value in payload.items():
            channel.setdefault(key, value)
        self.channels[channel_id] = channel
        return dict(channel)

    def modify_channel(self, channel_id, payload):
        self.modified_channels.append((str(channel_id), payload))
        channel = self.channels.get(str(channel_id), {"id": str(channel_id)})
        updated = {**channel, **payload, "id": str(channel_id)}
        self.channels[str(channel_id)] = updated
        return dict(updated)

    def delete_channel(self, channel_id):
        self.deleted_channels.append(str(channel_id))
        self.channels.pop(str(channel_id), None)

    def get_active_guild_threads(self, guild_id):
        return {"threads": [dict(thread) for thread in self.threads]}

    def get_archived_public_threads(self, channel_id, *, before=None, limit=100):
        return {"threads": [], "has_more": False}

    def create_forum_thread(self, channel_id, *, name, content, applied_tags=None):
        thread = {
            "id": self._next(),
            "guild_id": "100",
            "parent_id": str(channel_id),
            "type": 11,
            "name": name,
            "thread_metadata": {"archived": False},
        }
        self.threads.append(thread)
        return dict(thread)

    def create_message(self, channel_id, content):
        if self.raise_on_message_channel == str(channel_id):
            raise RuntimeError(f"simulated failure {self.token}")
        message_id = self._next()
        self.messages.append((str(channel_id), content))
        self.history.setdefault(str(channel_id), []).append(
            {
                "id": message_id,
                "content": content,
                "timestamp": "2024-01-01T00:00:00+00:00",
                "author": {"id": "bot1", "username": "thevoid_bot"},
            }
        )
        return {"id": message_id, "content": content}

    def edit_message(self, channel_id, message_id, content):
        return {"id": str(message_id), "content": content}

    def delete_message(self, channel_id, message_id):
        history = self.history.get(str(channel_id), [])
        self.history[str(channel_id)] = [
            message
            for message in history
            if str(message.get("id")) != str(message_id)
        ]

    def get_messages(self, channel_id, *, after=None, limit=100):
        items = list(self.history.get(str(channel_id), []))
        if after is not None:
            try:
                after_id = int(after)
            except ValueError:
                after_id = -1
            items = [item for item in items if int(str(item["id"])) > after_id]
        return sorted(items, key=lambda item: int(str(item["id"])))[:limit]

    def pin_message(self, channel_id, message_id):
        self.pins.setdefault(str(channel_id), []).append(str(message_id))

    def unpin_message(self, channel_id, message_id):
        pinned = self.pins.get(str(channel_id), [])
        self.pins[str(channel_id)] = [
            item for item in pinned if str(item) != str(message_id)
        ]

    def get_pinned_messages(self, channel_id):
        return [
            {"id": item, "content": ""}
            for item in self.pins.get(str(channel_id), [])
        ]

    def bulk_overwrite_guild_commands(self, application_id, guild_id, commands):
        self.bulk_command_calls.append((application_id, guild_id, commands))
        return list(commands)

    def create_interaction_response(self, interaction_id, interaction_token, payload):
        self.interaction_callbacks.append(
            (interaction_id, interaction_token, payload)
        )
        return None

    def edit_original_interaction_response(
        self, application_id, interaction_token, payload
    ):
        self.interaction_followups.append(
            (application_id, interaction_token, payload)
        )
        return {"content": payload.get("content")}


class ChangelogLogUnitTests(unittest.TestCase):
    def test_format_entry_localized_examples_have_timestamp_and_details(self):
        self.assertEqual(
            format_changelog_entry(
                "en", "channel_created", name="Z", timestamp=TIMESTAMP
            ),
            f"[{TIMESTAMP}] Created channel 'Z'",
        )
        self.assertEqual(
            format_changelog_entry(
                "es", "channel_created", name="Z", timestamp=TIMESTAMP
            ),
            f"[{TIMESTAMP}] Se creó el canal 'Z'",
        )
        self.assertEqual(
            format_changelog_entry(
                "en",
                "channel_moved",
                name="Q",
                category="C",
                timestamp=TIMESTAMP,
            ),
            f"[{TIMESTAMP}] Moved channel 'Q' to category 'C'",
        )
        self.assertEqual(
            format_changelog_entry(
                "es",
                "channel_moved",
                name="Q",
                category="C",
                timestamp=TIMESTAMP,
            ),
            f"[{TIMESTAMP}] Se movió el canal 'Q' a la categoría 'C'",
        )
        self.assertEqual(
            format_changelog_entry(
                "en",
                "access_granted",
                user="user",
                channel="channel",
                timestamp=TIMESTAMP,
            ),
            f"[{TIMESTAMP}] Granted access for @user to #channel",
        )
        self.assertEqual(
            format_changelog_entry(
                "es",
                "access_granted",
                user="usuario",
                channel="canal",
                timestamp=TIMESTAMP,
            ),
            f"[{TIMESTAMP}] Se otorgó acceso a @usuario en #canal",
        )
        es_role = format_changelog_entry(
            "es",
            "role_updated",
            name="X",
            previous_permissions="8",
            permissions="0",
            timestamp=TIMESTAMP,
        )
        self.assertIn("Se cambió el rol 'X'", es_role)
        self.assertIn("de 8 a 0", es_role)

    def test_bot_profile_changes_localizes_empty_fallback(self):
        self.assertEqual(bot_profile_changes("en", {"username": None}), "no changes")
        self.assertEqual(bot_profile_changes("es", {}), "sin cambios")

    def test_every_action_formats_in_both_locales_with_utc_timestamp(self):
        cases = {
            "channel_created": {"name": "Z"},
            "channel_marked": {"name": "Z", "mark": "ooc"},
            "channel_renamed": {"previous_name": "Old", "name": "New"},
            "channel_moved": {"name": "Q", "category": "C"},
            "channel_updated": {"name": "Z", "details": "topic"},
            "channel_read_only": {"name": "Z"},
            "channel_copied": {"count": 2, "source": "S", "target": "T"},
            "forum_migrated": {"source": "S", "name": "F"},
            "channel_deleted": {"name": "Z"},
            "role_created": {"name": "X"},
            "role_updated": {
                "name": "X",
                "previous_permissions": "8",
                "permissions": "0",
            },
            "visibility_restricted": {"name": "Z", "ranks": "officer"},
            "visibility_unrestricted": {"name": "Z", "ranks": "none"},
            "access_granted": {"user": "u", "channel": "c"},
            "access_revoked": {"user": "u", "channel": "c"},
            "message_published": {
                "message_type": "notice",
                "locale": "en",
                "channel": "c",
            },
            "message_updated": {
                "message_id": "1",
                "channel": "c",
                "message_type": "notice",
                "locale": "en",
            },
            "message_deleted": {"message_id": "1", "channel": "c"},
            "maintenance_enabled": {},
            "maintenance_disabled": {},
            "bot_profile_updated": {"changes": "nick='bot'"},
            "commands_synced": {"count": 1, "names": "/create"},
        }
        for action, details in cases.items():
            with self.subTest(action=action):
                en = format_changelog_entry("en", action, **details)
                es = format_changelog_entry("es", action, **details)
                self.assertNotEqual(en, es)
                self.assertNotIn("{", en)
                self.assertNotIn("{", es)
        default_entry = format_changelog_entry("en", "channel_created", name="Z")
        self.assertRegex(default_entry, TIMESTAMP_PATTERN)

    def test_missing_changelog_channel_id_warns_once_and_skips_send(self):
        class Client:
            def __init__(self):
                self.messages = []

            def create_message(self, channel_id, content):
                self.messages.append((channel_id, content))
                return {"id": "1"}

        client = Client()
        logger = ChangelogLogger(
            client,
            make_manifest(changelog_channel_id=None),
            command="channel create",
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertFalse(logger.log("channel_created", name="Z"))
            self.assertFalse(logger.log("channel_deleted", name="Y"))
        self.assertEqual(client.messages, [])
        warning_lines = [
            line for line in err.getvalue().splitlines() if "changelog_channel_id" in line
        ]
        self.assertEqual(len(warning_lines), 1)
        self.assertIn("theVoid changelog ensure", err.getvalue())

    def test_configured_send_failure_raises_actionable_error_with_context(self):
        class Client:
            token = "super-secret-token"

            def create_message(self, channel_id, content):
                raise RuntimeError(f"boom {self.token}")

        logger = ChangelogLogger(
            Client(), make_manifest(), command="channel create"
        )
        with self.assertRaises(ChangelogLogError) as ctx:
            logger.log("channel_created", name="Z")
        message = str(ctx.exception)
        self.assertIn("900", message)
        self.assertIn("channel create", message)
        self.assertIn("boom", message)
        self.assertIn("theVoid changelog ensure", message)
        self.assertIn("theVoid doctor", message)
        self.assertNotIn("super-secret-token", message)

    def test_recursion_guard_and_secret_redaction(self):
        manifest = make_manifest()

        class Client:
            token = "super-secret-token"

            def __init__(self):
                self.sent = []
                self.nested = None

            def create_message(self, channel_id, content):
                self.sent.append((channel_id, content))
                self.nested.log("channel_deleted", name="nested")
                return {"id": f"m{len(self.sent)}"}

        client = Client()
        client.nested = ChangelogLogger(client, manifest, command="nested")
        logger = ChangelogLogger(client, manifest, command="channel create")
        self.assertTrue(logger.log("channel_created", name="super-secret-token"))
        self.assertEqual(len(client.sent), 1)
        _, content = client.sent[0]
        self.assertIn("[redacted]", content)
        self.assertNotIn("super-secret-token", content)
        self.assertNotIn("nested", content)


class ChangelogCliLoggingTests(unittest.TestCase):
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
        env_path = self.config_dir / "srv.env"
        env_path.write_text(
            "DISCORD_BOT_TOKEN=very-secret-token\nDISCORD_CLIENT_ID=200\n",
            encoding="utf-8",
        )
        os.chmod(env_path, 0o600)

    def write_manifest(
        self,
        *,
        locale="en",
        changelog_channel_id="900",
        ranks=None,
        enabled_commands=None,
    ):
        payload = {
            "slug": "srv",
            "name": "Server",
            "guild_id": "100",
            "client_id": "200",
            "owner_id": "300",
            "locale": locale,
        }
        if changelog_channel_id is not None:
            payload["changelog_channel_id"] = changelog_channel_id
        if ranks is not None:
            payload["ranks"] = ranks
        if enabled_commands is not None:
            payload["enabled_commands"] = enabled_commands
        path = self.project / ".thevoid.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def run_cli(self, argv, fake):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("thevoid.cli.DiscordClient", return_value=fake):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def assert_logged(self, fake, expected, *, locale="en"):
        logs = fake.changelog_messages()
        self.assertTrue(logs, f"expected changelog entry for {expected!r}")
        for log in logs:
            self.assertRegex(log, TIMESTAMP_PATTERN)
        self.assertTrue(
            any(expected in log for log in logs),
            f"expected {expected!r} in {logs!r}",
        )
        self.assertNotIn("very-secret-token", "\n".join(logs))

    def test_channel_create_and_mark_are_logged_localized(self):
        for locale, created, marked in (
            ("en", "Created channel 'Z'", "Marked channel 'roleplay' as 'ooc'"),
            ("es", "Se creó el canal 'Z'", "Se marcó el canal 'roleplay' como 'ooc'"),
        ):
            with self.subTest(locale=locale, action="create"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["channel", "create", "--name", "Z", "--mark", "ic"], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, created)
            with self.subTest(locale=locale, action="mark"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["channel", "mark", "--channel", "chan1", "--mark", "ooc"],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, marked)

    def _stabilize_bot_overwrites(self, fake):
        fake.channels["chan1"]["permission_overwrites"] = [
            {
                "id": "bot1",
                "type": 1,
                "allow": str(BOT_OVERWRITE_ALLOW),
                "deny": "0",
            }
        ]

    def test_channel_rename_and_move_are_logged_localized(self):
        for locale, renamed, moved in (
            (
                "en",
                "Renamed channel 'roleplay' to 'Renamed'",
                "Moved channel 'roleplay' to category 'cat1'",
            ),
            (
                "es",
                "Se renombró el canal 'roleplay' a 'Renamed'",
                "Se movió el canal 'roleplay' a la categoría 'cat1'",
            ),
        ):
            with self.subTest(locale=locale, action="rename"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                self._stabilize_bot_overwrites(fake)
                code, _, err = self.run_cli(
                    ["channel", "rename", "--channel", "chan1", "--name", "Renamed"],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, renamed)
            with self.subTest(locale=locale, action="move"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                self._stabilize_bot_overwrites(fake)
                code, _, err = self.run_cli(
                    ["channel", "move", "--channel", "chan1", "--category", "cat1"],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, moved)

    def test_channel_rename_topic_omits_unchanged_permission_overwrites(self):
        self.write_manifest()
        fake = FakeDiscord()
        self._stabilize_bot_overwrites(fake)
        code, _, err = self.run_cli(
            ["channel", "rename", "--channel", "chan1", "--topic", "new topic"],
            fake,
        )
        self.assertEqual(code, 0, err)
        logs = fake.changelog_messages()
        self.assertEqual(len(logs), 1)
        self.assertIn("Updated channel 'roleplay' (topic)", logs[0])
        self.assertNotIn("permission_overwrites", logs[0])
        self.assertNotIn("Renamed channel", logs[0])
        self.assertNotIn("Moved channel", logs[0])

    def test_channel_rename_name_and_parent_logs_both_transitions(self):
        self.write_manifest()
        fake = FakeDiscord()
        self._stabilize_bot_overwrites(fake)
        code, _, err = self.run_cli(
            [
                "channel",
                "rename",
                "--channel",
                "chan1",
                "--name",
                "Renamed",
                "--category",
                "cat1",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        logs = fake.changelog_messages()
        self.assertEqual(len(logs), 2)
        self.assertIn("Renamed channel 'roleplay' to 'Renamed'", logs[0])
        self.assertIn("Moved channel 'Renamed' to category 'cat1'", logs[1])
        self.assertNotIn("permission_overwrites", "\n".join(logs))

    def test_channel_mark_normalizes_mark_in_log(self):
        self.write_manifest()
        fake = FakeDiscord()
        code, _, err = self.run_cli(
            ["channel", "mark", "--channel", "chan1", "--mark", "IC"], fake
        )
        self.assertEqual(code, 0, err)
        self.assert_logged(fake, "Marked channel 'roleplay' as 'ic'")

    def test_channel_read_only_copy_delete_are_logged_localized(self):
        for locale, read_only, copied, deleted in (
            (
                "en",
                "Set channel 'roleplay' to read-only",
                "Copied 1 message(s) from channel 'src1' to channel 'dst1'",
                "Deleted channel 'roleplay'",
            ),
            (
                "es",
                "Se configuró el canal 'roleplay' como solo lectura",
                "Se copiaron 1 mensaje(s) del canal 'src1' al canal 'dst1'",
                "Se eliminó el canal 'roleplay'",
            ),
        ):
            with self.subTest(locale=locale, action="read-only"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["channel", "read-only", "--channel", "chan1"], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, read_only)
            with self.subTest(locale=locale, action="copy"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["channel", "copy", "--source", "src1", "--target", "dst1"],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, copied)
            with self.subTest(locale=locale, action="delete"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["channel", "delete", "--channel", "chan1", "--confirm"], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, deleted)

    def test_channel_migrate_forum_is_logged_localized(self):
        def forum_result():
            return {
                "dry_run": False,
                "source_channel_id": "src1",
                "forum": {
                    "action": "create",
                    "channel_id": "forum1",
                    "name": "profiles",
                    "default_forum_layout": 1,
                    "default_sort_order": 1,
                },
                "tags": [],
                "thread_count": 0,
                "source_messages": 0,
                "attachments": 0,
                "urls": 0,
                "directory_entries": [],
                "archive": {
                    "dry_run": False,
                    "changed": True,
                    "applied": True,
                    "channel_id": "src1",
                },
            }

        for locale, expected in (
            ("en", "Migrated channel 'src1' to forum 'profiles'"),
            ("es", "Se migró el canal 'src1' al foro 'profiles'"),
        ):
            with self.subTest(locale=locale):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                with mock.patch(
                    "thevoid.cli_handlers.migrate_channel_to_forum",
                    return_value=forum_result(),
                ):
                    code, _, err = self.run_cli(
                        ["channel", "migrate-forum", "--source", "src1"], fake
                    )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, expected)

    def test_roles_ensure_logs_created_and_updated_roles_localized(self):
        for locale, created, updated in (
            (
                "en",
                "Created role 'initiate'",
                "Changed role 'officer' permissions from 2048 to 0",
            ),
            (
                "es",
                "Se creó el rol 'initiate'",
                "Se cambió el rol 'officer': permisos de 2048 a 0",
            ),
        ):
            with self.subTest(locale=locale):
                self.write_manifest(
                    locale=locale, ranks={"initiate": "", "officer": "501"}
                )
                fake = FakeDiscord()
                code, _, err = self.run_cli(["roles", "ensure"], fake)
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, created)
                self.assert_logged(fake, updated)

    def test_visibility_apply_logs_applied_channel_localized(self):
        for locale, expected in (
            (
                "en",
                "Updated visibility for channel 'roleplay' (restricted; ranks: officer)",
            ),
            (
                "es",
                "Se actualizó la visibilidad del canal 'roleplay' "
                "(restringido; rangos: officer)",
            ),
        ):
            with self.subTest(locale=locale):
                self.write_manifest(locale=locale, ranks={"officer": "501"})
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["visibility", "apply", "--channel", "chan1", "--rank", "officer"],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, expected)

    def test_access_grant_and_revoke_log_each_user_localized(self):
        for locale, granted, revoked in (
            (
                "en",
                "Granted access for @user1 to #chan1",
                "Revoked access for @user1 from #chan1",
            ),
            (
                "es",
                "Se otorgó acceso a @user1 en #chan1",
                "Se revocó el acceso a @user1 en #chan1",
            ),
        ):
            with self.subTest(locale=locale, action="grant"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    [
                        "access",
                        "grant",
                        "--channel",
                        "chan1",
                        "--user",
                        "user1",
                        "--user",
                        "user2",
                    ],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, granted)
                self.assertEqual(len(fake.changelog_messages()), 2)
            with self.subTest(locale=locale, action="revoke"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    [
                        "access",
                        "revoke",
                        "--channel",
                        "chan1",
                        "--user",
                        "user1",
                    ],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, revoked)

    def test_messages_publish_update_delete_are_logged_localized(self):
        for locale, published, updated, deleted in (
            (
                "en",
                "Published message (notice/en) in channel 'chan1'",
                "Updated message 5001 in channel 'chan1' (notice/en)",
                "Deleted message 5001 from channel 'chan1'",
            ),
            (
                "es",
                "Se publicó un mensaje (notice/es) en el canal 'chan1'",
                "Se actualizó el mensaje 5001 en el canal 'chan1' (notice/es)",
                "Se eliminó el mensaje 5001 del canal 'chan1'",
            ),
        ):
            base_args = [
                "messages",
                "publish",
                "--channel",
                "chan1",
                "--type",
                "notice",
                "--title",
                "Notice",
                "--body",
                "Body",
            ]
            with self.subTest(locale=locale, action="publish"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(base_args, fake)
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, published)
            with self.subTest(locale=locale, action="update"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    base_args + ["--message-id", "5001"], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, updated)
            with self.subTest(locale=locale, action="delete"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    [
                        "messages",
                        "delete",
                        "--channel",
                        "chan1",
                        "--message-id",
                        "5001",
                        "--confirm",
                    ],
                    fake,
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, deleted)

    def test_maintenance_enable_and_disable_are_logged_localized(self):
        for locale, enabled, disabled in (
            ("en", "Enabled maintenance mode", "Disabled maintenance mode"),
            (
                "es",
                "Se activó el modo mantenimiento",
                "Se desactivó el modo mantenimiento",
            ),
        ):
            with self.subTest(locale=locale):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                state = self.root / f"state-{locale}"
                code, _, err = self.run_cli(
                    ["maintenance", "on", "--state-dir", str(state)], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, enabled)
                code, _, err = self.run_cli(
                    ["maintenance", "off", "--state-dir", str(state)], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, disabled)

    def test_bot_profile_sync_and_commands_sync_are_logged_localized(self):
        for locale, profile_text, commands_text in (
            (
                "en",
                "Updated bot profile: username='NewName', "
                "application name='NewName', nick='NewName'",
                "Synchronized 1 guild command(s): /create",
            ),
            (
                "es",
                "Se actualizó el perfil del bot: usuario='NewName', "
                "nombre de la aplicación='NewName', apodo='NewName'",
                "Se sincronizaron 1 comando(s) del gremio: /create",
            ),
        ):
            with self.subTest(locale=locale, action="bot-profile"):
                self.write_manifest(locale=locale)
                fake = FakeDiscord()
                code, _, err = self.run_cli(
                    ["bot-profile", "--sync", "--name", "NewName"], fake
                )
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, profile_text)
            with self.subTest(locale=locale, action="commands"):
                self.write_manifest(locale=locale, enabled_commands=["create"])
                fake = FakeDiscord()
                code, _, err = self.run_cli(["commands", "sync"], fake)
                self.assertEqual(code, 0, err)
                self.assert_logged(fake, commands_text)

    def _slash_interaction(self, name, options, *, user_id="300"):
        return {
            "id": "int-1",
            "type": APPLICATION_COMMAND,
            "token": "interaction-token-secret",
            "application_id": "200",
            "channel_id": "chan1",
            "data": {"name": name, "options": options},
            "member": {"user": {"id": user_id}, "permissions": "0"},
        }

    def test_slash_create_and_invite_log_when_changelog_configured(self):
        for locale, created, granted in (
            (
                "en",
                "Created channel 'sala-nueva'",
                "Granted access for @555 to #chan1",
            ),
            (
                "es",
                "Se creó el canal 'sala-nueva'",
                "Se otorgó acceso a @555 en #chan1",
            ),
        ):
            with self.subTest(locale=locale, command="create"):
                fake = FakeDiscord()
                manifest = make_manifest(
                    locale=locale, enabled_commands=("create", "invite")
                )
                handle_interaction(
                    fake,
                    manifest,
                    self._slash_interaction(
                        "create",
                        [{"name": "name", "value": "sala-nueva"}],
                    ),
                    credentials=SimpleNamespace(
                        bot_token=fake.token, client_id="200"
                    ),
                )
                self.assert_logged(fake, created)
            with self.subTest(locale=locale, command="invite"):
                fake = FakeDiscord()
                manifest = make_manifest(
                    locale=locale, enabled_commands=("create", "invite")
                )
                handle_interaction(
                    fake,
                    manifest,
                    self._slash_interaction(
                        "invite",
                        [{"name": "user", "value": "555"}],
                    ),
                    credentials=SimpleNamespace(
                        bot_token=fake.token, client_id="200"
                    ),
                )
                self.assert_logged(fake, granted)

    def test_slash_changelog_failure_is_reported_in_interaction_response(self):
        fake = FakeDiscord()
        fake.raise_on_message_channel = "900"
        manifest = make_manifest(enabled_commands=("create",))
        handle_interaction(
            fake,
            manifest,
            self._slash_interaction(
                "create",
                [{"name": "name", "value": "sala-nueva"}],
            ),
            credentials=SimpleNamespace(bot_token=fake.token, client_id="200"),
        )
        self.assertEqual(len(fake.interaction_followups), 1)
        content = fake.interaction_followups[0][2]["content"]
        self.assertIn("#changelog", content)
        self.assertIn("900", content)
        self.assertIn("theVoid changelog ensure", content)
        self.assertNotIn("very-secret-token", content)
        self.assertNotIn("interaction-token-secret", content)

    def test_missing_changelog_id_in_cli_warns_once_and_command_succeeds(self):
        self.write_manifest(changelog_channel_id=None)
        fake = FakeDiscord()
        code, out, err = self.run_cli(
            [
                "messages",
                "delete",
                "--channel",
                "chan1",
                "--message-id",
                "1,2",
                "--confirm",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("deleted 2 message(s)", out)
        self.assertEqual(fake.messages, [])
        warning_lines = [
            line for line in err.splitlines() if "changelog_channel_id" in line
        ]
        self.assertEqual(len(warning_lines), 1)
        self.assertIn("theVoid changelog ensure", err)

    def test_configured_changelog_send_failure_returns_actionable_error(self):
        self.write_manifest()
        fake = FakeDiscord()
        fake.raise_on_message_channel = "900"
        code, _, err = self.run_cli(
            ["channel", "rename", "--channel", "chan1", "--name", "Renamed"], fake
        )
        self.assertEqual(code, 1)
        self.assertIn("900", err)
        self.assertIn("channel rename", err)
        self.assertIn("simulated failure", err)
        self.assertIn("theVoid changelog ensure", err)
        self.assertIn("theVoid doctor", err)
        self.assertNotIn("very-secret-token", err)

    def test_dry_run_commands_do_not_log(self):
        self.write_manifest(ranks={"initiate": "", "officer": "501"})
        dry_run_cases = [
            ["channel", "rename", "--channel", "chan1", "--name", "Renamed", "--dry-run"],
            ["channel", "move", "--channel", "chan1", "--category", "cat1", "--dry-run"],
            ["channel", "read-only", "--channel", "chan1", "--dry-run"],
            ["channel", "copy", "--source", "src1", "--target", "dst1", "--dry-run"],
            ["channel", "delete", "--channel", "chan1", "--dry-run"],
            ["roles", "ensure", "--dry-run"],
            [
                "visibility",
                "apply",
                "--channel",
                "chan1",
                "--rank",
                "officer",
                "--dry-run",
            ],
            [
                "messages",
                "publish",
                "--channel",
                "chan1",
                "--type",
                "notice",
                "--title",
                "Notice",
                "--body",
                "Body",
                "--dry-run",
            ],
            [
                "messages",
                "delete",
                "--channel",
                "chan1",
                "--message-id",
                "1",
                "--dry-run",
            ],
            [
                "maintenance",
                "on",
                "--dry-run",
                "--state-dir",
                str(self.root / "state-dry-run"),
            ],
        ]
        for argv in dry_run_cases:
            with self.subTest(argv=argv):
                fake = FakeDiscord()
                code, _, err = self.run_cli(argv, fake)
                self.assertEqual(code, 0, err)
                self.assertEqual(fake.changelog_messages(), [])
        with mock.patch(
            "thevoid.cli_handlers.migrate_channel_to_forum",
            return_value={
                "dry_run": True,
                "source_channel_id": "src1",
                "forum": {
                    "action": "create",
                    "channel_id": None,
                    "name": "profiles",
                    "default_forum_layout": 1,
                    "default_sort_order": 1,
                },
                "tags": [],
                "thread_count": 0,
                "source_messages": 0,
                "attachments": 0,
                "urls": 0,
                "directory_entries": [],
                "archive": {
                    "dry_run": True,
                    "changed": True,
                    "applied": False,
                    "channel_id": "src1",
                },
            },
        ):
            fake = FakeDiscord()
            code, _, err = self.run_cli(
                ["channel", "migrate-forum", "--source", "src1", "--dry-run"],
                fake,
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.changelog_messages(), [])

    def test_read_only_commands_do_not_log_or_warn(self):
        self.write_manifest(changelog_channel_id=None, ranks={"officer": "501"})
        cases = [
            ["roles", "list"],
            ["visibility", "audit", "--channel", "chan1", "--rank", "officer"],
            ["messages", "list", "--channel", "chan1"],
            ["bot-profile"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                fake = FakeDiscord()
                code, _, err = self.run_cli(argv, fake)
                self.assertIn(code, (0, 1))
                self.assertEqual(fake.changelog_messages(), [])
                self.assertNotIn("changelog_channel_id", err)


if __name__ == "__main__":
    unittest.main()
