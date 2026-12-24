import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.cli import main
from thevoid.permissions import (
    ADMINISTRATOR,
    GATEWAY_GUILD_MEMBERS,
    GATEWAY_MESSAGE_CONTENT,
    LEAST_PRIVILEGE,
)


class FakeBootstrapClient:
    def __init__(self, token):
        self.token = token
        self.application = {
            "id": "200",
            "name": "theVoid",
            "bot_public": False,
            "flags": GATEWAY_MESSAGE_CONTENT | GATEWAY_GUILD_MEMBERS,
            "install_params": {
                "scopes": ["bot", "applications.commands"],
                "permissions": str(LEAST_PRIVILEGE),
            },
        }
        self.guild = {"id": "100", "owner_id": "owner"}
        self.roles = [
            {"id": "100", "name": "@everyone", "permissions": "0", "position": 0},
            {"id": "200", "name": "theVoid", "permissions": str(LEAST_PRIVILEGE), "position": 5},
            {"id": "300", "name": "Owner", "permissions": str(ADMINISTRATOR), "position": 10},
        ]
        self.member = {
            "user": {"id": "bot1", "username": "theVoidBot"},
            "roles": ["200"],
            "nick": "theVoid",
        }
        self.members = [
            {"user": {"id": "owner", "username": "Owner"}, "roles": ["300"]},
        ]

    def get_current_application(self):
        return self.application

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def get_guild(self, guild_id):
        return self.guild

    def get_guild_roles(self, guild_id):
        return self.roles

    def get_current_member(self, guild_id):
        return self.member

    def get_guild_members(self, guild_id, *, limit=1000):
        return self.members

    def get_guild_member(self, guild_id, user_id):
        if user_id == self.member["user"]["id"]:
            return self.member
        for member in self.members:
            if member["user"]["id"] == user_id:
                return member
        raise AssertionError(f"unexpected member fetch {user_id}")


class InitTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.config_dir = self.home / ".config" / "thevoid"
        self.config_dir.mkdir(parents=True)
        self.state_dir = self.home / ".local" / "state" / "thevoid"
        self.state_dir.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        self.old_cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, self.old_cwd)
        patcher = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "THEVOID_CONFIG_DIR": str(self.config_dir),
                "THEVOID_STATE_DIR": str(self.state_dir),
            },
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("THEVOID_MANIFEST", None)

    def write_legacy_env(self, content="DISCORD_BOT_TOKEN=init-secret-token\nDISCORD_CLIENT_ID=200\n"):
        path = self.project / "legacy.env"
        path.write_text(content, encoding="utf-8")
        os.chmod(path, 0o644)
        return path

    def write_valid_env(self):
        path = self.config_dir / "srv.env"
        path.write_text(
            "DISCORD_BOT_TOKEN=init-secret-token\nDISCORD_CLIENT_ID=200\n", encoding="utf-8"
        )
        os.chmod(path, 0o600)
        return path

    def run_init(self, *extra, client=None):
        client = client or FakeBootstrapClient("token")
        out = io.StringIO()
        with mock.patch("thevoid.cli.DiscordClient", return_value=client):
            with contextlib.redirect_stdout(out):
                code = main(
                    [
                        "init",
                        "--slug",
                        "srv",
                        "--name",
                        "Server",
                        "--guild-id",
                        "100",
                        "--client-id",
                        "200",
                        "--owner-id",
                        "owner",
                        *extra,
                    ]
                )
        return code, out.getvalue()


class InitManifestAndCredentialsTests(InitTestBase):
    def test_init_default_public_manifest_and_safe_env_migration(self):
        legacy = self.write_legacy_env()
        code, output = self.run_init("--migrate-env", str(legacy), "--skip-mirror")
        self.assertEqual(code, 0, output)

        manifest_payload = json.loads((self.project / ".thevoid.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest_payload["slug"], "srv")
        self.assertEqual(manifest_payload["mirror_visibility"], "public")
        self.assertNotIn("init-secret-token", json.dumps(manifest_payload))

        migrated = self.config_dir / "srv.env"
        self.assertTrue(migrated.exists())
        self.assertEqual(stat.S_IMODE(migrated.stat().st_mode), 0o600)
        self.assertIn("DISCORD_BOT_TOKEN=init-secret-token", migrated.read_text(encoding="utf-8"))
        self.assertNotIn("init-secret-token", output)
        self.assertIn("doctor: OK", output)
        self.assertIn("username: theVoidBot", output)
        self.assertIn("bootstrap: OK", output)

    def test_init_doctor_failure_prints_invite_url_and_setup_sections(self):
        self.write_valid_env()
        client = FakeBootstrapClient("token")
        client.application["flags"] = 0
        code, output = self.run_init("--skip-mirror", client=client)
        self.assertEqual(code, 1)
        self.assertIn("invite-url: https://discord.com/api/oauth2/authorize", output)
        self.assertIn("client_id=200", output)
        self.assertIn("applications.commands", output)
        self.assertIn("docs/DISCORD_BOT_SETUP.md", output)
        self.assertIn("§2 Privileged Gateway Intents", output)
        self.assertIn("bootstrap: FAILED", output)
        self.assertNotIn("init-secret-token", output)

    def test_init_doctor_hierarchy_failure_references_exact_section(self):
        self.write_valid_env()
        client = FakeBootstrapClient("token")
        client.roles[1]["position"] = 0
        code, output = self.run_init("--skip-mirror", client=client)
        self.assertEqual(code, 1)
        self.assertIn("§5 Role Hierarchy and Anti-Lockout", output)
        self.assertIn("invite-url:", output)


class InitMirrorTests(InitTestBase):
    def test_existing_mirror_without_origin_fails_loud(self):
        self.write_valid_env()
        mirror = self.project / "rp-mirror--srv"
        (mirror / ".git").mkdir(parents=True)
        seen = []

        def fake_run(command, **kwargs):
            seen.append(command)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="No such remote")

        with mock.patch("thevoid.bootstrap.subprocess.run", side_effect=fake_run):
            out = io.StringIO()
            err = io.StringIO()
            client = FakeBootstrapClient("token")
            with mock.patch("thevoid.cli.DiscordClient", return_value=client):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(
                        [
                            "init",
                            "--slug",
                            "srv",
                            "--guild-id",
                            "100",
                            "--client-id",
                            "200",
                            "--owner-id",
                            "owner",
                        ]
                    )
        self.assertEqual(code, 1)
        self.assertIn("origin", err.getvalue())
        self.assertEqual(seen[0][-2:], ["get-url", "origin"])

    def _fake_subprocess(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        return calls, fake_run

    def test_init_creates_public_mirror_by_default(self):
        self.write_valid_env()
        calls, fake_run = self._fake_subprocess()
        with mock.patch("thevoid.bootstrap.subprocess.run", side_effect=fake_run):
            code, output = self.run_init()
        self.assertEqual(code, 0, output)
        gh_calls = [call for call in calls if call[0] == "gh"]
        self.assertEqual(len(gh_calls), 1)
        self.assertIn("rp-mirror--srv", gh_calls[0])
        self.assertIn("--public", gh_calls[0])
        self.assertNotIn("--private", gh_calls[0])

    def test_init_private_visibility_creates_private_mirror(self):
        self.write_valid_env()
        calls, fake_run = self._fake_subprocess()
        with mock.patch("thevoid.bootstrap.subprocess.run", side_effect=fake_run):
            code, output = self.run_init("--private")
        self.assertEqual(code, 0, output)
        manifest_payload = json.loads((self.project / ".thevoid.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest_payload["mirror_visibility"], "private")
        gh_calls = [call for call in calls if call[0] == "gh"]
        self.assertIn("--private", gh_calls[0])
        self.assertNotIn("--public", gh_calls[0])


if __name__ == "__main__":
    unittest.main()
