import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.cli import main
from thevoid.config import ConfigError, Manifest
from thevoid.snapshot import build_snapshot


def make_manifest(guild_id="100"):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="200",
        owner_id="owner1",
        locale="en",
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        ranks={},
    )


class FakeSnapshotClient:
    def __init__(self, guild=None, roles=None, channels=None):
        self.calls = []
        self.guild = (
            {
                "id": "100",
                "name": "Black Candle",
                "description": "RP server",
                "owner_id": "owner1",
                "preferred_locale": "en-US",
                "features": ["COMMUNITY", "NEWS"],
                "secret_token": "MUST-NOT-LEAK",
            }
            if guild is None
            else guild
        )
        self.roles = (
            [
                {
                    "id": "100",
                    "name": "@everyone",
                    "position": 0,
                    "color": 0,
                    "hoist": False,
                    "mentionable": False,
                    "managed": False,
                    "permissions": "104324673",
                },
                {
                    "id": "300",
                    "name": "Archivist",
                    "position": 2,
                    "color": 255,
                    "hoist": True,
                    "mentionable": True,
                    "managed": False,
                    "permissions": "0",
                },
                {
                    "id": "200",
                    "name": "theVoid",
                    "position": 5,
                    "color": 0,
                    "hoist": False,
                    "mentionable": False,
                    "managed": True,
                    "permissions": "268435456",
                    "tags": {"bot_id": "bot1"},
                },
            ]
            if roles is None
            else roles
        )
        self.channels = (
            [
                {
                    "id": "c2",
                    "name": "ooc-chat",
                    "type": 0,
                    "position": 2,
                    "parent_id": "cat1",
                    "topic": "OOC talk",
                    "nsfw": False,
                    "rate_limit_per_user": 0,
                    "permission_overwrites": [
                        {"id": "300", "type": 0, "allow": "1024", "deny": "0"},
                        {"id": "u99", "type": 1, "allow": "1024", "deny": "0"},
                        {"id": "100", "type": 0, "allow": "0", "deny": "1024"},
                    ],
                },
                {
                    "id": "cat1",
                    "name": "Hall",
                    "type": 4,
                    "position": 0,
                    "parent_id": None,
                    "topic": None,
                    "nsfw": False,
                    "permission_overwrites": [],
                },
            ]
            if channels is None
            else channels
        )

    def get_guild(self, guild_id):
        self.calls.append(("GET", f"/guilds/{guild_id}"))
        return self.guild

    def get_guild_roles(self, guild_id):
        self.calls.append(("GET", f"/guilds/{guild_id}/roles"))
        return self.roles

    def get_guild_channels(self, guild_id):
        self.calls.append(("GET", f"/guilds/{guild_id}/channels"))
        return self.channels

    def get_channel_messages(self, *args, **kwargs):
        raise AssertionError("snapshot must never read channel messages")


class SnapshotTests(unittest.TestCase):
    def test_build_snapshot_uses_only_metadata_gets_and_resolves_targets(self):
        client = FakeSnapshotClient()
        snap = build_snapshot(client, make_manifest(), captured_at="2026-12-25T12:00:00Z")

        self.assertEqual(
            client.calls,
            [
                ("GET", "/guilds/100"),
                ("GET", "/guilds/100/roles"),
                ("GET", "/guilds/100/channels"),
            ],
        )
        self.assertEqual(snap["captured_at"], "2026-12-25T12:00:00Z")
        self.assertEqual(snap["guild"]["id"], "100")
        self.assertEqual(snap["guild"]["name"], "Black Candle")
        self.assertNotIn("secret_token", snap["guild"])
        self.assertNotIn("MUST-NOT-LEAK", json.dumps(snap))

        self.assertEqual([r["id"] for r in snap["roles"]], ["200", "300", "100"])
        self.assertTrue(snap["roles"][0]["managed"])
        self.assertEqual(snap["roles"][0]["tags"], {"bot_id": "bot1"})
        self.assertFalse(snap["roles"][0]["is_everyone"])
        self.assertTrue(snap["roles"][2]["is_everyone"])
        for field in (
            "id",
            "name",
            "position",
            "color",
            "hoist",
            "mentionable",
            "managed",
            "permissions",
            "tags",
            "is_everyone",
        ):
            self.assertIn(field, snap["roles"][0])

        self.assertEqual([c["id"] for c in snap["channels"]], ["cat1", "c2"])
        overwrites = snap["channels"][1]["permission_overwrites"]
        self.assertEqual(
            [(ow["id"], ow["type"], ow["target_name"]) for ow in overwrites],
            [
                ("100", 0, "@everyone"),
                ("300", 0, "Archivist"),
                ("u99", 1, None),
            ],
        )

    def test_build_snapshot_rejects_invalid_api_shapes(self):
        client = FakeSnapshotClient(roles={"bad": True})
        with self.assertRaises(ConfigError):
            build_snapshot(client, make_manifest())

    def test_cli_snapshot_stdout_and_output_file_never_leak_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            config_dir = home / ".config" / "thevoid"
            config_dir.mkdir(parents=True)
            manifest_path = root / ".thevoid.json"
            manifest_path.write_text(
                json.dumps({"slug": "srv", "guild_id": "100"}),
                encoding="utf-8",
            )
            env_path = config_dir / "srv.env"
            env_path.write_text(
                "DISCORD_BOT_TOKEN=super-secret-snapshot-token\n",
                encoding="utf-8",
            )
            os.chmod(env_path, 0o600)

            fake = FakeSnapshotClient()
            out_path = root / "out" / "snapshot.json"

            with mock.patch.dict(os.environ, {"HOME": str(home)}, clear=False), mock.patch(
                "thevoid.cli.DiscordClient", return_value=fake
            ):
                stdout_buf = io.StringIO()
                with contextlib.redirect_stdout(stdout_buf):
                    rc = main(["--manifest", str(manifest_path), "snapshot", "--json"])
                self.assertEqual(rc, 0)
                parsed = json.loads(stdout_buf.getvalue())
                self.assertEqual(parsed["guild"]["id"], "100")
                self.assertNotIn("super-secret-snapshot-token", stdout_buf.getvalue())

                file_buf = io.StringIO()
                with contextlib.redirect_stdout(file_buf):
                    rc = main(
                        [
                            "--manifest",
                            str(manifest_path),
                            "snapshot",
                            "--output",
                            str(out_path),
                        ]
                    )
                self.assertEqual(rc, 0)
                self.assertIn("snapshot written to", file_buf.getvalue())
                saved = out_path.read_text(encoding="utf-8")
                self.assertEqual(json.loads(saved)["guild"]["id"], "100")
                self.assertNotIn("super-secret-snapshot-token", saved)
