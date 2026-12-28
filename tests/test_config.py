import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.config import (
    ConfigError,
    credentials_path,
    inspect_credentials,
    load_credentials,
    load_manifest,
    persist_manifest_changelog_channel_id,
    persist_manifest_commands_guide_channel_id,
)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write_manifest(self, payload):
        path = self.dir / ".thevoid.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_defaults_and_mirror_path(self):
        path = self.write_manifest({"slug": "my-server", "guild_id": "123", "client_id": "456"})
        manifest = load_manifest(path)
        self.assertEqual(manifest.slug, "my-server")
        self.assertEqual(manifest.locale, "en")
        self.assertEqual(manifest.mirror_visibility, "public")
        self.assertEqual(manifest.mirror_path, self.dir / "rp-mirror--my-server")
        self.assertEqual(manifest.guild_id, "123")
        self.assertEqual(manifest.enabled_commands, ())

    def test_enabled_commands_accepts_valid_allowlist_and_deduplicates(self):
        path = self.write_manifest(
            {"slug": "s", "enabled_commands": ["create", " invite ", "create"]}
        )
        manifest = load_manifest(path)
        self.assertEqual(manifest.enabled_commands, ("create", "invite"))

    def test_enabled_commands_accepts_empty_list(self):
        path = self.write_manifest({"slug": "s", "enabled_commands": []})
        manifest = load_manifest(path)
        self.assertEqual(manifest.enabled_commands, ())

    def test_enabled_commands_rejects_invalid_types_and_unknown_names(self):
        for bad_value in ("create", 123, None, [123], ["unknown"], ["create", ""]):
            with self.subTest(bad_value=bad_value):
                path = self.write_manifest({"slug": "s", "enabled_commands": bad_value})
                with self.assertRaisesRegex(ConfigError, "enabled_commands"):
                    load_manifest(path)

    def test_explicit_visibility_locale_and_mirror_path(self):
        path = self.write_manifest(
            {
                "server_slug": "priv",
                "locale": "es",
                "mirror_visibility": "private",
                "mirror_path": "mirrors/rp-mirror--priv",
                "owner_id": 999,
            }
        )
        manifest = load_manifest(path)
        self.assertEqual(manifest.slug, "priv")
        self.assertEqual(manifest.locale, "es")
        self.assertEqual(manifest.mirror_visibility, "private")
        self.assertEqual(manifest.mirror_path, self.dir / "mirrors/rp-mirror--priv")
        self.assertEqual(manifest.owner_id, "999")

    def test_rejects_invalid_visibility(self):
        path = self.write_manifest({"slug": "s", "mirror_visibility": "secret"})
        with self.assertRaisesRegex(ConfigError, "mirror_visibility"):
            load_manifest(path)

    def test_rejects_secrets_inside_manifest(self):
        path = self.write_manifest({"slug": "s", "bot_token": "super-secret-value"})
        with self.assertRaises(ConfigError) as ctx:
            load_manifest(path)
        self.assertIn("must not contain secrets", str(ctx.exception))
        self.assertNotIn("super-secret-value", str(ctx.exception))

    def test_rejects_invalid_slug_path_traversal(self):
        path = self.write_manifest({"slug": "../escape"})
        with self.assertRaisesRegex(ConfigError, "slug"):
            load_manifest(path)

    def test_missing_manifest(self):
        with self.assertRaises(ConfigError):
            load_manifest(self.dir / "missing.json")

    def test_ranks_optional_backward_compatible(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        self.assertEqual(dict(manifest.ranks), {})

    def test_ranks_accepts_snowflakes_and_empty_provisioning_values(self):
        path = self.write_manifest(
            {
                "slug": "s",
                "ranks": {
                    "initiate": "123456789012345678",
                    "member": "",
                    "officer": None,
                },
            }
        )
        manifest = load_manifest(path)
        self.assertEqual(
            dict(manifest.ranks),
            {
                "initiate": "123456789012345678",
                "member": "",
                "officer": "",
            },
        )

    def test_changelog_channel_id_optional_backward_compatible(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        self.assertIsNone(manifest.changelog_channel_id)

    def test_changelog_channel_id_accepts_snowflake_string_or_int(self):
        path = self.write_manifest(
            {"slug": "s", "changelog_channel_id": " 123456789012345678 "}
        )
        self.assertEqual(
            load_manifest(path).changelog_channel_id, "123456789012345678"
        )
        numeric_path = self.write_manifest({"slug": "s", "changelog_channel_id": 123})
        self.assertEqual(load_manifest(numeric_path).changelog_channel_id, "123")

    def test_changelog_channel_id_rejects_invalid_values(self):
        for bad_value in ("", "   ", "not-a-snowflake", "123abc", True, 1.5, [], {}):
            with self.subTest(bad_value=bad_value):
                path = self.write_manifest(
                    {"slug": "s", "changelog_channel_id": bad_value}
                )
                with self.assertRaisesRegex(ConfigError, "changelog_channel_id"):
                    load_manifest(path)

    def test_persist_changelog_channel_id_returns_false_when_unchanged(self):
        path = self.write_manifest(
            {"slug": "s", "changelog_channel_id": "123456789012345678"}
        )
        manifest = load_manifest(path)
        before = path.read_text(encoding="utf-8")
        self.assertFalse(
            persist_manifest_changelog_channel_id(manifest, "123456789012345678")
        )
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_persist_changelog_channel_id_writes_snowflake(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        self.assertTrue(
            persist_manifest_changelog_channel_id(manifest, "123456789012345678")
        )
        self.assertEqual(
            load_manifest(path).changelog_channel_id, "123456789012345678"
        )

    def test_persist_changelog_channel_id_rejects_none_invalid_and_bool(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        for bad_value in (None, "", "not-a-snowflake", "123abc", True, False, 1.5):
            with self.subTest(bad_value=bad_value):
                with self.assertRaisesRegex(ConfigError, "snowflake"):
                    persist_manifest_changelog_channel_id(manifest, bad_value)
        self.assertNotIn(
            "changelog_channel_id",
            json.loads(path.read_text(encoding="utf-8")),
        )

    def test_persist_changelog_channel_id_guards_against_secrets(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["bot_token"] = "super-secret-value"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            persist_manifest_changelog_channel_id(manifest, "123456789012345678")
        self.assertIn("must not contain secrets", str(ctx.exception))
        self.assertNotIn("super-secret-value", str(ctx.exception))
        self.assertNotIn(
            "changelog_channel_id",
            json.loads(path.read_text(encoding="utf-8")),
        )

    def test_commands_guide_channel_id_optional_backward_compatible(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        self.assertIsNone(manifest.commands_guide_channel_id)

    def test_commands_guide_channel_id_accepts_snowflake_string_or_int(self):
        path = self.write_manifest(
            {"slug": "s", "commands_guide_channel_id": " 123456789012345678 "}
        )
        self.assertEqual(
            load_manifest(path).commands_guide_channel_id, "123456789012345678"
        )
        numeric_path = self.write_manifest(
            {"slug": "s", "commands_guide_channel_id": 456}
        )
        self.assertEqual(
            load_manifest(numeric_path).commands_guide_channel_id, "456"
        )

    def test_commands_guide_channel_id_rejects_invalid_values(self):
        for bad_value in ("", "   ", "not-a-snowflake", "123abc", True, 1.5, [], {}):
            with self.subTest(bad_value=bad_value):
                path = self.write_manifest(
                    {"slug": "s", "commands_guide_channel_id": bad_value}
                )
                with self.assertRaisesRegex(ConfigError, "commands_guide_channel_id"):
                    load_manifest(path)

    def test_persist_commands_guide_channel_id_returns_false_when_unchanged(self):
        path = self.write_manifest(
            {"slug": "s", "commands_guide_channel_id": "123456789012345678"}
        )
        manifest = load_manifest(path)
        before = path.read_text(encoding="utf-8")
        self.assertFalse(
            persist_manifest_commands_guide_channel_id(
                manifest, "123456789012345678"
            )
        )
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_persist_commands_guide_channel_id_writes_snowflake(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        self.assertTrue(
            persist_manifest_commands_guide_channel_id(
                manifest, "123456789012345678"
            )
        )
        self.assertEqual(
            load_manifest(path).commands_guide_channel_id,
            "123456789012345678",
        )

    def test_persist_commands_guide_channel_id_rejects_invalid_and_bool(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        for bad_value in (None, "", "not-a-snowflake", "123abc", True, False, 1.5):
            with self.subTest(bad_value=bad_value):
                with self.assertRaisesRegex(ConfigError, "snowflake"):
                    persist_manifest_commands_guide_channel_id(manifest, bad_value)
        self.assertNotIn(
            "commands_guide_channel_id",
            json.loads(path.read_text(encoding="utf-8")),
        )

    def test_persist_commands_guide_channel_id_guards_against_secrets(self):
        path = self.write_manifest({"slug": "s"})
        manifest = load_manifest(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["bot_token"] = "super-secret-value"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            persist_manifest_commands_guide_channel_id(
                manifest, "123456789012345678"
            )
        self.assertIn("must not contain secrets", str(ctx.exception))
        self.assertNotIn("super-secret-value", str(ctx.exception))
        self.assertNotIn(
            "commands_guide_channel_id",
            json.loads(path.read_text(encoding="utf-8")),
        )

    def test_ranks_rejects_invalid_shape_keys_and_values(self):
        cases = [
            ["not", "an", "object"],
            {"": "123"},
            {"   ": "123"},
            {"member": "not-a-snowflake"},
            {"member": "123abc"},
            {"member": True},
            {"member": 123},
            {"member": ["123"]},
        ]
        for bad_ranks in cases:
            with self.subTest(bad_ranks=bad_ranks):
                path = self.write_manifest({"slug": "s", "ranks": bad_ranks})
                with self.assertRaisesRegex(ConfigError, "ranks"):
                    load_manifest(path)


class CredentialsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write_env(self, content, mode):
        path = self.dir / "srv.env"
        path.write_text(content, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_loads_valid_0600_credentials(self):
        path = self.write_env("DISCORD_BOT_TOKEN=secret-token\nDISCORD_CLIENT_ID=777\n", 0o600)
        creds = load_credentials(path)
        self.assertEqual(creds.bot_token, "secret-token")
        self.assertEqual(creds.client_id, "777")
        self.assertNotIn("secret-token", repr(creds))

    def test_rejects_world_readable_mode_without_leaking_secret(self):
        path = self.write_env("DISCORD_BOT_TOKEN=do-not-print-me\n", 0o644)
        with self.assertRaises(ConfigError) as ctx:
            load_credentials(path)
        message = str(ctx.exception)
        self.assertIn("0644", message)
        self.assertIn("expected 0600", message)
        self.assertNotIn("do-not-print-me", message)

    def test_inspect_credentials_reports_mode_and_presence_without_values(self):
        path = self.write_env("DISCORD_BOT_TOKEN=top-secret-value\n", 0o640)
        info = inspect_credentials(path)
        self.assertTrue(info["present"])
        self.assertFalse(info["valid"])
        self.assertFalse(info["mode_ok"])
        self.assertTrue(info["has_bot_token"])
        self.assertEqual(info["mode"], "0640")
        self.assertNotIn("top-secret-value", json.dumps(info))

    def test_inspect_credentials_valid(self):
        path = self.write_env(
            "DISCORD_BOT_TOKEN=super-secret-token-value\nDISCORD_CLIENT_ID=cid\n", 0o600
        )
        info = inspect_credentials(path)
        self.assertTrue(info["valid"])
        self.assertTrue(info["mode_ok"])
        self.assertEqual(info["mode"], "0600")
        self.assertNotIn("super-secret-token-value", json.dumps(info))

    def test_missing_bot_token_fails_loud(self):
        path = self.write_env("DISCORD_CLIENT_ID=777\n", 0o600)
        with self.assertRaisesRegex(ConfigError, "DISCORD_BOT_TOKEN"):
            load_credentials(path)

    def test_default_config_dir_is_home_dot_config_thevoid(self):
        home = self.dir / "home"
        with mock.patch.dict(os.environ, {"HOME": str(home)}, clear=False):
            os.environ.pop("THEVOID_CONFIG_DIR", None)
            self.assertEqual(credentials_path("srv"), home / ".config" / "thevoid" / "srv.env")


if __name__ == "__main__":
    unittest.main()
