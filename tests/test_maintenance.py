import contextlib
import copy
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.cli import main
from thevoid.config import load_manifest
from thevoid.maintenance import (
    ADD_REACTIONS,
    MAINTENANCE_DENY,
    MaintenanceError,
    disable_maintenance,
    enable_maintenance,
    snapshot_path,
)
from thevoid.channel_core import CREATE_PRIVATE_THREADS, CREATE_PUBLIC_THREADS
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
)

GUILD_ID = "100"
BOT_ID = "900"
ADMIN_ROLE_ID = "400"
RANK_ROLE_ID = "301"
EXCLUDED_RANK_ID = "302"
EVERYONE_ID = "100"


class FakeMaintenanceClient:
    def __init__(self, channels, *, guild_id=GUILD_ID, bot_id=BOT_ID):
        self.guild_id = guild_id
        self.bot_id = bot_id
        self.channels = copy.deepcopy(channels)
        self.modify_calls = []
        self.create_channel_calls = []
        self.create_message_calls = []
        self.pin_calls = []
        self._next_id = 1000

    def get_current_user(self):
        return {"id": self.bot_id}

    def get_guild_channels(self, guild_id):
        if guild_id != self.guild_id:
            raise AssertionError(f"unexpected guild id {guild_id}")
        return copy.deepcopy(self.channels)

    def modify_channel(self, channel_id, payload):
        target = self._find(channel_id)
        self.modify_calls.append((str(channel_id), copy.deepcopy(payload)))
        target.update(copy.deepcopy(payload))
        return copy.deepcopy(target)

    def create_channel(self, guild_id, payload):
        self.create_channel_calls.append((guild_id, copy.deepcopy(payload)))
        self._next_id += 1
        created = copy.deepcopy(payload)
        created["id"] = str(self._next_id)
        created["guild_id"] = guild_id
        created["name"] = payload.get("name")
        created["type"] = payload.get("type", 0)
        self.channels.append(created)
        return copy.deepcopy(created)

    def create_message(self, channel_id, content):
        self._find(channel_id)
        self._next_id += 1
        message_id = str(self._next_id)
        self.create_message_calls.append((str(channel_id), content, message_id))
        return {"id": message_id, "content": content}

    def pin_message(self, channel_id, message_id):
        self.pin_calls.append(("pin", channel_id, message_id))
        raise AssertionError("pin_message must not be called")

    def unpin_message(self, channel_id, message_id):
        self.pin_calls.append(("unpin", channel_id, message_id))
        raise AssertionError("unpin_message must not be called")

    def get_pinned_messages(self, channel_id):
        self.pin_calls.append(("get_pins", channel_id))
        raise AssertionError("get_pinned_messages must not be called")

    def _find(self, channel_id):
        for channel in self.channels:
            if str(channel.get("id")) == str(channel_id):
                return channel
        raise AssertionError(f"unknown channel {channel_id}")


def overwrite(target_id, target_type, allow=0, deny=0):
    return {
        "id": str(target_id),
        "type": target_type,
        "allow": str(allow),
        "deny": str(deny),
    }


def synthetic_channels():
    return [
        {
            "id": "201",
            "guild_id": GUILD_ID,
            "name": "roleplay-room",
            "type": 0,
            "topic": "[IC] Roleplay room",
            "permission_overwrites": [
                overwrite(EVERYONE_ID, 0, allow=SEND_MESSAGES | 1024),
                overwrite(RANK_ROLE_ID, 0, allow=SEND_MESSAGES),
                overwrite(ADMIN_ROLE_ID, 0, allow=SEND_MESSAGES),
            ],
        },
        {
            "id": "202",
            "guild_id": GUILD_ID,
            "name": "[OOC] lobby",
            "type": 2,
            "permission_overwrites": [],
        },
        {
            "id": "203",
            "guild_id": GUILD_ID,
            "name": "[IC] Category",
            "type": 4,
            "permission_overwrites": [overwrite(EVERYONE_ID, 0, deny=1024)],
        },
        {
            "id": "204",
            "guild_id": GUILD_ID,
            "name": "forum-room",
            "type": 15,
            "topic": "[IC] Forum",
            "permission_overwrites": [],
        },
        {
            "id": "205",
            "guild_id": GUILD_ID,
            "name": "notices",
            "type": 0,
            "topic": "[OOC] Server status and maintenance notices",
            "permission_overwrites": [
                overwrite(EVERYONE_ID, 0, allow=SEND_MESSAGES),
                overwrite(BOT_ID, 1, allow=BOT_OVERWRITE_ALLOW),
            ],
        },
        {
            "id": "206",
            "guild_id": GUILD_ID,
            "name": "announcements",
            "type": 5,
            "permission_overwrites": [],
        },
    ]


def write_manifest(root, *, locale="en", ranks=None):
    project = root / "project"
    project.mkdir(parents=True, exist_ok=True)
    payload = {
        "slug": "srv",
        "name": "Server",
        "guild_id": GUILD_ID,
        "client_id": "200",
        "owner_id": "300",
        "locale": locale,
    }
    if ranks is not None:
        payload["ranks"] = ranks
    path = project / ".thevoid.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return load_manifest(path)


class MaintenanceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"

    def _reset_state(self):
        if self.state.exists():
            for path in sorted(self.state.rglob("*"), reverse=True):
                if path.is_file():
                    path.unlink()
                elif path.is_dir():
                    path.rmdir()
            self.state.rmdir()

    def _channel(self, client, channel_id):
        for channel in client.channels:
            if str(channel["id"]) == str(channel_id):
                return channel
        self.fail(f"channel {channel_id} not found")

    def _overwrite_for(self, overwrites, target_id, target_type=0):
        for entry in overwrites:
            if str(entry["id"]) == str(target_id) and int(entry["type"]) == target_type:
                return entry
        return None

    def test_snapshot_and_exact_restore(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        channels = synthetic_channels()
        original = copy.deepcopy(channels)
        client = FakeMaintenanceClient(channels)

        result = enable_maintenance(
            client,
            manifest,
            reason="scheduled update",
            state_dir=self.state,
        )

        self.assertEqual(result["action"], "on")
        self.assertTrue(result["snapshot_written"])
        path = snapshot_path(manifest, self.state)
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        for channel in original:
            saved = snapshot["channels"][channel["id"]]["permission_overwrites"]
            self.assertEqual(saved, channel["permission_overwrites"])

        self.assertEqual(client.pin_calls, [])
        self.assertEqual(len(client.create_message_calls), 1)
        notice_channel, notice, _ = client.create_message_calls[0]
        self.assertEqual(notice_channel, "205")
        self.assertEqual(result["status_channel_name"], "notices")
        self.assertIn("Maintenance mode enabled", notice)
        self.assertIn("The Void seals the gates", notice)
        self.assertIn("scheduled update", notice)

        room = self._channel(client, "201")
        everyone = self._overwrite_for(room["permission_overwrites"], EVERYONE_ID)
        self.assertEqual(int(everyone["deny"]) & MAINTENANCE_DENY, MAINTENANCE_DENY)
        self.assertEqual(int(everyone["allow"]) & MAINTENANCE_DENY, 0)
        rank = self._overwrite_for(room["permission_overwrites"], RANK_ROLE_ID)
        self.assertEqual(int(rank["deny"]) & MAINTENANCE_DENY, MAINTENANCE_DENY)
        admin = self._overwrite_for(room["permission_overwrites"], ADMIN_ROLE_ID)
        self.assertEqual(admin, overwrite(ADMIN_ROLE_ID, 0, allow=SEND_MESSAGES))
        bot = self._overwrite_for(room["permission_overwrites"], BOT_ID, 1)
        self.assertEqual(int(bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        self.assertEqual(int(bot["deny"]) & BOT_OVERWRITE_ALLOW, 0)

        status = self._channel(client, "205")
        self.assertTrue(str(status["topic"]).startswith("[OOC] "))
        status_everyone = self._overwrite_for(status["permission_overwrites"], EVERYONE_ID)
        self.assertEqual(
            int(status_everyone["deny"]) & MAINTENANCE_DENY, MAINTENANCE_DENY
        )
        status_bot = self._overwrite_for(status["permission_overwrites"], BOT_ID, 1)
        self.assertEqual(int(status_bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        general_ids = {entry["channel_id"] for entry in result["channels"]}
        self.assertNotIn("205", general_ids)
        self.assertNotIn("206", general_ids)
        self.assertEqual({entry["channel_id"] for entry in result["channels"]}, {"201", "202", "203", "204"})
        self.assertEqual(self._channel(client, "206")["permission_overwrites"], [])

        off = disable_maintenance(client, manifest, state_dir=self.state)
        self.assertEqual(off["action"], "off")
        self.assertTrue(off["snapshot_deleted"])
        self.assertFalse(path.exists())
        self.assertEqual(client.pin_calls, [])
        self.assertEqual(len(client.create_message_calls), 2)
        self.assertIn("Maintenance mode disabled", client.create_message_calls[1][1])
        self.assertIn("The gates reopen", client.create_message_calls[1][1])
        for channel in original:
            restored = self._channel(client, channel["id"])
            self.assertEqual(restored["permission_overwrites"], channel["permission_overwrites"])
        patched_ids = {call[0] for call in client.modify_calls}
        self.assertNotIn("206", patched_ids)

    def test_maintenance_on_is_fail_loud_when_snapshot_exists(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        client = FakeMaintenanceClient(synthetic_channels())
        enable_maintenance(client, manifest, state_dir=self.state)
        path = snapshot_path(manifest, self.state)
        before = path.read_bytes()
        modify_count = len(client.modify_calls)

        with self.assertRaises(MaintenanceError) as ctx:
            enable_maintenance(client, manifest, state_dir=self.state)
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(client.modify_calls), modify_count)

        with self.assertRaises(MaintenanceError):
            enable_maintenance(client, manifest, state_dir=self.state, dry_run=True)
        self.assertEqual(path.read_bytes(), before)

    def test_snapshot_write_failure_does_not_mutate_channels(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        client = FakeMaintenanceClient(synthetic_channels())
        with mock.patch(
            "thevoid.maintenance._write_snapshot",
            side_effect=MaintenanceError("simulated snapshot write failure"),
        ):
            with self.assertRaises(MaintenanceError) as ctx:
                enable_maintenance(client, manifest, state_dir=self.state)
        self.assertIn("simulated snapshot write failure", str(ctx.exception))
        self.assertEqual(client.modify_calls, [])
        self.assertEqual(client.create_channel_calls, [])
        self.assertEqual(client.create_message_calls, [])
        self.assertEqual(client.pin_calls, [])
        self.assertFalse(snapshot_path(manifest, self.state).exists())

    def test_snapshot_race_does_not_mutate_channels(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        path = snapshot_path(manifest, self.state)

        class RacingSnapshotClient(FakeMaintenanceClient):
            def get_guild_channels(self, guild_id):
                result = super().get_guild_channels(guild_id)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
                return result

        client = RacingSnapshotClient(synthetic_channels())
        with self.assertRaises(MaintenanceError) as ctx:
            enable_maintenance(client, manifest, state_dir=self.state)
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(client.modify_calls, [])
        self.assertEqual(client.create_channel_calls, [])
        self.assertEqual(client.create_message_calls, [])
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")

    def test_maintenance_off_fails_loud_without_snapshot(self):
        manifest = write_manifest(self.root)
        client = FakeMaintenanceClient(synthetic_channels())
        with self.assertRaises(MaintenanceError) as ctx:
            disable_maintenance(client, manifest, state_dir=self.state)
        self.assertIn("no active maintenance snapshot", str(ctx.exception))
        self.assertEqual(client.modify_calls, [])
        self.assertEqual(client.create_message_calls, [])

    def test_admin_role_and_rank_exclusion_preserve_admin_and_bot(self):
        manifest = write_manifest(
            self.root, ranks={"player": RANK_ROLE_ID, "excluded": EXCLUDED_RANK_ID}
        )
        channels = synthetic_channels()
        channels[0]["permission_overwrites"].append(
            overwrite(EXCLUDED_RANK_ID, 0, allow=SEND_MESSAGES)
        )
        client = FakeMaintenanceClient(channels)
        enable_maintenance(
            client,
            manifest,
            admin_role=EXCLUDED_RANK_ID,
            state_dir=self.state,
        )
        room = self._channel(client, "201")
        excluded = self._overwrite_for(room["permission_overwrites"], EXCLUDED_RANK_ID)
        self.assertEqual(excluded, overwrite(EXCLUDED_RANK_ID, 0, allow=SEND_MESSAGES))
        self.assertIsNone(
            self._overwrite_for(
                self._channel(client, "202")["permission_overwrites"], EXCLUDED_RANK_ID
            )
        )
        self.assertEqual(client.pin_calls, [])
        self.assertEqual(len(client.create_message_calls), 1)

    def test_dry_run_on_and_off_do_not_mutate_or_touch_snapshot(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        client = FakeMaintenanceClient(synthetic_channels())
        dry_on = enable_maintenance(client, manifest, state_dir=self.state, dry_run=True)
        self.assertTrue(dry_on["dry_run"])
        self.assertFalse(dry_on["snapshot_written"])
        self.assertFalse(snapshot_path(manifest, self.state).exists())
        self.assertEqual(client.modify_calls, [])
        self.assertEqual(client.create_channel_calls, [])
        self.assertEqual(client.create_message_calls, [])
        self.assertEqual(client.pin_calls, [])

        enable_maintenance(client, manifest, state_dir=self.state)
        denied_room = copy.deepcopy(self._channel(client, "201")["permission_overwrites"])
        modify_count = len(client.modify_calls)
        message_count = len(client.create_message_calls)
        path = snapshot_path(manifest, self.state)

        dry_off = disable_maintenance(client, manifest, state_dir=self.state, dry_run=True)
        self.assertTrue(dry_off["dry_run"])
        self.assertFalse(dry_off["snapshot_deleted"])
        self.assertTrue(path.exists())
        self.assertEqual(len(client.modify_calls), modify_count)
        self.assertEqual(len(client.create_message_calls), message_count)
        self.assertEqual(
            self._channel(client, "201")["permission_overwrites"], denied_room
        )
        self.assertIn("205", dry_off["restored"])

    def test_localized_notice_and_status_channel_creation(self):
        cases = (
            (
                "es",
                "avisos",
                "Mantenimiento activado",
                "Mantenimiento finalizado",
                "actualización",
            ),
            (
                "en",
                "notices",
                "Maintenance mode enabled",
                "Maintenance mode disabled",
                "update",
            ),
        )
        for locale, expected_name, expected_on, expected_off, reason in cases:
            with self.subTest(locale=locale):
                self._reset_state()
                manifest = write_manifest(
                    self.root, locale=locale, ranks={"player": RANK_ROLE_ID}
                )
                channels = [c for c in synthetic_channels() if c["id"] != "205"]
                channels.append(
                    {
                        "id": "207",
                        "guild_id": GUILD_ID,
                        "name": "server-status",
                        "type": 0,
                        "topic": "[OOC] Legacy status channel",
                        "permission_overwrites": [],
                    }
                )
                client = FakeMaintenanceClient(channels)
                result = enable_maintenance(
                    client, manifest, reason=reason, state_dir=self.state
                )
                self.assertTrue(result["status_channel_created"])
                self.assertEqual(result["status_channel_name"], expected_name)
                self.assertEqual(len(client.create_channel_calls), 1)
                _, payload = client.create_channel_calls[0]
                self.assertEqual(payload["name"], expected_name)
                self.assertEqual(payload["type"], 0)
                self.assertTrue(payload["topic"].startswith("[OOC] "))
                self.assertIn(
                    "vacío eterno" if locale == "es" else "eternal void",
                    payload["topic"],
                )
                created = self._channel(client, result["status_channel_id"])
                self.assertEqual(created["name"], expected_name)
                self.assertIsNone(created.get("parent_id"))
                created_everyone = self._overwrite_for(
                    created["permission_overwrites"], EVERYONE_ID
                )
                self.assertEqual(
                    int(created_everyone["deny"]) & MAINTENANCE_DENY, MAINTENANCE_DENY
                )
                created_bot = self._overwrite_for(
                    created["permission_overwrites"], BOT_ID, 1
                )
                self.assertEqual(
                    int(created_bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW
                )
                self.assertEqual(client.pin_calls, [])
                legacy = self._channel(client, "207")
                self.assertEqual(legacy["name"], "server-status")
                notice_channel, notice, _ = client.create_message_calls[0]
                self.assertEqual(notice_channel, result["status_channel_id"])
                self.assertIn(expected_on, notice)
                self.assertIn(
                    "El Vacío cierra las puertas"
                    if locale == "es"
                    else "The Void seals the gates",
                    notice,
                )
                label = "Motivo" if locale == "es" else "Reason"
                self.assertIn(f"{label}: {reason}", notice)

                off = disable_maintenance(client, manifest, state_dir=self.state)
                self.assertTrue(off["snapshot_deleted"])
                self.assertIn(expected_off, client.create_message_calls[1][1])
                self.assertIn(
                    "Las puertas vuelven a abrirse"
                    if locale == "es"
                    else "The gates reopen",
                    client.create_message_calls[1][1],
                )
                self.assertEqual(client.pin_calls, [])

    def test_denied_bits_include_all_required_permissions(self):
        self.assertEqual(
            MAINTENANCE_DENY,
            SEND_MESSAGES
            | SEND_MESSAGES_IN_THREADS
            | CREATE_PUBLIC_THREADS
            | CREATE_PRIVATE_THREADS
            | ADD_REACTIONS,
        )
        self.assertEqual(ADD_REACTIONS, 1 << 6)

    def test_restore_failure_keeps_snapshot(self):
        manifest = write_manifest(self.root, ranks={"player": RANK_ROLE_ID})
        client = FakeMaintenanceClient(synthetic_channels())
        enable_maintenance(client, manifest, state_dir=self.state)
        path = snapshot_path(manifest, self.state)
        original_modify = client.modify_channel
        calls = {"count": 0}

        def failing_modify(channel_id, payload):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("simulated restore failure")
            return original_modify(channel_id, payload)

        client.modify_channel = failing_modify
        with self.assertRaises(RuntimeError):
            disable_maintenance(client, manifest, state_dir=self.state)
        self.assertTrue(path.exists())


class MaintenanceCliTests(unittest.TestCase):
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
        os.environ.pop("XDG_STATE_HOME", None)
        self.manifest = {
            "slug": "srv",
            "name": "Server",
            "guild_id": GUILD_ID,
            "client_id": "200",
            "owner_id": "300",
            "locale": "en",
            "ranks": {"player": RANK_ROLE_ID},
        }
        (self.project / ".thevoid.json").write_text(
            json.dumps(self.manifest), encoding="utf-8"
        )
        env_path = self.config_dir / "srv.env"
        env_path.write_text(
            "DISCORD_BOT_TOKEN=synthetic-token\nDISCORD_CLIENT_ID=200\n",
            encoding="utf-8",
        )
        os.chmod(env_path, 0o600)
        self.state = self.root / "state"

    def _run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _fake_client_factory(self, channels):
        created = []

        class FakeClient(FakeMaintenanceClient):
            def __init__(self, token):
                super().__init__(channels)
                created.append(self)

        return FakeClient, created

    def test_cli_on_json_and_off(self):
        fake_cls, created = self._fake_client_factory(synthetic_channels())
        with mock.patch("thevoid.cli.DiscordClient", fake_cls):
            code, out, err = self._run_cli(
                ["maintenance", "on", "--state-dir", str(self.state), "--json"]
            )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["action"], "on")
        self.assertTrue(payload["snapshot_written"])
        self.assertEqual(created[0].pin_calls, [])
        snapshot = self.state / "srv" / "maintenance_snapshot.json"
        self.assertTrue(snapshot.is_file())

        fake_cls, created = self._fake_client_factory(created[0].channels)
        with mock.patch("thevoid.cli.DiscordClient", fake_cls):
            code, out, err = self._run_cli(
                ["maintenance", "off", "--state-dir", str(self.state), "--json"]
            )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["action"], "off")
        self.assertTrue(payload["snapshot_deleted"])
        self.assertFalse(snapshot.exists())
        self.assertEqual(created[0].pin_calls, [])

    def test_cli_off_without_snapshot_returns_one(self):
        fake_cls, _ = self._fake_client_factory(synthetic_channels())
        with mock.patch("thevoid.cli.DiscordClient", fake_cls):
            code, out, err = self._run_cli(
                ["maintenance", "off", "--state-dir", str(self.state)]
            )
        self.assertEqual(code, 1)
        self.assertIn("no active maintenance snapshot", err)
        self.assertEqual(out, "")

    def test_cli_missing_action_returns_one(self):
        code, out, err = self._run_cli(["maintenance"])
        self.assertEqual(code, 1)
        self.assertIn("on or off", err)

    def test_cli_dry_run_without_state_dir_writes_nothing(self):
        fake_cls, created = self._fake_client_factory(synthetic_channels())
        with mock.patch("thevoid.cli.DiscordClient", fake_cls):
            code, out, err = self._run_cli(["maintenance", "on", "--dry-run"])
        self.assertEqual(code, 0, err)
        self.assertIn("would enable", out)
        self.assertFalse((self.home / ".local" / "state" / "thevoid" / "srv").exists())
        self.assertEqual(created[0].modify_calls, [])
        self.assertEqual(created[0].create_message_calls, [])
        self.assertEqual(created[0].pin_calls, [])


if __name__ == "__main__":
    unittest.main()
