from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.bug_reports import (
    BUG_REPORTS_CHANNEL_NAME,
    BUG_REPORTS_EVERYONE_ALLOW,
    BUG_REPORTS_INTRO_MESSAGES,
    audit_bug_reports_channel,
    ensure_bug_reports_channel,
    is_bug_reports_channel,
)
from thevoid.channel_core import ChannelError
from thevoid.cli import main
from thevoid.config import load_manifest
from thevoid.maintenance import MAINTENANCE_DENY, enable_maintenance
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


def _write_manifest(directory: Path, *, locale: str = "en") -> Path:
    path = directory / ".thevoid.json"
    path.write_text(
        json.dumps(
            {
                "slug": "test-server",
                "name": "Test Server",
                "guild_id": "100",
                "owner_id": "owner1",
                "locale": locale,
                "ranks": {"member": "400"},
            }
        ),
        encoding="utf-8",
    )
    return path


class FakeBugReportsClient:
    def __init__(self, channels: list[dict] | None = None):
        self.bot_id = "bot1"
        self.channels = [dict(c) for c in (channels or [])]
        self.created_channels: list[dict] = []
        self.modified_channels: list[tuple[str, dict]] = []
        self.messages: list[tuple[str, str]] = []
        self._next_id = 900

    def get_current_user(self):
        return {"id": self.bot_id, "username": "theVoidBot"}

    def get_guild_channels(self, guild_id: str):
        return [dict(c) for c in self.channels]

    def create_channel(self, guild_id: str, payload: dict):
        self._next_id += 1
        channel = dict(payload)
        channel["id"] = str(self._next_id)
        channel["guild_id"] = guild_id
        self.channels.append(channel)
        self.created_channels.append(dict(channel))
        return dict(channel)

    def modify_channel(self, channel_id: str, payload: dict):
        self.modified_channels.append((channel_id, dict(payload)))
        for channel in self.channels:
            if str(channel.get("id")) == str(channel_id):
                channel.update(payload)
                return dict(channel)
        raise AssertionError(f"channel {channel_id} not found")

    def create_message(self, channel_id: str, content: str):
        msg_id = str(1000 + len(self.messages) + 1)
        self.messages.append((channel_id, content))
        return {"id": msg_id, "channel_id": channel_id, "content": content}


class BugReportsTests(unittest.TestCase):
    def test_ensure_creates_top_level_channel_next_to_notices_and_pings_everyone(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp), locale="en"))
            client = FakeBugReportsClient(
                channels=[
                    {
                        "id": "10",
                        "guild_id": "100",
                        "name": "notices",
                        "type": 0,
                        "parent_id": None,
                        "position": 2,
                        "topic": "[OOC] notices",
                        "permission_overwrites": [],
                    }
                ]
            )

            result = ensure_bug_reports_channel(client, manifest)

            self.assertEqual(result["action"], "created")
            self.assertTrue(result["created"])
            self.assertTrue(result["intro_published"])
            self.assertEqual(len(client.created_channels), 1)
            created = client.created_channels[0]
            self.assertEqual(created["name"], BUG_REPORTS_CHANNEL_NAME)
            self.assertEqual(created["type"], 0)
            self.assertIsNone(created["parent_id"])
            self.assertEqual(created["position"], 3)
            self.assertIn("[OOC]", created["topic"])

            ow_by_id = {ow["id"]: ow for ow in created["permission_overwrites"]}
            self.assertEqual(
                int(ow_by_id["100"]["allow"]) & BUG_REPORTS_EVERYONE_ALLOW,
                BUG_REPORTS_EVERYONE_ALLOW,
            )
            self.assertEqual(
                int(ow_by_id["100"]["deny"]) & BUG_REPORTS_EVERYONE_ALLOW, 0
            )
            self.assertEqual(
                int(ow_by_id["bot1"]["allow"]) & BOT_OVERWRITE_ALLOW,
                BOT_OVERWRITE_ALLOW,
            )

            self.assertEqual(len(client.messages), 1)
            msg_channel, msg_content = client.messages[0]
            self.assertEqual(msg_channel, created["id"])
            self.assertEqual(msg_content, BUG_REPORTS_INTRO_MESSAGES["en"])
            self.assertIn("@everyone", msg_content)

    def test_ensure_localizes_intro_for_es_and_uses_avisos_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp), locale="es"))
            client = FakeBugReportsClient(
                channels=[
                    {
                        "id": "11",
                        "guild_id": "100",
                        "name": "avisos",
                        "type": 0,
                        "parent_id": None,
                        "position": 0,
                        "topic": "[OOC] avisos",
                        "permission_overwrites": [],
                    }
                ]
            )

            result = ensure_bug_reports_channel(client, manifest)

            self.assertEqual(result["position"], 1)
            self.assertEqual(client.messages[0][1], BUG_REPORTS_INTRO_MESSAGES["es"])
            self.assertIn("@everyone", client.messages[0][1])

    def test_ensure_dry_run_makes_no_mutations(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp)))
            client = FakeBugReportsClient()

            result = ensure_bug_reports_channel(client, manifest, dry_run=True)

            self.assertEqual(result["action"], "would_create")
            self.assertTrue(result["changed"])
            self.assertFalse(result["created"])
            self.assertFalse(result["intro_published"])
            self.assertEqual(client.created_channels, [])
            self.assertEqual(client.messages, [])

    def test_ensure_is_idempotent_and_does_not_resend_intro(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp)))
            client = FakeBugReportsClient()

            first = ensure_bug_reports_channel(client, manifest)
            self.assertEqual(first["action"], "created")
            self.assertEqual(len(client.messages), 1)

            second = ensure_bug_reports_channel(client, manifest)
            self.assertEqual(second["action"], "unchanged")
            self.assertFalse(second["changed"])
            self.assertFalse(second["intro_published"])
            self.assertEqual(len(client.created_channels), 1)
            self.assertEqual(len(client.modified_channels), 0)
            self.assertEqual(len(client.messages), 1)

    def test_ensure_repairs_category_topic_and_rank_denies(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp)))
            client = FakeBugReportsClient(
                channels=[
                    {
                        "id": "55",
                        "guild_id": "100",
                        "name": "bug-reports",
                        "type": 0,
                        "parent_id": "cat1",
                        "position": 4,
                        "topic": "report bugs",
                        "permission_overwrites": [
                            {
                                "id": "100",
                                "type": 0,
                                "allow": "0",
                                "deny": str(SEND_MESSAGES),
                            },
                            {
                                "id": "400",
                                "type": 0,
                                "allow": "0",
                                "deny": str(VIEW_CHANNEL | SEND_MESSAGES),
                            },
                        ],
                    }
                ]
            )

            result = ensure_bug_reports_channel(client, manifest)

            self.assertEqual(result["action"], "updated")
            self.assertTrue(result["updated"])
            self.assertFalse(result["intro_published"])
            self.assertEqual(client.messages, [])
            self.assertEqual(len(client.modified_channels), 1)
            _, patch = client.modified_channels[0]
            self.assertIsNone(patch["parent_id"])
            self.assertIn("[OOC]", patch["topic"])
            ow_by_id = {ow["id"]: ow for ow in patch["permission_overwrites"]}
            self.assertEqual(
                int(ow_by_id["100"]["allow"]) & BUG_REPORTS_EVERYONE_ALLOW,
                BUG_REPORTS_EVERYONE_ALLOW,
            )
            self.assertEqual(int(ow_by_id["100"]["deny"]) & SEND_MESSAGES, 0)
            self.assertNotIn("400", ow_by_id)
            self.assertIn("bot1", ow_by_id)

    def test_ensure_fails_loud_on_duplicate_bug_reports_channels(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp)))
            client = FakeBugReportsClient(
                channels=[
                    {"id": "1", "guild_id": "100", "name": "bug-reports", "type": 0},
                    {"id": "2", "guild_id": "100", "name": "bug-reports", "type": 0},
                ]
            )

            with self.assertRaises(ChannelError):
                ensure_bug_reports_channel(client, manifest)

    def test_maintenance_on_exempts_top_level_bug_reports_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manifest = load_manifest(_write_manifest(tmp_path))
            client = FakeBugReportsClient(
                channels=[
                    {
                        "id": "10",
                        "guild_id": "100",
                        "name": "notices",
                        "type": 0,
                        "parent_id": None,
                        "topic": "[OOC] notices",
                        "permission_overwrites": [],
                    },
                    {
                        "id": "20",
                        "guild_id": "100",
                        "name": "bug-reports",
                        "type": 0,
                        "parent_id": None,
                        "topic": "[OOC] bugs",
                        "permission_overwrites": [
                            {
                                "id": "100",
                                "type": 0,
                                "allow": str(BUG_REPORTS_EVERYONE_ALLOW),
                                "deny": "0",
                            },
                            {
                                "id": "bot1",
                                "type": 1,
                                "allow": str(BOT_OVERWRITE_ALLOW),
                                "deny": "0",
                            },
                        ],
                    },
                    {
                        "id": "30",
                        "guild_id": "100",
                        "name": "general",
                        "type": 0,
                        "parent_id": "cat1",
                        "topic": "[OOC] general",
                        "permission_overwrites": [],
                    },
                    {
                        "id": "40",
                        "guild_id": "100",
                        "name": "bug-reports",
                        "type": 0,
                        "parent_id": "cat1",
                        "topic": "[OOC] nested",
                        "permission_overwrites": [],
                    },
                ]
            )

            self.assertTrue(is_bug_reports_channel(client.channels[1]))
            self.assertFalse(is_bug_reports_channel(client.channels[3]))

            enable_maintenance(client, manifest, state_dir=tmp_path / "state")

            modified_ids = [cid for cid, _ in client.modified_channels]
            self.assertNotIn("20", modified_ids)
            self.assertIn("30", modified_ids)
            self.assertIn("40", modified_ids)
            by_id = {c["id"]: c for c in client.channels}
            nested_everyone = next(
                ow for ow in by_id["40"]["permission_overwrites"] if ow["id"] == "100"
            )
            self.assertEqual(
                int(nested_everyone["deny"]) & MAINTENANCE_DENY, MAINTENANCE_DENY
            )
            top_everyone = next(
                ow for ow in by_id["20"]["permission_overwrites"] if ow["id"] == "100"
            )
            self.assertEqual(int(top_everyone["deny"]) & MAINTENANCE_DENY, 0)

    def test_audit_reports_ok_and_detects_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = load_manifest(_write_manifest(Path(tmp)))
            client = FakeBugReportsClient()
            missing = audit_bug_reports_channel(client, manifest)
            self.assertFalse(missing["found"])

            ensure_bug_reports_channel(client, manifest)
            ok = audit_bug_reports_channel(client, manifest)
            self.assertTrue(ok["found"])
            self.assertTrue(ok["ok"])

            client.channels[0]["parent_id"] = "cat1"
            client.channels[0]["topic"] = "no mark"
            client.channels[0]["permission_overwrites"] = [
                {"id": "100", "type": 0, "allow": "0", "deny": str(SEND_MESSAGES)}
            ]
            drifted = audit_bug_reports_channel(client, manifest)
            self.assertTrue(drifted["found"])
            self.assertFalse(drifted["ok"])
            self.assertFalse(drifted["exists_ok"])
            self.assertFalse(drifted["topic_ok"])
            self.assertFalse(drifted["overwrites_ok"])

    def test_cli_bug_reports_ensure_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = _write_manifest(Path(tmp))
            manifest = load_manifest(manifest_path)
            client = FakeBugReportsClient()
            stdout = io.StringIO()
            with (
                mock.patch("thevoid.cli._api_client", return_value=(manifest, object(), client)),
                contextlib.redirect_stdout(stdout),
            ):
                code = main(["--manifest", str(manifest_path), "bug-reports", "ensure", "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["action"], "created")
            self.assertTrue(payload["intro_published"])


if __name__ == "__main__":
    unittest.main()
