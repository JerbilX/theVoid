import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.channels import (
    ChannelError,
    apply_channel_visibility,
    apply_visibility_overwrites,
    audit_channel_visibility,
    audit_visibility_overwrites,
    ensure_rank_roles,
    list_rank_roles,
)
from thevoid.cli import main
from thevoid.config import Manifest
from thevoid.permissions import (
    ADMINISTRATOR,
    BOT_OVERWRITE_ALLOW,
    LEAST_PRIVILEGE,
    MANAGE_MESSAGES,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


def make_manifest(ranks=None, guild_id="guild1"):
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


class FakeRoleClient:
    def __init__(self, roles=None, channel=None):
        self.roles = list(roles or [])
        self.created = []
        self.modified_roles = []
        self.channel = channel or {
            "id": "chan1",
            "guild_id": "guild1",
            "type": 0,
            "name": "room",
            "permission_overwrites": [],
        }
        self.modified_channels = []
        self._next_role = 900

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def get_guild_roles(self, guild_id):
        return [dict(role) for role in self.roles]

    def create_guild_role(self, guild_id, payload):
        self.created.append((guild_id, payload))
        role = {
            "id": str(self._next_role),
            "name": payload["name"],
            "permissions": payload.get("permissions", "0"),
        }
        self._next_role += 1
        self.roles.append(role)
        return dict(role)

    def modify_guild_role(self, guild_id, role_id, payload):
        self.modified_roles.append((guild_id, role_id, payload))
        for role in self.roles:
            if str(role["id"]) == str(role_id):
                role.update(payload)
                return dict(role)
        raise AssertionError("unknown role")

    def get_channel(self, channel_id):
        return dict(self.channel)

    def modify_channel(self, channel_id, payload):
        self.modified_channels.append((channel_id, payload))
        self.channel["permission_overwrites"] = payload.get(
            "permission_overwrites", self.channel["permission_overwrites"]
        )
        return {"id": channel_id, **payload}


class RankRoleTests(unittest.TestCase):
    def test_ensure_creates_missing_role_with_zero_permissions_idempotently(self):
        client = FakeRoleClient(roles=[])
        manifest = make_manifest({"initiate": "", "member": ""})
        first = ensure_rank_roles(client, manifest)
        self.assertEqual(len(first["created"]), 2)
        self.assertEqual(len(client.created), 2)
        for _, payload in client.created:
            self.assertEqual(int(payload["permissions"]), 0)
            self.assertFalse(int(payload["permissions"]) & ADMINISTRATOR)
        self.assertEqual(first["ranks"]["initiate"], "900")
        role_ids = dict(first["ranks"])

        second_client = FakeRoleClient(roles=client.roles)
        second = ensure_rank_roles(second_client, manifest)
        self.assertEqual(second["created"], [])
        self.assertEqual(second_client.created, [])
        self.assertEqual(second["ranks"], role_ids)
        self.assertEqual(len(second["existing"]), 2)

    def test_ensure_mapped_role_is_idempotent_and_normalizes_safe_permissions(self):
        client = FakeRoleClient(
            roles=[
                {
                    "id": "501",
                    "name": "officer",
                    "permissions": str(MANAGE_MESSAGES),
                }
            ]
        )
        manifest = make_manifest({"officer": "501"})
        result = ensure_rank_roles(client, manifest)
        self.assertEqual(result["ranks"], {"officer": "501"})
        self.assertEqual(
            client.modified_roles,
            [("guild1", "501", {"permissions": "0"})],
        )
        self.assertEqual(result["updated"][0]["key"], "officer")

    def test_ensure_dry_run_does_not_mutate_discord(self):
        client = FakeRoleClient(roles=[])
        result = ensure_rank_roles(client, make_manifest({"initiate": ""}), dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertIsNone(result["ranks"]["initiate"])
        self.assertTrue(result["created"][0]["would_create"])
        self.assertEqual(client.created, [])
        self.assertEqual(client.modified_roles, [])

    def test_ensure_rejects_administrator_and_outside_permissions(self):
        cases = [
            (ADMINISTRATOR, "Administrator"),
            (1 << 3, "Administrator"),
            (1 << 1, "outside ADR-0001"),
        ]
        for bits, pattern in cases:
            with self.subTest(bits=bits):
                client = FakeRoleClient(
                    roles=[{"id": "700", "name": "officer", "permissions": str(bits)}]
                )
                with self.assertRaisesRegex(ChannelError, pattern):
                    ensure_rank_roles(client, make_manifest({"officer": "700"}))
                self.assertEqual(client.modified_roles, [])

    def test_ensure_rejects_stale_mapping_everyone_role_and_reserved_admin_key(self):
        client = FakeRoleClient(roles=[])
        with self.assertRaisesRegex(ChannelError, "not present in guild"):
            ensure_rank_roles(client, make_manifest({"officer": "999"}))
        with self.assertRaisesRegex(ChannelError, "@everyone"):
            ensure_rank_roles(client, make_manifest({"officer": "guild1"}))
        with self.assertRaisesRegex(ChannelError, "reserved"):
            ensure_rank_roles(client, make_manifest({"Admin": ""}))

    def test_ensure_rejects_bot_managed_role_mapping_without_patch(self):
        client = FakeRoleClient(
            roles=[
                {
                    "id": "888",
                    "name": "theVoid",
                    "permissions": str(VIEW_CHANNEL),
                    "managed": True,
                    "tags": {"bot_id": "bot1"},
                }
            ]
        )
        with self.assertRaisesRegex(ChannelError, "bot"):
            ensure_rank_roles(client, make_manifest({"officer": "888"}))
        self.assertEqual(client.modified_roles, [])

    def test_bot_managed_role_fallback_raises_when_member_is_not_an_object(self):
        class NonObjectMemberClient(FakeRoleClient):
            def get_guild_member(self, guild_id, user_id):
                return None

        client = NonObjectMemberClient(
            roles=[{"id": "888", "name": "theVoid", "permissions": "0", "managed": True}]
        )
        with self.assertRaisesRegex(ChannelError, "expected an object"):
            list_rank_roles(client, make_manifest({"officer": "501"}))

    def test_ensure_rejects_duplicate_rank_role_id(self):
        client = FakeRoleClient(
            roles=[{"id": "501", "name": "officer", "permissions": "0"}]
        )
        with self.assertRaisesRegex(ChannelError, "distinct role per rank"):
            ensure_rank_roles(
                client, make_manifest({"officer": "501", "member": "501"})
            )
        self.assertEqual(client.modified_roles, [])

    def test_list_rank_roles_reports_everyone_bot_and_duplicate_issues(self):
        client = FakeRoleClient(
            roles=[
                {"id": "guild1", "name": "@everyone", "permissions": "0"},
                {
                    "id": "777",
                    "name": "theVoid",
                    "permissions": "0",
                    "managed": True,
                    "tags": {"bot_id": "bot1"},
                },
                {"id": "501", "name": "officer", "permissions": "0"},
            ]
        )
        manifest = make_manifest(
            {
                "everyone": "guild1",
                "bot": "777",
                "officer": "501",
                "member": "501",
            }
        )
        entries = {entry["key"]: entry for entry in list_rank_roles(client, manifest)}
        self.assertTrue(
            any("@everyone" in issue for issue in entries["everyone"]["issues"])
        )
        self.assertTrue(any("bot" in issue for issue in entries["bot"]["issues"]))
        for key in ("officer", "member"):
            self.assertTrue(
                any("duplicated" in issue for issue in entries[key]["issues"])
            )

    def test_list_rank_roles_reports_mapping_status_without_granting(self):
        client = FakeRoleClient(
            roles=[
                {"id": "501", "name": "officer", "permissions": "0"},
                {"id": "300", "name": "Owner", "permissions": str(ADMINISTRATOR)},
            ]
        )
        manifest = make_manifest(
            {"initiate": "", "officer": "501", "missing": "404", "broken": "300"}
        )
        entries = {entry["key"]: entry for entry in list_rank_roles(client, manifest)}
        self.assertEqual(entries["initiate"]["status"], "unmapped")
        self.assertFalse(entries["initiate"]["present"])
        self.assertEqual(entries["officer"]["status"], "mapped")
        self.assertEqual(entries["officer"]["role_id"], "501")
        self.assertEqual(entries["missing"]["status"], "missing")
        self.assertTrue(
            any("ADMINISTRATOR" in issue for issue in entries["broken"]["issues"])
        )


class VisibilityOverwriteTests(unittest.TestCase):
    def test_restricted_applies_everyone_deny_rank_allow_and_injects_bot(self):
        overwrites = apply_visibility_overwrites(
            [{"id": "existing", "type": 0, "allow": str(SEND_MESSAGES), "deny": "0"}],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA", "roleB"],
        )
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & VIEW_CHANNEL, 0)
        for role_id in ("roleA", "roleB"):
            role_overwrite = overwrite_for(overwrites, role_id, 0)
            self.assertIsNotNone(role_overwrite)
            self.assertEqual(int(role_overwrite["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
            self.assertEqual(int(role_overwrite["deny"]) & VIEW_CHANNEL, 0)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        self.assertIsNotNone(overwrite_for(overwrites, "existing", 0))

    def test_preserves_existing_bot_overwrite_and_repairs_denied_view(self):
        existing_bot = {
            "id": "bot1",
            "type": 1,
            "allow": str(VIEW_CHANNEL),
            "deny": str(VIEW_CHANNEL | SEND_MESSAGES),
        }
        overwrites = apply_visibility_overwrites(
            [existing_bot],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
        )
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        self.assertEqual(int(bot["deny"]) & BOT_OVERWRITE_ALLOW, 0)
        self.assertEqual(len([o for o in overwrites if o["id"] == "bot1"]), 1)

    def test_unrestricted_removes_everyone_deny_and_keeps_bot(self):
        overwrites = apply_visibility_overwrites(
            [
                {"id": "guild1", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                {"id": "roleA", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
            ],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=False,
            rank_role_ids=["roleA"],
        )
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNone(everyone)
        self.assertIsNone(overwrite_for(overwrites, "roleA", 0))
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)

    def test_audit_detects_missing_everyone_deny_rank_and_bot(self):
        issues = audit_visibility_overwrites(
            [],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
        )
        joined = "\n".join(issues)
        self.assertIn("@everyone", joined)
        self.assertIn("rank role roleA", joined)
        self.assertIn("bot member overwrite", joined)

    def test_audit_accepts_compliant_applied_overwrites(self):
        overwrites = apply_visibility_overwrites(
            [],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
        )
        self.assertEqual(
            audit_visibility_overwrites(
                overwrites,
                guild_id="guild1",
                bot_user_id="bot1",
                restricted=True,
                rank_role_ids=["roleA"],
            ),
            [],
        )

    def test_audit_detects_residual_unauthorized_rank_overwrite(self):
        overwrites = apply_visibility_overwrites(
            [{"id": "roleB", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"}],
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
            declared_rank_role_ids=["roleA", "roleB"],
        )
        issues = audit_visibility_overwrites(
            overwrites,
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
            declared_rank_role_ids=["roleA", "roleB"],
        )
        self.assertTrue(
            any("roleB" in issue and "residual" in issue for issue in issues),
            issues,
        )

    def test_channel_visibility_detects_and_explicitly_cleans_residual_rank(self):
        client = FakeRoleClient(
            channel={
                "id": "chan1",
                "guild_id": "guild1",
                "type": 4,
                "name": "[IC] private",
                "permission_overwrites": [
                    {"id": "502", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
                    {"id": "999", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
                ],
            }
        )
        manifest = make_manifest({"initiate": "502", "officer": "501"})
        before = audit_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertFalse(before["ok"])
        self.assertTrue(
            any("502" in issue and "residual" in issue for issue in before["issues"]),
            before["issues"],
        )
        safe = apply_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertTrue(safe["changed"])
        self.assertIsNotNone(overwrite_for(safe["overwrites"], "502", 0))
        self.assertFalse(
            audit_channel_visibility(
                client, manifest, channel_id="chan1", rank_keys=["officer"]
            )["ok"]
        )
        cleaned = apply_channel_visibility(
            client,
            manifest,
            channel_id="chan1",
            rank_keys=["officer"],
            cleanup_residual_overwrites=True,
        )
        self.assertTrue(cleaned["changed"])
        self.assertIsNone(overwrite_for(cleaned["overwrites"], "502", 0))
        self.assertIsNotNone(overwrite_for(cleaned["overwrites"], "999", 0))
        self.assertIsNotNone(overwrite_for(cleaned["overwrites"], "bot1", 1))
        after = audit_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertTrue(after["ok"], after["issues"])

    def test_cleanup_residual_removes_only_view_channel_and_preserves_other_bits(self):
        overwrites = [
            {
                "id": "roleB",
                "type": 0,
                "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                "deny": str(MANAGE_MESSAGES),
            },
            {
                "id": "roleC",
                "type": 0,
                "allow": str(VIEW_CHANNEL),
                "deny": "0",
            },
            {
                "id": "roleD",
                "type": 0,
                "allow": str(VIEW_CHANNEL),
                "deny": str(SEND_MESSAGES),
            },
        ]
        updated = apply_visibility_overwrites(
            overwrites,
            guild_id="guild1",
            bot_user_id="bot1",
            restricted=True,
            rank_role_ids=["roleA"],
            declared_rank_role_ids=["roleA", "roleB", "roleC", "roleD"],
            cleanup_residual_overwrites=True,
        )
        role_b = overwrite_for(updated, "roleB", 0)
        self.assertIsNotNone(role_b)
        self.assertEqual(int(role_b["allow"]), SEND_MESSAGES)
        self.assertEqual(int(role_b["deny"]), MANAGE_MESSAGES)
        self.assertIsNone(overwrite_for(updated, "roleC", 0))
        role_d = overwrite_for(updated, "roleD", 0)
        self.assertIsNotNone(role_d)
        self.assertEqual(int(role_d["allow"]), 0)
        self.assertEqual(int(role_d["deny"]), SEND_MESSAGES)

    def test_channel_apply_and_audit_end_to_end(self):
        client = FakeRoleClient(
            channel={
                "id": "chan1",
                "guild_id": "guild1",
                "type": 4,
                "name": "[IC] private",
                "permission_overwrites": [],
            }
        )
        manifest = make_manifest({"officer": "501"})
        before = audit_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertFalse(before["ok"])
        applied = apply_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertTrue(applied["changed"])
        self.assertTrue(applied["applied"])
        self.assertEqual(len(client.modified_channels), 1)
        after = audit_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertTrue(after["ok"], after["issues"])

    def test_channel_apply_dry_run_and_idempotent_reapply(self):
        client = FakeRoleClient()
        manifest = make_manifest({"officer": "501"})
        preview = apply_channel_visibility(
            client,
            manifest,
            channel_id="chan1",
            rank_keys=["officer"],
            dry_run=True,
        )
        self.assertTrue(preview["changed"])
        self.assertFalse(preview["applied"])
        self.assertEqual(client.modified_channels, [])
        apply_channel_visibility(client, manifest, channel_id="chan1", rank_keys=["officer"])
        again = apply_channel_visibility(
            client, manifest, channel_id="chan1", rank_keys=["officer"]
        )
        self.assertFalse(again["changed"])
        self.assertFalse(again["applied"])
        self.assertEqual(len(client.modified_channels), 1)

    def test_channel_visibility_rejects_unprovisioned_or_unknown_rank_and_wrong_guild(self):
        client = FakeRoleClient()
        manifest = make_manifest({"officer": ""})
        with self.assertRaisesRegex(ChannelError, "no role ID"):
            apply_channel_visibility(
                client, manifest, channel_id="chan1", rank_keys=["officer"]
            )
        with self.assertRaisesRegex(ChannelError, "unknown rank"):
            apply_channel_visibility(
                client, manifest, channel_id="chan1", rank_keys=["ghost"]
            )
        wrong = FakeRoleClient(
            channel={"id": "chan1", "guild_id": "other-guild", "permission_overwrites": []}
        )
        with self.assertRaisesRegex(ChannelError, "belongs to guild"):
            apply_channel_visibility(
                wrong,
                make_manifest({"officer": "501"}),
                channel_id="chan1",
                rank_keys=["officer"],
            )


class VisibilityCliTests(unittest.TestCase):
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

    def write_manifest(self, ranks):
        path = self.project / ".thevoid.json"
        path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "guild1",
                    "client_id": "app1",
                    "owner_id": "owner",
                    "ranks": ranks,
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

    def test_roles_ensure_json_and_roles_list_json(self):
        manifest_path = self.write_manifest({"initiate": "", "officer": "501"})
        self.write_env()
        fake = FakeRoleClient(
            roles=[{"id": "501", "name": "officer", "permissions": "0"}]
        )
        code, out, err = self.run_cli(["roles", "ensure", "--json"], fake)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["ranks"]["officer"], "501")
        self.assertEqual(len(payload["created"]), 1)
        self.assertNotIn("very-secret-token", out)

        persisted = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["ranks"], payload["ranks"])
        self.assertEqual(list(persisted["ranks"].keys()), ["initiate", "officer"])
        self.assertNotIn("very-secret-token", json.dumps(persisted))

        code, out, err = self.run_cli(["roles", "list", "--json"], fake)
        self.assertEqual(code, 0, err)
        listing = json.loads(out)
        self.assertEqual({entry["key"] for entry in listing["ranks"]}, {"initiate", "officer"})
        self.assertNotIn("very-secret-token", out)

    def test_roles_ensure_persists_atomically_and_skips_dry_run(self):
        manifest_path = self.write_manifest({"initiate": "", "officer": "501"})
        self.write_env()
        original_text = manifest_path.read_text(encoding="utf-8")
        fake = FakeRoleClient(
            roles=[{"id": "501", "name": "officer", "permissions": "0"}]
        )
        code, out, err = self.run_cli(["roles", "ensure", "--dry-run", "--json"], fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), original_text)

        code, out, err = self.run_cli(["roles", "ensure", "--json"], fake)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        updated_text = manifest_path.read_text(encoding="utf-8")
        persisted = json.loads(updated_text)
        self.assertEqual(persisted["ranks"], {"initiate": "900", "officer": "501"})
        self.assertEqual(list(persisted["ranks"].keys()), ["initiate", "officer"])
        self.assertEqual(persisted["guild_id"], "guild1")

        second_fake = FakeRoleClient(roles=fake.roles)
        code, out, err = self.run_cli(["roles", "ensure", "--json"], second_fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["ranks"], payload["ranks"])
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), updated_text)

        code, out, err = self.run_cli(
            [
                "visibility",
                "apply",
                "--channel",
                "chan1",
                "--rank",
                "initiate",
                "--dry-run",
                "--json",
            ],
            second_fake,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["channels"][0]["rank_role_ids"], ["900"])

    def test_roles_list_all_without_configured_ranks_text_and_json(self):
        self.write_manifest({})
        self.write_env()
        fake = FakeRoleClient(
            roles=[
                {
                    "id": "guild1",
                    "name": "@everyone",
                    "position": 0,
                    "color": 0,
                    "permissions": "104324673",
                    "managed": False,
                },
                {
                    "id": "502",
                    "name": "theVoid",
                    "position": 5,
                    "color": 0x112233,
                    "permissions": "268435456",
                    "managed": True,
                    "tags": {"bot_id": "bot1"},
                },
                {
                    "id": "501",
                    "name": "Archivist",
                    "position": 2,
                    "color": 0xFF00AA,
                    "permissions": "0",
                    "managed": False,
                },
            ]
        )

        # Default behavior without --all is preserved.
        code, out, err = self.run_cli(["roles", "list"], fake)
        self.assertEqual(code, 0, err)
        self.assertIn("no rank roles configured under 'ranks' in manifest", out)

        # --all text mode lists all roles descending with managed and @everyone markers.
        code, out, err = self.run_cli(["roles", "list", "--all"], fake)
        self.assertEqual(code, 0, err)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertIn("role_id=502", lines[0])
        self.assertIn("managed", lines[0])
        self.assertIn("color=#112233", lines[0])
        self.assertIn("role_id=501", lines[1])
        self.assertIn("role_id=guild1", lines[2])
        self.assertIn("@everyone", lines[2])
        self.assertNotIn("very-secret-token", out)

        # --all --json mode returns structured sorted roles.
        code, out, err = self.run_cli(["roles", "list", "--all", "--json"], fake)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["guild_id"], "guild1")
        self.assertEqual([r["id"] for r in payload["roles"]], ["502", "501", "guild1"])
        self.assertTrue(payload["roles"][0]["managed"])
        self.assertFalse(payload["roles"][0]["is_everyone"])
        self.assertTrue(payload["roles"][2]["is_everyone"])
        self.assertNotIn("very-secret-token", out)

    def test_visibility_apply_dry_run_json_and_audit_exit_codes(self):
        self.write_manifest({"officer": "501"})
        self.write_env()
        fake = FakeRoleClient()
        code, out, err = self.run_cli(
            [
                "visibility",
                "apply",
                "--channel",
                "chan1",
                "--rank",
                "officer",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["channels"][0]["changed"])
        self.assertEqual(fake.modified_channels, [])

        code, out, err = self.run_cli(
            ["visibility", "audit", "--channel", "chan1", "--rank", "officer", "--json"],
            fake,
        )
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertFalse(report["ok"])
        issues = "\n".join(report["channels"][0]["issues"])
        self.assertIn("@everyone", issues)
        self.assertIn("bot member overwrite", issues)

        fake.modified_channels.clear()
        code, out, err = self.run_cli(
            ["visibility", "apply", "--channel", "chan1", "--rank", "officer"], fake
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(len(fake.modified_channels), 1)

        code, out, err = self.run_cli(
            ["visibility", "audit", "--channel", "chan1", "--rank", "officer"], fake
        )
        self.assertEqual(code, 0, err)
        self.assertIn("OK", out)

    def test_visibility_requires_action_and_valid_rank(self):
        self.write_manifest({"officer": ""})
        self.write_env()
        fake = FakeRoleClient()
        code, _, err = self.run_cli(["visibility"], fake)
        self.assertEqual(code, 1)
        self.assertIn("apply or audit", err)
        code, _, err = self.run_cli(["roles"], fake)
        self.assertEqual(code, 1)
        self.assertIn("list or ensure", err)
        code, _, err = self.run_cli(
            ["visibility", "audit", "--channel", "chan1", "--rank", "ghost"], fake
        )
        self.assertEqual(code, 1)
        self.assertIn("unknown rank", err)


if __name__ == "__main__":
    unittest.main()
