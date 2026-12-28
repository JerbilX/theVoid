import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from thevoid.cli import main
from thevoid.commands import build_invite_url, build_status
from thevoid.gateway import GatewayError
from thevoid.permissions import LEAST_PRIVILEGE
from thevoid.slash_commands import SlashCommandError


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

    def write_manifest(self, payload=None):
        payload = payload or {
            "slug": "srv",
            "name": "Server",
            "guild_id": "100",
            "client_id": "200",
            "owner_id": "300",
            "locale": "en",
        }
        path = self.project / ".thevoid.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def write_env(self, content="DISCORD_BOT_TOKEN=very-secret-token\nDISCORD_CLIENT_ID=200\n", mode=0o600):
        path = self.config_dir / "srv.env"
        path.write_text(content, encoding="utf-8")
        os.chmod(path, mode)
        return path


class VersionTests(unittest.TestCase):
    def test_version_prints_exact_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "0.3.0")


class StatusTests(TempWorkspace):
    def test_status_json_reports_manifest_credentials_and_mirror(self):
        self.write_manifest()
        self.write_env()
        mirror = self.project / "rp-mirror--srv"
        mirror.mkdir()
        (mirror / ".git").mkdir()

        status = build_status()
        self.assertTrue(status["manifest"]["valid"])
        self.assertTrue(status["credentials"]["valid"])
        self.assertTrue(status["credentials"]["mode_ok"])
        self.assertEqual(status["credentials"]["mode"], "0600")
        self.assertTrue(status["mirror"]["present"])
        self.assertTrue(status["mirror"]["is_git_repo"])
        self.assertEqual(status["mirror"]["visibility"], "public")
        self.assertTrue(status["ready"])
        serialized = json.dumps(status)
        self.assertNotIn("very-secret-token", serialized)

    def test_status_cli_json_output(self):
        self.write_manifest()
        self.write_env()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["status", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["manifest"]["slug"], "srv")
        self.assertEqual(payload["manifest"]["mirror_visibility"], "public")
        self.assertNotIn("very-secret-token", out.getvalue())

    def test_status_insecure_env_mode_reported_without_secret(self):
        self.write_manifest()
        self.write_env(mode=0o644)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["status", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["credentials"]["valid"])
        self.assertFalse(payload["credentials"]["mode_ok"])
        self.assertEqual(payload["credentials"]["mode"], "0644")
        self.assertIn("expected 0600", payload["credentials"]["error"])
        self.assertNotIn("very-secret-token", out.getvalue())

    def test_status_missing_manifest_is_reported(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["status", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["manifest"]["present"])
        self.assertFalse(payload["manifest"]["valid"])
        self.assertFalse(payload["ready"])
        self.assertIsNone(payload["credentials"]["path"])

    def test_status_human_output_has_no_secret(self):
        self.write_manifest()
        self.write_env()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["status"])
        self.assertEqual(code, 0)
        self.assertIn("manifest:", out.getvalue())
        self.assertIn("credentials:", out.getvalue())
        self.assertIn("mirror:", out.getvalue())
        self.assertNotIn("very-secret-token", out.getvalue())


class InviteUrlTests(TempWorkspace):
    def test_invite_url_contains_least_privilege_and_scopes(self):
        url = build_invite_url("123456")
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "discord.com")
        self.assertEqual(query["client_id"], ["123456"])
        self.assertEqual(query["permissions"], [str(LEAST_PRIVILEGE)])
        scopes = query["scope"][0].split()
        self.assertIn("bot", scopes)
        self.assertIn("applications.commands", scopes)
        self.assertIn("applications.commands", url)

    def test_invite_url_cli_with_client_id_override_without_manifest(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["invite-url", "--client-id", "999"])
        self.assertEqual(code, 0)
        url = out.getvalue().strip()
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query["client_id"], ["999"])
        self.assertEqual(query["permissions"], [str(LEAST_PRIVILEGE)])
        self.assertIn("applications.commands", query["scope"][0])

    def test_invite_url_resolves_client_id_from_manifest(self):
        self.write_manifest()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["invite-url"])
        self.assertEqual(code, 0)
        self.assertIn("client_id=200", out.getvalue())

    def test_invite_url_sync_install_params_patches_application(self):
        self.write_manifest()
        self.write_env()

        class FakeClient:
            def __init__(self, token):
                self.token = token
                self.install_params_calls = []

            def modify_current_application(self, *, name=None, install_params=None):
                self.install_params_calls.append(install_params)
                return {"id": "200"}

        fake = FakeClient("token")
        with mock.patch("thevoid.commands.DiscordClient", return_value=fake):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["invite-url", "--sync-install-params"])
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.install_params_calls), 1)
        payload = fake.install_params_calls[0]
        self.assertEqual(payload["scopes"], ["bot", "applications.commands"])
        self.assertEqual(payload["permissions"], str(LEAST_PRIVILEGE))
        self.assertIn("applications.commands", out.getvalue())


class DaemonTests(TempWorkspace):
    def _run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_daemon_clean_shutdown_returns_zero_without_secret(self):
        self.write_manifest()
        self.write_env()
        instances = []

        class FakeGateway:
            def __init__(self, client, bot_token):
                self.client = client
                self.bot_token = bot_token
                self.stop_calls = 0
                self.handlers = {}
                instances.append(self)

            def on(self, event_name, handler):
                self.handlers.setdefault(event_name, []).append(handler)
                return handler

            async def run(self):
                return None

            def stop(self):
                self.stop_calls += 1

        with mock.patch("thevoid.cli.GatewayClient", FakeGateway):
            code, out, err = self._run_cli(["daemon", "--skip-command-sync"])
        self.assertEqual(code, 0)
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].bot_token, "very-secret-token")
        self.assertIn("INTERACTION_CREATE", instances[0].handlers)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_daemon_gateway_error_returns_one_without_secret(self):
        self.write_manifest()
        self.write_env()

        class FailingGateway:
            def __init__(self, client, bot_token):
                self.handlers = {}

            def on(self, event_name, handler):
                self.handlers.setdefault(event_name, []).append(handler)
                return handler

            async def run(self):
                raise GatewayError("gateway failure")

            def stop(self):
                pass

        with mock.patch("thevoid.cli.GatewayClient", FailingGateway):
            code, out, err = self._run_cli(["daemon", "--skip-command-sync"])
        self.assertEqual(code, 1)
        self.assertIn("gateway failure", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_daemon_rejects_insecure_credentials_before_starting(self):
        self.write_manifest()
        self.write_env(mode=0o644)
        with mock.patch("thevoid.cli.GatewayClient") as gateway_cls:
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 1)
        self.assertIn("expected 0600", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)
        gateway_cls.assert_not_called()

    def test_daemon_missing_manifest_returns_one(self):
        code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 1)
        self.assertIn("manifest not found", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_daemon_missing_websockets_dependency_returns_actionable_error(self):
        self.write_manifest()
        self.write_env()

        class DiscoveryClient:
            def __init__(self, token):
                self.token = token

            def get_gateway_bot(self):
                return {
                    "url": "wss://gateway.test",
                    "session_start_limit": {"remaining": 1, "reset_after": 1000},
                }

        with mock.patch("thevoid.cli.DiscordClient", DiscoveryClient):
            with mock.patch.dict(sys.modules, {"websockets": None}):
                code, out, err = self._run_cli(["daemon", "--skip-command-sync"])
        self.assertEqual(code, 1)
        self.assertIn("pip install 'theVoid[daemon]'", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def _daemon_fakes(self, *, sync_error=None):
        calls = []
        events = []
        gateway_instances = []

        class FakeClient:
            def __init__(self, token):
                self.token = token
                self.channels = []
                self.threads = []

            def bulk_overwrite_guild_commands(self, application_id, guild_id, commands):
                calls.append((application_id, guild_id, commands))
                events.append("sync")
                if sync_error is not None:
                    raise sync_error
                return commands

            def get_current_user(self):
                return {"id": "bot1"}

            def get_guild_channels(self, guild_id):
                return list(self.channels)

            def create_channel(self, guild_id, payload):
                channel = {
                    "id": "900000000000000001",
                    "guild_id": guild_id,
                    **payload,
                }
                self.channels.append(channel)
                return dict(channel)

            def modify_channel(self, channel_id, payload):
                return {"id": channel_id, **payload}

            def get_active_guild_threads(self, guild_id):
                return {"threads": list(self.threads)}

            def get_archived_public_threads(self, channel_id, *, before=None, limit=100):
                return {"threads": [], "has_more": False}

            def create_forum_thread(self, channel_id, *, name, content, applied_tags=None):
                thread = {
                    "id": str(5000 + len(self.threads)),
                    "guild_id": "100",
                    "parent_id": channel_id,
                    "type": 11,
                    "name": name,
                    "thread_metadata": {"archived": False},
                }
                self.threads.append(thread)
                return dict(thread)

            def edit_message(self, channel_id, message_id, content):
                return {"id": message_id, "channel_id": channel_id, "content": content}

        class FakeGateway:
            def __init__(self, client, bot_token):
                self.client = client
                self.bot_token = bot_token
                self.handlers = {}
                gateway_instances.append(self)
                events.append("gateway")

            def on(self, event_name, handler):
                self.handlers.setdefault(event_name, []).append(handler)
                return handler

            async def run(self):
                events.append("run")

            def stop(self):
                pass

        return calls, events, gateway_instances, FakeClient, FakeGateway

    def test_daemon_startup_sync_runs_once_before_gateway_with_explicit_commands(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "guild_id": "100",
                "client_id": "200",
                "owner_id": "300",
                "locale": "en",
                "enabled_commands": ["create", "invite"],
            }
        )
        self.write_env()
        calls, events, gateways, fake_client, fake_gateway = self._daemon_fakes()
        with mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 1)
        application_id, guild_id, commands = calls[0]
        self.assertEqual(application_id, "200")
        self.assertEqual(guild_id, "100")
        self.assertEqual([command["name"] for command in commands], ["create", "invite"])
        self.assertEqual(events, ["sync", "gateway", "run"])
        self.assertIn("synced 2 guild command(s)", out)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_daemon_startup_sync_is_fail_closed_for_omitted_and_empty_allowlist(self):
        for payload_updates in ({}, {"enabled_commands": []}):
            with self.subTest(enabled_commands=payload_updates):
                self.write_manifest(
                    {
                        "slug": "srv",
                        "name": "Server",
                        "guild_id": "100",
                        "client_id": "200",
                        "owner_id": "300",
                        "locale": "en",
                        **payload_updates,
                    }
                )
                self.write_env()
                calls, _, _, fake_client, fake_gateway = self._daemon_fakes()
                with mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
                    "thevoid.cli.GatewayClient", fake_gateway
                ):
                    code, out, err = self._run_cli(["daemon"])
                self.assertEqual(code, 0, err)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][2], [])
                self.assertIn("synced 0 guild command(s)", out)
                self.assertIn("none", out)

    def test_daemon_startup_sync_opt_out_cli_flag(self):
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
        calls, events, _, fake_client, fake_gateway = self._daemon_fakes()
        with mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon", "--skip-command-sync"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, [])
        self.assertEqual(events, ["gateway", "run"])
        self.assertIn("skipping startup Slash Command sync", out)

    def test_daemon_startup_sync_opt_out_environment_variable(self):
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
        calls, events, _, fake_client, fake_gateway = self._daemon_fakes()
        with mock.patch.dict(
            os.environ, {"THEVOID_SKIP_COMMAND_SYNC": "1"}, clear=False
        ), mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, [])
        self.assertEqual(events, ["gateway", "run"])
        self.assertIn("skipping startup Slash Command sync", out)

    def test_daemon_startup_sync_rejects_invalid_opt_out_value(self):
        self.write_manifest()
        self.write_env()
        calls, _, gateways, fake_client, fake_gateway = self._daemon_fakes()
        with mock.patch.dict(
            os.environ, {"THEVOID_SKIP_COMMAND_SYNC": "maybe"}, clear=False
        ), mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 1)
        self.assertIn("THEVOID_SKIP_COMMAND_SYNC", err)
        self.assertEqual(calls, [])
        self.assertEqual(gateways, [])

    def test_daemon_startup_sync_auth_error_fails_loud_without_retry_or_secret(self):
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
        from thevoid.discord_client import DiscordAPIError

        calls, _, gateways, fake_client, fake_gateway = self._daemon_fakes(
            sync_error=DiscordAPIError(
                "401 Unauthorized for token very-secret-token",
                status=401,
                method="PUT",
                path="/applications/200/guilds/100/commands",
            )
        )
        with mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(gateways, [])
        self.assertIn("HTTP 401", err)
        self.assertIn("bot token rejected", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_daemon_startup_sync_config_error_fails_loud_before_gateway(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "client_id": "200",
                "owner_id": "300",
                "locale": "en",
                "enabled_commands": ["create"],
            }
        )
        self.write_env()
        calls, _, gateways, fake_client, fake_gateway = self._daemon_fakes()
        with mock.patch("thevoid.cli.DiscordClient", fake_client), mock.patch(
            "thevoid.cli.GatewayClient", fake_gateway
        ):
            code, out, err = self._run_cli(["daemon"])
        self.assertEqual(code, 1)
        self.assertIn("guild_id", err)
        self.assertEqual(calls, [])
        self.assertEqual(gateways, [])
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)


class CommandsSyncCliTests(TempWorkspace):
    def _run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def _patch_client(self):
        calls = []

        class FakeClient:
            def __init__(self, token):
                self.token = token
                self.channels = []
                self.threads = []

            def bulk_overwrite_guild_commands(self, application_id, guild_id, commands):
                calls.append((application_id, guild_id, commands))
                return commands

            def get_current_user(self):
                return {"id": "bot1"}

            def get_guild_channels(self, guild_id):
                return list(self.channels)

            def create_channel(self, guild_id, payload):
                channel = {
                    "id": "900000000000000001",
                    "guild_id": guild_id,
                    **payload,
                }
                self.channels.append(channel)
                return dict(channel)

            def modify_channel(self, channel_id, payload):
                return {"id": channel_id, **payload}

            def get_active_guild_threads(self, guild_id):
                return {"threads": list(self.threads)}

            def get_archived_public_threads(self, channel_id, *, before=None, limit=100):
                return {"threads": [], "has_more": False}

            def create_forum_thread(self, channel_id, *, name, content, applied_tags=None):
                thread = {
                    "id": str(7000 + len(self.threads)),
                    "guild_id": "100",
                    "parent_id": channel_id,
                    "type": 11,
                    "name": name,
                    "thread_metadata": {"archived": False},
                }
                self.threads.append(thread)
                return dict(thread)

            def edit_message(self, channel_id, message_id, content):
                return {"id": message_id, "channel_id": channel_id, "content": content}

        patcher = mock.patch("thevoid.cli.DiscordClient", FakeClient)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_commands_sync_bulk_overwrites_with_credentials_application_id(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "guild_id": "100",
                "client_id": "200",
                "owner_id": "300",
                "locale": "en",
                "enabled_commands": ["create", "invite"],
            }
        )
        self.write_env(
            content="DISCORD_BOT_TOKEN=very-secret-token\nDISCORD_CLIENT_ID=555\n"
        )
        calls = self._patch_client()
        code, out, err = self._run_cli(["commands", "sync"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 1)
        application_id, guild_id, commands = calls[0]
        self.assertEqual(application_id, "555")
        self.assertEqual(guild_id, "100")
        self.assertEqual([command["name"] for command in commands], ["create", "invite"])
        self.assertIn("synced 2", out)
        self.assertIn("/create", out)
        self.assertIn("/invite", out)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_commands_sync_defaults_to_empty_allowlist(self):
        self.write_manifest()
        self.write_env()
        calls = self._patch_client()
        code, out, err = self._run_cli(["commands", "sync"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls[0][2], [])
        self.assertIn("synced 0", out)
        self.assertIn("none", out)

    def test_commands_sync_client_id_flag_overrides(self):
        self.write_manifest()
        self.write_env()
        calls = self._patch_client()
        code, out, err = self._run_cli(["commands", "sync", "--client-id", "999"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls[0][0], "999")
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_commands_sync_missing_guild_id_returns_one(self):
        self.write_manifest(
            {
                "slug": "srv",
                "name": "Server",
                "client_id": "200",
                "owner_id": "300",
                "locale": "en",
            }
        )
        self.write_env()
        self._patch_client()
        code, out, err = self._run_cli(["commands", "sync"])
        self.assertEqual(code, 1)
        self.assertIn("guild_id", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_commands_without_action_returns_one(self):
        code, out, err = self._run_cli(["commands"])
        self.assertEqual(code, 1)
        self.assertIn("sync", err)

    def test_commands_slash_command_error_is_handled_without_secret(self):
        self.write_manifest()
        self.write_env()
        self._patch_client()
        with mock.patch(
            "thevoid.cli.sync_guild_commands",
            side_effect=SlashCommandError("unsupported locale 'fr'"),
        ):
            code, out, err = self._run_cli(["commands", "sync"])
        self.assertEqual(code, 1)
        self.assertIn("unsupported locale", err)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)


if __name__ == "__main__":
    unittest.main()
