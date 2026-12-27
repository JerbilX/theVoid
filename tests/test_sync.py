import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.config import load_manifest
from thevoid.sync import cursor_path, mirror_sync, run_sync


class FakeSyncClient:
    def __init__(self, channels, messages):
        self.channels = channels
        self.messages = messages
        self.calls = []

    def get_guild_channels(self, guild_id):
        return self.channels

    def get_messages(self, channel_id, *, after=None):
        self.calls.append((str(channel_id), after))
        items = self.messages.get(str(channel_id), [])
        if after is None:
            return list(items)
        return [item for item in items if int(item["id"]) > int(after)]


class SyncTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.state_dir = self.home / ".local" / "state" / "thevoid"
        self.project = self.root / "project"
        self.project.mkdir()
        self.manifest_path = self.project / ".thevoid.json"
        self.manifest_path.write_text(
            json.dumps({"slug": "srv", "guild_id": "100", "client_id": "200"}),
            encoding="utf-8",
        )
        self.manifest = load_manifest(self.manifest_path)
        patcher = mock.patch.dict(
            os.environ,
            {"HOME": str(self.home), "THEVOID_STATE_DIR": str(self.state_dir)},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def mirror_files_text(self):
        mirror = self.manifest.mirror_path
        if not mirror.exists():
            return ""
        return "\n".join(
            path.read_text(encoding="utf-8")
            for path in mirror.rglob("*")
            if path.is_file()
        )


class SyncFilteringTests(SyncTestBase):
    def setUp(self):
        super().setUp()
        self.client = FakeSyncClient(
            channels=[
                {"id": "1", "name": "[IC] Roleplay", "type": 0, "topic": "[IC] Roleplay"},
                {"id": "2", "name": "[OOC] Chat", "type": 0, "topic": "[OOC] Chat"},
                {"id": "3", "name": "misc", "type": 0, "topic": "unmarked"},
            ],
            messages={
                "1": [
                    {
                        "id": "10",
                        "content": "Hola mundo\n[OOC] no persistir\n  [OOC] tampoco",
                        "author": {"username": "Ana"},
                        "timestamp": "t1",
                    },
                    {
                        "id": "11",
                        "content": "[OOC] solo out",
                        "author": {"username": "Beto"},
                        "timestamp": "t2",
                    },
                    {
                        "id": "12",
                        "content": "Segunda linea IC",
                        "author": {"username": "Ana"},
                        "timestamp": "t3",
                    },
                ],
                "2": [
                    {
                        "id": "20",
                        "content": "secret coordination",
                        "author": {"username": "Beto"},
                        "timestamp": "t4",
                    }
                ],
            },
        )

    def test_sync_filters_ooc_lines_and_never_fetches_ooc_channels(self):
        result = run_sync(self.manifest, self.client)
        self.assertEqual(result.messages_written, 2)
        self.assertEqual(self.client.calls, [("1", "0")])
        text = self.mirror_files_text()
        self.assertIn("Hola mundo", text)
        self.assertIn("Segunda linea IC", text)
        self.assertNotIn("no persistir", text)
        self.assertNotIn("tampoco", text)
        self.assertNotIn("solo out", text)
        self.assertNotIn("[OOC]", text)
        self.assertNotIn("secret coordination", text)

    def test_fully_ooc_message_is_not_persisted(self):
        self.client.messages["1"] = [self.client.messages["1"][1]]
        result = run_sync(self.manifest, self.client)
        self.assertEqual(result.messages_written, 0)
        mirror = self.manifest.mirror_path
        self.assertFalse((mirror / "channels").exists())

    def test_changelog_channel_id_is_ignored_even_if_topic_is_ic(self):
        self.manifest_path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "100",
                    "client_id": "200",
                    "changelog_channel_id": "9",
                }
            ),
            encoding="utf-8",
        )
        manifest = load_manifest(self.manifest_path)
        client = FakeSyncClient(
            channels=[
                {"id": "9", "name": "changelog", "type": 0, "topic": "[IC] changelog"},
                {"id": "1", "name": "[IC] RP", "type": 0, "topic": "[IC] RP"},
            ],
            messages={
                "9": [
                    {
                        "id": "90",
                        "content": "internal changelog",
                        "author": {"username": "theVoid"},
                        "timestamp": "t1",
                    }
                ],
                "1": [
                    {
                        "id": "10",
                        "content": "visible",
                        "author": {"username": "Ana"},
                        "timestamp": "t2",
                    }
                ],
            },
        )
        result = run_sync(manifest, client)
        self.assertEqual(result.channels_scanned, 1)
        self.assertEqual(client.calls, [("1", "0")])
        self.assertNotIn("internal changelog", self.mirror_files_text())

    def test_changelog_dual_mark_ooc_is_ignored(self):
        client = FakeSyncClient(
            channels=[
                {"id": "5", "name": "changelog", "type": 0, "topic": "[OOC]"},
                {"id": "1", "name": "[IC] RP", "type": 0, "topic": "[IC] RP"},
            ],
            messages={
                "5": [
                    {
                        "id": "50",
                        "content": "changelog entry",
                        "author": {"username": "theVoid"},
                        "timestamp": "t1",
                    }
                ],
                "1": [
                    {
                        "id": "10",
                        "content": "visible",
                        "author": {"username": "Ana"},
                        "timestamp": "t2",
                    }
                ],
            },
        )
        result = run_sync(self.manifest, client)
        self.assertEqual(result.channels_scanned, 1)
        self.assertEqual(client.calls, [("1", "0")])
        self.assertNotIn("changelog entry", self.mirror_files_text())


class DescendingPaginatedClient:
    def __init__(self, items):
        self.items = items
        self.calls = []

    def get_messages(self, channel_id, *, after=None):
        self.calls.append(after)
        after_id = int(after or 0)
        remaining = sorted(
            (item for item in self.items if int(item["id"]) > after_id),
            key=lambda item: int(item["id"]),
        )
        chunk = remaining[:100]
        return list(reversed(chunk))


class SyncPaginationTests(SyncTestBase):
    def test_descending_multi_page_history_is_complete_and_deduplicated(self):
        items = [
            {
                "id": str(index),
                "content": f"msg-{index:03d}",
                "author": {"username": "Ana"},
                "timestamp": f"t{index}",
            }
            for index in range(1, 151)
        ]
        client = DescendingPaginatedClient(items)

        client.get_guild_channels = lambda guild_id: [
            {"id": "1", "name": "[IC] RP", "type": 0, "topic": "[IC] RP"}
        ]
        result = run_sync(self.manifest, client)
        self.assertEqual(client.calls, ["0", "100"])
        self.assertEqual(result.messages_written, 150)
        text = self.mirror_files_text()
        self.assertEqual(text.count("### "), 150)
        for index in range(1, 151):
            self.assertEqual(text.count(f"msg-{index:03d}"), 1)
        self.assertEqual(
            json.loads(cursor_path("srv").read_text(encoding="utf-8")), {"1": "150"}
        )


class SyncCursorTests(SyncTestBase):
    def test_cursors_live_only_under_state_dir_and_use_after(self):
        client = FakeSyncClient(
            channels=[{"id": "1", "name": "[IC] RP", "type": 0, "topic": "[IC] RP"}],
            messages={
                "1": [
                    {"id": "10", "content": "primero", "author": {"username": "A"}, "timestamp": "t1"},
                    {"id": "12", "content": "segundo", "author": {"username": "A"}, "timestamp": "t2"},
                ]
            },
        )
        run_sync(self.manifest, client)
        state_file = cursor_path("srv")
        self.assertTrue(state_file.exists())
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8")), {"1": "12"})
        mirror = self.manifest.mirror_path
        self.assertFalse(any(path.name.endswith(".json") for path in mirror.rglob("*")))
        self.assertTrue(str(state_file).startswith(str(self.state_dir)))

        client.messages["1"].append(
            {"id": "13", "content": "tercero", "author": {"username": "A"}, "timestamp": "t3"}
        )
        client.calls.clear()
        run_sync(self.manifest, client)
        self.assertEqual(client.calls, [("1", "12")])
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8")), {"1": "13"})
        text = self.mirror_files_text()
        self.assertIn("primero", text)
        self.assertIn("segundo", text)
        self.assertIn("tercero", text)

    def test_state_dir_env_override_is_respected(self):
        override = self.root / "custom-state"
        with mock.patch.dict(os.environ, {"THEVOID_STATE_DIR": str(override)}, clear=False):
            client = FakeSyncClient(
                channels=[{"id": "1", "name": "[IC] RP", "type": 0, "topic": "[IC] RP"}],
                messages={"1": [{"id": "10", "content": "hola", "author": {}, "timestamp": "t"}]},
            )
            run_sync(self.manifest, client)
            self.assertEqual(cursor_path("srv"), override / "srv.cursors.json")
            self.assertTrue((override / "srv.cursors.json").exists())
        self.assertFalse((self.state_dir / "srv.cursors.json").exists())


class MirrorSyncTests(SyncTestBase):
    def setUp(self):
        super().setUp()
        self.mirror = self.manifest.mirror_path
        self.mirror.mkdir()
        (self.mirror / ".git").mkdir()

    def test_mirror_sync_noop_when_tree_clean(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with mock.patch("thevoid.sync.subprocess.run", side_effect=fake_run):
            result = mirror_sync(self.manifest)
        self.assertFalse(result["changed"])
        self.assertFalse(result["committed"])
        self.assertFalse(result["pushed"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-2:], ["status", "--porcelain"])

    def test_mirror_sync_commits_and_pushes_when_changes_exist(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            stdout = " M channels/1.md\n" if "status" in command else ""
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

        with mock.patch("thevoid.sync.subprocess.run", side_effect=fake_run):
            result = mirror_sync(self.manifest)
        self.assertTrue(result["changed"])
        self.assertTrue(result["committed"])
        self.assertTrue(result["pushed"])
        self.assertEqual(calls[1][-2:], ["add", "-A"])
        self.assertIn("commit", calls[2])
        self.assertEqual(calls[3][-3:], ["push", "origin", "main"])


if __name__ == "__main__":
    unittest.main()
