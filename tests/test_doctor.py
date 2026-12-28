import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.cli import main
from thevoid.config import load_credentials, load_manifest
from thevoid.discord_client import DiscordAPIError
from thevoid.channel_core import notice_text
from thevoid.doctor import format_report, run_doctor
from thevoid.permissions import (
    ADMINISTRATOR,
    GATEWAY_GUILD_MEMBERS_LIMITED,
    GATEWAY_MESSAGE_CONTENT_LIMITED,
    LEAST_PRIVILEGE,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)


class FakeDoctorClient:
    def __init__(self):
        self.application = {
            "id": "200",
            "name": "theVoid",
            "bot_public": False,
            "flags": (1 << 18) | (1 << 14),
            "install_params": {
                "scopes": ["bot", "applications.commands"],
                "permissions": str(LEAST_PRIVILEGE),
            },
        }
        self.guild = {"id": "100", "owner_id": "owner"}
        self.roles = [
            {"id": "100", "name": "@everyone", "permissions": "0", "position": 0},
            {
                "id": "200",
                "name": "theVoid",
                "permissions": str(LEAST_PRIVILEGE),
                "position": 5,
            },
            {
                "id": "300",
                "name": "Owner",
                "permissions": str(ADMINISTRATOR),
                "position": 10,
            },
        ]
        self.member = {"user": {"id": "bot1", "username": "theVoidBot"}, "roles": ["200"]}
        self.members = [
            {
                "user": {"id": "owner", "username": "Owner"},
                "roles": ["300"],
            },
            {
                "user": {"id": "someone", "username": "Someone"},
                "roles": [],
            },
        ]
        self.current_user = {"id": "bot1", "username": "theVoidBot"}
        self.channel = None
        self.pinned_messages = {}
        self.members_error = None
        self.app_error = None
        self.current_user_error = None
        self.calls = []

    def get_current_application(self):
        if self.app_error:
            raise self.app_error
        return self.application

    def get_current_user(self):
        self.calls.append(("get_current_user",))
        if self.current_user_error:
            raise self.current_user_error
        return self.current_user

    def get_guild(self, guild_id):
        return self.guild

    def get_guild_roles(self, guild_id):
        return self.roles

    def get_guild_members(self, guild_id):
        if self.members_error:
            raise self.members_error
        return self.members

    def get_guild_member(self, guild_id, user_id):
        self.calls.append(("get_guild_member", guild_id, user_id))
        if user_id == self.member["user"]["id"]:
            return self.member
        for member in self.members:
            if member["user"]["id"] == user_id:
                return member
        raise DiscordAPIError("Unknown Member", status=404)

    def get_channel(self, channel_id):
        self.calls.append(("get_channel", channel_id))
        if self.channel is None or str(self.channel.get("id")) != str(channel_id):
            raise DiscordAPIError("Unknown Channel", status=404)
        return dict(self.channel)

    def get_pinned_messages(self, channel_id):
        self.calls.append(("get_pinned_messages", channel_id))
        return [dict(item) for item in self.pinned_messages.get(str(channel_id), [])]


class DoctorTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.config_dir = self.home / ".config" / "thevoid"
        self.config_dir.mkdir(parents=True)
        self.manifest_path = self.root / ".thevoid.json"
        self.manifest_path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "100",
                    "client_id": "200",
                    "owner_id": "owner",
                }
            ),
            encoding="utf-8",
        )
        self.env_path = self.config_dir / "srv.env"
        self.env_path.write_text(
            "DISCORD_BOT_TOKEN=doctor-secret-token\nDISCORD_CLIENT_ID=200\n",
            encoding="utf-8",
        )
        os.chmod(self.env_path, 0o600)
        self.manifest = load_manifest(self.manifest_path)
        self.credentials = load_credentials(self.env_path)
        self.fake = FakeDoctorClient()

    def run_report(self):
        return run_doctor(self.manifest, self.credentials, self.fake)

    def by_name(self, report):
        return {check.name: check for check in report.checks}


class DoctorPassTests(DoctorTestBase):
    def test_full_valid_configuration_passes(self):
        report = self.run_report()
        self.assertTrue(report.ok, format_report(report))
        names = self.by_name(report)
        for expected in (
            "credentials",
            "bot_public",
            "message_content_intent",
            "server_members_intent",
            "install_scopes",
            "install_permissions",
            "bot_role_permissions",
            "role_hierarchy",
            "administrator_members",
        ):
            self.assertIn(expected, names)
            self.assertTrue(names[expected].passed, names[expected])
        output = format_report(report)
        self.assertIn("doctor: OK", output)
        self.assertNotIn("doctor-secret-token", output)

    def test_limited_intent_flags_are_accepted(self):
        self.fake.application["flags"] = (
            GATEWAY_MESSAGE_CONTENT_LIMITED | GATEWAY_GUILD_MEMBERS_LIMITED
        )
        report = self.run_report()
        checks = self.by_name(report)
        self.assertTrue(checks["message_content_intent"].passed)
        self.assertTrue(checks["server_members_intent"].passed)

    def test_install_permissions_accepts_integer(self):
        self.fake.application["install_params"]["permissions"] = LEAST_PRIVILEGE
        report = self.run_report()
        self.assertTrue(self.by_name(report)["install_permissions"].passed)

    def test_private_bot_without_install_params_passes_as_na(self):
        self.fake.application.pop("install_params")
        report = self.run_report()
        self.assertTrue(report.ok, format_report(report))
        checks = self.by_name(report)
        self.assertTrue(checks["install_scopes"].passed)
        self.assertTrue(checks["install_permissions"].passed)
        self.assertIn("N/A", checks["install_scopes"].detail)
        self.assertIn("bot_role_permissions", checks["install_scopes"].detail)
        self.assertIn("N/A", checks["install_permissions"].detail)
        self.assertIn("bot_role_permissions", checks["install_permissions"].detail)

    def test_resolves_bot_user_id_then_fetches_guild_member_by_id(self):
        self.fake.current_user = {"id": "bot-777", "username": "theVoidBot"}
        self.fake.member = {
            "user": {"id": "bot-777", "username": "theVoidBot"},
            "roles": ["200"],
        }
        report = self.run_report()
        self.assertTrue(report.ok, format_report(report))
        calls = self.fake.calls
        self.assertIn(("get_current_user",), calls)
        self.assertIn(("get_guild_member", "100", "bot-777"), calls)
        self.assertLess(
            calls.index(("get_current_user",)),
            calls.index(("get_guild_member", "100", "bot-777")),
        )


class DoctorFailureTests(DoctorTestBase):
    def test_bot_public_true_fails_and_references_setup_section(self):
        self.fake.application["bot_public"] = True
        report = self.run_report()
        check = self.by_name(report)["bot_public"]
        self.assertFalse(check.passed)
        self.assertIn("DISCORD_BOT_SETUP.md", check.remediation)
        self.assertIn("Application Basics", check.remediation)
        self.assertIn("docs/DISCORD_BOT_SETUP.md", format_report(report))

    def test_missing_message_content_intent_fails(self):
        self.fake.application["flags"] = 1 << 14
        check = self.by_name(self.run_report())["message_content_intent"]
        self.assertFalse(check.passed)
        self.assertIn("Privileged Gateway Intents", check.remediation)

    def test_missing_server_members_intent_fails(self):
        self.fake.application["flags"] = 1 << 18
        check = self.by_name(self.run_report())["server_members_intent"]
        self.assertFalse(check.passed)
        self.assertIn("Privileged Gateway Intents", check.remediation)

    def test_install_scopes_missing_applications_commands_fails(self):
        self.fake.application["install_params"]["scopes"] = ["bot"]
        check = self.by_name(self.run_report())["install_scopes"]
        self.assertFalse(check.passed)
        self.assertIn("applications.commands", check.detail)
        self.assertIn("Default Install Settings", check.remediation)

    def test_install_permissions_mismatch_fails(self):
        self.fake.application["install_params"]["permissions"] = str(LEAST_PRIVILEGE | (1 << 3))
        check = self.by_name(self.run_report())["install_permissions"]
        self.assertFalse(check.passed)
        self.assertIn(str(LEAST_PRIVILEGE), check.detail)

    def test_missing_install_params_fails_when_bot_public_is_true(self):
        self.fake.application["bot_public"] = True
        self.fake.application.pop("install_params")
        checks = self.by_name(self.run_report())
        self.assertFalse(checks["install_scopes"].passed)
        self.assertFalse(checks["install_permissions"].passed)

    def test_private_bot_with_invalid_install_params_still_fails(self):
        self.fake.application["install_params"] = {
            "scopes": ["bot"],
            "permissions": str(LEAST_PRIVILEGE | ADMINISTRATOR),
        }
        checks = self.by_name(self.run_report())
        self.assertFalse(checks["install_scopes"].passed)
        self.assertFalse(checks["install_permissions"].passed)

    def test_bot_role_with_administrator_fails_exact_permissions(self):
        self.fake.roles[1]["permissions"] = str(LEAST_PRIVILEGE | ADMINISTRATOR)
        check = self.by_name(self.run_report())["bot_role_permissions"]
        self.assertFalse(check.passed)
        self.assertIn("ADMINISTRATOR", check.detail)

    def test_bot_role_wrong_least_privilege_fails(self):
        self.fake.roles[1]["permissions"] = str(LEAST_PRIVILEGE & ~(1 << 38))
        check = self.by_name(self.run_report())["bot_role_permissions"]
        self.assertFalse(check.passed)
        self.assertIn("expected exactly", check.detail)

    def test_bot_role_at_everyone_position_fails_hierarchy(self):
        self.fake.roles[1]["position"] = 0
        check = self.by_name(self.run_report())["role_hierarchy"]
        self.assertFalse(check.passed)
        self.assertIn("above @everyone", check.detail)

    def test_bot_role_above_owner_role_fails_hierarchy(self):
        self.fake.guild["owner_id"] = "guild-owner"
        self.fake.members.append(
            {"user": {"id": "guild-owner", "username": "GuildOwner"}, "roles": ["300"]}
        )
        self.fake.roles[1]["position"] = 20
        report = self.run_report()
        check = self.by_name(report)["role_hierarchy"]
        self.assertFalse(check.passed)
        self.assertIn("below owner", check.detail)
        self.assertIn("Role Hierarchy and Anti-Lockout", check.remediation)

    def test_role_hierarchy_lists_non_owner_roles_above_bot(self):
        self.fake.roles[1]["position"] = 1
        for idx in range(6):
            self.fake.roles.append(
                {
                    "id": str(400 + idx),
                    "name": f"Rank{idx}",
                    "permissions": "0",
                    "position": 2 + idx,
                }
            )
        check = self.by_name(self.run_report())["role_hierarchy"]
        self.assertTrue(check.passed)
        self.assertIn("roles above bot (not manageable via API):", check.detail)
        self.assertIn("'Rank5' (pos 7)", check.detail)
        self.assertIn("'Rank1' (pos 3)", check.detail)
        self.assertIn("+1 more", check.detail)
        self.assertNotIn("'Owner'", check.detail)

    def test_role_hierarchy_omits_suffix_when_only_owner_top_role_is_above(self):
        check = self.by_name(self.run_report())["role_hierarchy"]
        self.assertTrue(check.passed)
        self.assertNotIn("roles above bot", check.detail)

    def test_unauthorized_administrator_member_fails(self):
        self.fake.members.append(
            {"user": {"id": "rogue", "username": "Rogue"}, "roles": ["300"]}
        )
        check = self.by_name(self.run_report())["administrator_members"]
        self.assertFalse(check.passed)
        self.assertIn("Rogue", check.detail)
        self.assertIn("Role Hierarchy and Anti-Lockout", check.remediation)

    def test_members_endpoint_failure_marks_audit_failed(self):
        self.fake.members_error = DiscordAPIError("Missing Access", status=403)
        check = self.by_name(self.run_report())["administrator_members"]
        self.assertFalse(check.passed)
        self.assertIn("Privileged Gateway Intents", check.remediation)

    def test_application_error_fails_with_remediation(self):
        self.fake.app_error = DiscordAPIError("Unauthorized", status=401)
        report = self.run_report()
        check = self.by_name(report)["application"]
        self.assertFalse(check.passed)
        self.assertIn("Application Basics", check.remediation)

    def test_current_user_error_fails_loud_with_remediation(self):
        self.fake.current_user_error = DiscordAPIError("Unauthorized", status=401)
        report = self.run_report()
        self.assertFalse(report.ok)
        check = self.by_name(report)["bot_user"]
        self.assertFalse(check.passed)
        self.assertIn("GET /users/@me failed", check.detail)
        self.assertIn("Application Basics", check.remediation)
        self.assertNotIn("get_guild_member", [call[0] for call in self.fake.calls])

    def test_current_user_non_object_fails_loud(self):
        self.fake.current_user = []
        report = self.run_report()
        self.assertFalse(report.ok)
        check = self.by_name(report)["bot_user"]
        self.assertFalse(check.passed)
        self.assertIn("GET /users/@me", check.detail)
        self.assertIn("non-object", check.detail)
        self.assertIn("Application Basics", check.remediation)
        self.assertNotIn("get_guild_member", [call[0] for call in self.fake.calls])

    def test_current_user_missing_id_fails_loud(self):
        self.fake.current_user = {"username": "theVoidBot"}
        report = self.run_report()
        self.assertFalse(report.ok)
        check = self.by_name(report)["bot_user"]
        self.assertFalse(check.passed)
        self.assertIn("GET /users/@me", check.detail)
        self.assertIn("id", check.detail)
        self.assertIn("Application Basics", check.remediation)
        self.assertNotIn("get_guild_member", [call[0] for call in self.fake.calls])

    def test_insecure_env_mode_fails_without_touching_api(self):
        os.chmod(self.env_path, 0o644)
        from thevoid.doctor import DoctorReport, credential_check

        report = DoctorReport()
        report.checks.append(credential_check(self.env_path))
        self.assertFalse(report.ok)
        self.assertFalse(report.checks[0].passed)
        self.assertIn("expected 0600", report.checks[0].detail)
        self.assertIn("Application Basics", report.checks[0].remediation)


class DoctorChangelogTests(DoctorTestBase):
    CHANNEL_ID = "900000000000000001"

    def setUp(self):
        super().setUp()
        self.fake.channel = {
            "id": self.CHANNEL_ID,
            "guild_id": "100",
            "type": 0,
            "name": "changelog",
            "topic": "[OOC]",
            "permission_overwrites": [
                {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                {
                    "id": "bot1",
                    "type": 1,
                    "allow": str(
                        VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY
                    ),
                    "deny": "0",
                },
                {
                    "id": "owner",
                    "type": 1,
                    "allow": str(VIEW_CHANNEL | READ_MESSAGE_HISTORY),
                    "deny": str(SEND_MESSAGES),
                },
            ],
        }
        self.fake.pinned_messages[self.CHANNEL_ID] = [
            {
                "id": "m1",
                "content": notice_text("en", "ooc"),
                "author": {"id": "bot1"},
            }
        ]

    def configure_changelog(self):
        self.manifest_path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "100",
                    "client_id": "200",
                    "owner_id": "owner",
                    "changelog_channel_id": self.CHANNEL_ID,
                }
            ),
            encoding="utf-8",
        )
        self.manifest = load_manifest(self.manifest_path)

    def test_unconfigured_changelog_reports_informational_check(self):
        report = self.run_report()
        self.assertTrue(report.ok, format_report(report))
        check = self.by_name(report)["changelog"]
        self.assertTrue(check.passed)
        self.assertIn("changelog_channel_id", check.detail)
        self.assertIn("not configured", check.detail)

    def test_configured_valid_changelog_passes_all_checks(self):
        self.configure_changelog()
        report = self.run_report()
        self.assertTrue(report.ok, format_report(report))
        checks = self.by_name(report)
        for name in (
            "changelog_channel",
            "changelog_dual_mark",
            "changelog_overwrites",
            "changelog_administrator_bypass",
        ):
            self.assertIn(name, checks)
            self.assertTrue(checks[name].passed, checks[name])

    def test_missing_changelog_channel_fails_existence_and_dependents(self):
        self.configure_changelog()
        self.fake.channel = None
        checks = self.by_name(self.run_report())
        self.assertFalse(checks["changelog_channel"].passed)
        self.assertIn("not found", checks["changelog_channel"].detail)
        self.assertFalse(checks["changelog_dual_mark"].passed)
        self.assertFalse(checks["changelog_overwrites"].passed)

    def test_wrong_dual_mark_fails_topic_and_pinned_notice_validation(self):
        self.configure_changelog()
        self.fake.channel["topic"] = "[IC] changelog"
        self.fake.pinned_messages[self.CHANNEL_ID] = []
        check = self.by_name(self.run_report())["changelog_dual_mark"]
        self.assertFalse(check.passed)
        self.assertIn("[OOC]", check.detail)
        self.assertIn("pinned", check.detail)

    def test_pinned_notice_must_match_manifest_locale(self):
        self.configure_changelog()
        self.fake.pinned_messages[self.CHANNEL_ID] = [
            {
                "id": "m1",
                "content": notice_text("en", "ooc"),
                "author": {"id": "bot1"},
            }
        ]
        self.manifest_path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "100",
                    "client_id": "200",
                    "owner_id": "owner",
                    "locale": "es",
                    "changelog_channel_id": self.CHANNEL_ID,
                }
            ),
            encoding="utf-8",
        )
        self.manifest = load_manifest(self.manifest_path)
        check = self.by_name(self.run_report())["changelog_dual_mark"]
        self.assertFalse(check.passed)
        self.assertIn("pinned", check.detail)
        self.assertIn("'es'", check.detail)

    def test_bad_overwrites_fail_strict_overwrite_audit(self):
        self.configure_changelog()
        self.fake.channel["permission_overwrites"] = [
            {"id": "100", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"},
            {"id": "bot1", "type": 1, "allow": "0", "deny": "0"},
            {
                "id": "owner",
                "type": 1,
                "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                "deny": "0",
            },
        ]
        check = self.by_name(self.run_report())["changelog_overwrites"]
        self.assertFalse(check.passed)
        self.assertIn("@everyone", check.detail)
        self.assertIn("bot1", check.detail)
        self.assertIn("owner", check.detail)

    def test_third_party_overwrite_fails_strict_overwrite_audit(self):
        self.configure_changelog()
        self.fake.channel["permission_overwrites"].append(
            {
                "id": "third-party-role",
                "type": 0,
                "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                "deny": "0",
            }
        )
        check = self.by_name(self.run_report())["changelog_overwrites"]
        self.assertFalse(check.passed)
        self.assertIn("third-party-role", check.detail)
        self.assertIn("type 0", check.detail)

    def test_extra_administrator_member_warns_about_overwrite_bypass(self):
        self.configure_changelog()
        self.fake.members.append(
            {"user": {"id": "rogue", "username": "Rogue"}, "roles": ["300"]}
        )
        check = self.by_name(self.run_report())["changelog_administrator_bypass"]
        self.assertFalse(check.passed)
        self.assertIn("WARNING", check.detail)
        self.assertIn("bypass", check.detail)
        self.assertIn("Rogue", check.detail)


class DoctorCliTests(DoctorTestBase):
    def setUp(self):
        super().setUp()
        self.old_cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.old_cwd)
        patcher = mock.patch.dict(
            os.environ,
            {"HOME": str(self.home), "THEVOID_CONFIG_DIR": str(self.config_dir)},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("THEVOID_MANIFEST", None)

    def test_cli_doctor_passes_with_injected_client(self):
        with mock.patch("thevoid.cli.DiscordClient", return_value=self.fake):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["doctor"])
        self.assertEqual(code, 0)
        self.assertIn("doctor: OK", out.getvalue())
        self.assertNotIn("doctor-secret-token", out.getvalue())

    def test_cli_doctor_fails_with_insecure_env_permissions(self):
        os.chmod(self.env_path, 0o644)
        with mock.patch("thevoid.cli.DiscordClient", side_effect=AssertionError("no network")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["doctor"])
        self.assertEqual(code, 1)
        output = out.getvalue()
        self.assertIn("[FAIL] credentials", output)
        self.assertIn("docs/DISCORD_BOT_SETUP.md", output)
        self.assertIn("0600", output)
        self.assertNotIn("doctor-secret-token", output)

    def test_cli_doctor_json_pass(self):
        with mock.patch("thevoid.cli.DiscordClient", return_value=self.fake):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["doctor", "--json"])
        self.assertEqual(code, 0)
        raw = out.getvalue()
        self.assertNotIn("doctor-secret-token", raw)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["passed"], payload["total"])
        self.assertGreater(payload["total"], 0)
        for check in payload["checks"]:
            self.assertEqual(set(check.keys()), {"name", "status", "detail"})
            self.assertEqual(check["status"], "PASS")

    def test_cli_doctor_json_fail_preflight_and_api(self):
        os.chmod(self.env_path, 0o644)
        with mock.patch("thevoid.cli.DiscordClient", side_effect=AssertionError("no network")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["doctor", "--json"])
        self.assertEqual(code, 1)
        raw = out.getvalue()
        self.assertNotIn("doctor-secret-token", raw)
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["passed"], 0)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["checks"][0]["name"], "credentials")
        self.assertEqual(payload["checks"][0]["status"], "FAIL")

        os.chmod(self.env_path, 0o600)
        self.fake.application["bot_public"] = True
        with mock.patch("thevoid.cli.DiscordClient", return_value=self.fake):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["doctor", "--json"])
        self.assertEqual(code, 1)
        raw = out.getvalue()
        self.assertNotIn("doctor-secret-token", raw)
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertLess(payload["passed"], payload["total"])
        by_name = {check["name"]: check for check in payload["checks"]}
        self.assertEqual(by_name["bot_public"]["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
