import contextlib
import io
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest import mock

from thevoid.cli import main
from thevoid.config import Manifest
from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.messages import (
    MESSAGE_CONTENT_LIMIT,
    MESSAGE_TEMPLATES,
    MessageError,
    delete_managed_messages,
    list_channel_messages,
    publish_managed_message,
    render_message,
)


def make_manifest(locale="en", guild_id="guild1"):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="app1",
        owner_id="owner",
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
    )


class FakeMessageClient:
    def __init__(self, messages=None, guild_id="guild1", channel_id="chan1"):
        self.channel = {
            "id": channel_id,
            "guild_id": guild_id,
            "type": 0,
            "name": "guide",
        }
        self.history = [dict(message) for message in (messages or [])]
        self.created_calls = []
        self.edit_calls = []
        self.delete_calls = []
        self.get_messages_calls = []
        self.get_channel_calls = []
        self._next_id = 9000

    def get_channel(self, channel_id):
        self.get_channel_calls.append(channel_id)
        if str(channel_id) != self.channel["id"]:
            return {"id": str(channel_id), "guild_id": self.channel["guild_id"]}
        return dict(self.channel)

    def create_message(self, channel_id, content):
        self.created_calls.append((channel_id, content))
        message_id = str(self._next_id)
        self._next_id += 1
        self.history.append(
            {
                "id": message_id,
                "content": content,
                "timestamp": "2024-01-01T00:00:00+00:00",
                "author": {"id": "bot1", "username": "theVoidBot"},
            }
        )
        return {
            "id": message_id,
            "channel_id": channel_id,
            "content": content,
        }

    def edit_message(self, channel_id, message_id, content):
        self.edit_calls.append((channel_id, message_id, content))
        for message in self.history:
            if str(message["id"]) == str(message_id):
                message["content"] = content
        return {"id": message_id, "channel_id": channel_id, "content": content}

    def delete_message(self, channel_id, message_id):
        self.delete_calls.append((channel_id, message_id))
        self.history = [
            message
            for message in self.history
            if str(message["id"]) != str(message_id)
        ]

    def get_messages(self, channel_id, *, after=None, limit=100):
        self.get_messages_calls.append((channel_id, after, limit))
        return [dict(message) for message in self.history[:limit]]


class FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def close(self):
        pass


class EmptyResponse(FakeResponse):
    def __init__(self):
        self._data = b""


class FakeUrlopen:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_http_error(url, code, message, *, body=b""):
    import urllib.error

    return urllib.error.HTTPError(
        url, code, message, Message({}), io.BytesIO(body)
    )


class TemplateTests(unittest.TestCase):
    def test_catalog_exposes_all_localized_types(self):
        self.assertEqual(tuple(MESSAGE_TEMPLATES), ("en", "es"))
        for locale in ("en", "es"):
            self.assertEqual(
                tuple(MESSAGE_TEMPLATES[locale]),
                ("welcome", "area_guide", "notice"),
            )

    def test_welcome_en_and_es_include_configurable_rank_summary(self):
        en = render_message(
            "welcome",
            "en",
            server_name="Example Realm",
            ranks={"Initiate": "Newcomer", "Member": "Full player"},
        )
        self.assertIn("Welcome to Example Realm", en)
        self.assertIn("You have crossed into the Void", en)
        self.assertIn("Rank overview", en)
        self.assertIn("**Initiate**: Newcomer", en)
        self.assertIn("**Member**: Full player", en)
        self.assertIn("[IC]", en)
        self.assertIn("[OOC]", en)
        self.assertNotIn("mirror", en.lower())

        es = render_message(
            "welcome",
            "es",
            server_name="Reino Ejemplo",
            ranks=["Iniciado: recién llegado", "Miembro: jugador pleno"],
        )
        self.assertIn("Bienvenido/a a Reino Ejemplo", es)
        self.assertIn("Has cruzado el umbral del Vacío", es)
        self.assertIn("Resumen de rangos", es)
        self.assertIn("- Iniciado: recién llegado", es)
        self.assertIn("- Miembro: jugador pleno", es)
        self.assertNotIn("Rank overview", es)
        self.assertNotIn("Initiate", es)
        self.assertNotIn("mirror", es.lower())

    def test_welcome_without_ranks_uses_neutral_default_without_hardcoding(self):
        en = render_message("welcome", "en")
        self.assertIn("published by the server staff", en)
        self.assertIn("You have crossed into the Void", en)
        es = render_message("welcome", "es")
        self.assertIn("publicados por el staff del servidor", es)
        self.assertIn("Has cruzado el umbral del Vacío", es)
        for text in (en, es):
            self.assertNotIn("initiate", text.lower())
            self.assertNotIn("officer", text.lower())
            self.assertNotIn("123456", text)

    def test_area_guide_en_and_es_include_area_and_ic_ooc_tags(self):
        en = render_message(
            "area_guide",
            "en",
            area="Tavern",
            purpose="Casual scenes and social encounters.",
        )
        self.assertIn("Area guide: Tavern", en)
        self.assertIn("Casual scenes and social encounters.", en)
        self.assertIn("`[IC]`", en)
        self.assertIn("`[OOC]`", en)
        self.assertIn("In-Character", en)
        self.assertIn("Out-Of-Character", en)
        self.assertIn("watched from the shadows", en)
        self.assertNotIn("mirror", en.lower())

        es = render_message(
            "area_guide",
            "es",
            area="Taberna",
            purpose="Escenas casuales y encuentros sociales.",
        )
        self.assertIn("Guía de área: Taberna", es)
        self.assertIn("Escenas casuales y encuentros sociales.", es)
        self.assertIn("`[IC]`", es)
        self.assertIn("`[OOC]`", es)
        self.assertIn("mantenete en personaje", es)
        self.assertIn("observa desde las sombras", es)
        self.assertNotIn("Area guide", es)
        self.assertNotIn("mirror", es.lower())

    def test_notice_en_and_es_require_body_and_render_title(self):
        en = render_message(
            "notice", "en", title="Maintenance", body="The server restarts at midnight."
        )
        self.assertIn("### Maintenance", en)
        self.assertIn("The server restarts at midnight.", en)

        es = render_message(
            "notice", "es", title="Mantenimiento", body="El servidor reinicia a medianoche."
        )
        self.assertIn("### Mantenimiento", es)
        self.assertIn("El servidor reinicia a medianoche.", es)

        with self.assertRaisesRegex(MessageError, "non-empty body"):
            render_message("notice", "en")
        with self.assertRaisesRegex(MessageError, "non-empty body"):
            render_message("notice", "es", body="   ")

    def test_validation_fails_loud_for_locale_type_and_length(self):
        with self.assertRaisesRegex(MessageError, "unsupported locale"):
            render_message("welcome", "fr")
        with self.assertRaisesRegex(MessageError, "unknown message type"):
            render_message("announcement", "en")
        with self.assertRaisesRegex(MessageError, "non-empty"):
            render_message("", "en")
        with self.assertRaisesRegex(MessageError, str(MESSAGE_CONTENT_LIMIT)):
            render_message(
                "notice",
                "en",
                body="x" * (MESSAGE_CONTENT_LIMIT + 1),
            )
        with self.assertRaisesRegex(MessageError, "non-empty"):
            render_message("welcome", "en", server_name="  ")
        with self.assertRaisesRegex(MessageError, "must be a string"):
            render_message("welcome", "en", ranks={"Initiate": ["bad"]})


class PublishMessageTests(unittest.TestCase):
    def test_publish_creates_message_and_returns_id_then_updates_without_duplicates(self):
        client = FakeMessageClient()
        manifest = make_manifest()
        created = publish_managed_message(
            client,
            manifest,
            channel_id="chan1",
            message_type="welcome",
            locale="en",
            ranks={"Initiate": "Newcomer"},
        )
        self.assertEqual(created["action"], "published")
        self.assertTrue(created["created"])
        self.assertFalse(created["updated"])
        self.assertEqual(created["message_id"], "9000")
        self.assertEqual(len(client.created_calls), 1)
        self.assertEqual(client.edit_calls, [])
        self.assertEqual(len(client.history), 1)

        updated = publish_managed_message(
            client,
            manifest,
            channel_id="chan1",
            message_type="welcome",
            locale="en",
            message_id=created["message_id"],
            ranks={"Initiate": "Updated newcomer"},
        )
        self.assertEqual(updated["action"], "updated")
        self.assertTrue(updated["updated"])
        self.assertFalse(updated["created"])
        self.assertEqual(updated["message_id"], "9000")
        self.assertEqual(len(client.created_calls), 1)
        self.assertEqual(len(client.edit_calls), 1)
        self.assertEqual(len(client.history), 1)
        self.assertIn("Updated newcomer", client.history[0]["content"])

        again = publish_managed_message(
            client,
            manifest,
            channel_id="chan1",
            message_type="welcome",
            locale="en",
            message_id="9000",
            ranks={"Initiate": "Updated newcomer"},
        )
        self.assertEqual(again["action"], "updated")
        self.assertEqual(len(client.created_calls), 1)
        self.assertEqual(len(client.history), 1)

    def test_publish_dry_run_does_not_create_or_edit(self):
        client = FakeMessageClient(
            messages=[{"id": "700", "content": "old", "author": {}, "timestamp": "t"}]
        )
        manifest = make_manifest()
        preview_new = publish_managed_message(
            client,
            manifest,
            channel_id="chan1",
            message_type="notice",
            locale="es",
            body="Aviso de prueba",
            dry_run=True,
        )
        self.assertEqual(preview_new["action"], "would_publish")
        self.assertIsNone(preview_new["message_id"])
        self.assertFalse(preview_new["created"])

        preview_update = publish_managed_message(
            client,
            manifest,
            channel_id="chan1",
            message_type="notice",
            locale="es",
            message_id="700",
            body="Aviso actualizado",
            dry_run=True,
        )
        self.assertEqual(preview_update["action"], "would_update")
        self.assertEqual(preview_update["message_id"], "700")
        self.assertEqual(client.created_calls, [])
        self.assertEqual(client.edit_calls, [])
        self.assertEqual(client.history[0]["content"], "old")

    def test_publish_rejects_wrong_guild_and_missing_channel(self):
        client = FakeMessageClient()
        with self.assertRaisesRegex(MessageError, "declares guild_id guild2"):
            publish_managed_message(
                client,
                make_manifest(guild_id="guild2"),
                channel_id="chan1",
                message_type="notice",
                body="Hello",
            )
        client = FakeMessageClient()
        client.channel.pop("guild_id")
        with self.assertRaisesRegex(MessageError, "missing guild_id"):
            publish_managed_message(
                client,
                make_manifest(),
                channel_id="chan1",
                message_type="notice",
                body="Hello",
            )


class ListMessagesTests(unittest.TestCase):
    def test_list_returns_normalized_messages(self):
        client = FakeMessageClient(
            messages=[
                {
                    "id": "5001",
                    "content": "first",
                    "timestamp": "2024-01-01T00:00:00+00:00",
                    "author": {"id": "bot1", "username": "theVoidBot"},
                },
                {
                    "id": "5002",
                    "content": "second",
                    "timestamp": "2024-01-01T00:01:00+00:00",
                    "author": {"id": "u2", "username": "alice"},
                },
            ]
        )
        result = list_channel_messages(
            client, make_manifest(), channel_id="chan1", limit=50
        )
        self.assertEqual(result["channel_id"], "chan1")
        self.assertEqual(result["count"], 2)
        self.assertEqual([m["id"] for m in result["messages"]], ["5001", "5002"])
        self.assertEqual(result["messages"][0]["author"]["username"], "theVoidBot")
        self.assertEqual(client.get_messages_calls, [("chan1", None, 50)])

    def test_list_validates_limit_and_channel(self):
        client = FakeMessageClient()
        with self.assertRaisesRegex(MessageError, "between 1 and 100"):
            list_channel_messages(client, make_manifest(), channel_id="chan1", limit=0)
        with self.assertRaisesRegex(MessageError, "between 1 and 100"):
            list_channel_messages(client, make_manifest(), channel_id="chan1", limit=101)
        with self.assertRaisesRegex(MessageError, "channel_id"):
            list_channel_messages(client, make_manifest(), channel_id="  ")


class DeleteMessagesTests(unittest.TestCase):
    def _client(self):
        return FakeMessageClient(
            messages=[
                {"id": "5001", "content": "one", "author": {}, "timestamp": "t1"},
                {"id": "5002", "content": "two", "author": {}, "timestamp": "t2"},
                {"id": "5003", "content": "three", "author": {}, "timestamp": "t3"},
            ]
        )

    def test_delete_requires_confirm_or_dry_run(self):
        client = self._client()
        with self.assertRaisesRegex(MessageError, "--confirm.*--dry-run"):
            delete_managed_messages(
                client,
                make_manifest(),
                channel_id="chan1",
                message_ids=["5001"],
            )
        self.assertEqual(client.delete_calls, [])
        with self.assertRaisesRegex(MessageError, "not both"):
            delete_managed_messages(
                client,
                make_manifest(),
                channel_id="chan1",
                message_ids=["5001"],
                confirm=True,
                dry_run=True,
            )
        self.assertEqual(client.delete_calls, [])

    def test_delete_requires_explicit_message_ids(self):
        client = self._client()
        for ids in (None, [], [""], "   "):
            with self.subTest(ids=ids):
                with self.assertRaisesRegex(
                    MessageError, "explicit message IDs.*blind bulk"
                ):
                    delete_managed_messages(
                        client,
                        make_manifest(),
                        channel_id="chan1",
                        message_ids=ids,
                        confirm=True,
                    )
        self.assertEqual(client.delete_calls, [])

    def test_delete_dry_run_previews_without_deleting(self):
        client = self._client()
        result = delete_managed_messages(
            client,
            make_manifest(),
            channel_id="chan1",
            message_ids=["5001", "5003"],
            dry_run=True,
        )
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["would_delete"], ["5001", "5003"])
        self.assertEqual(result["deleted"], [])
        self.assertEqual(client.delete_calls, [])

    def test_delete_confirm_removes_only_explicit_ids(self):
        client = self._client()
        result = delete_managed_messages(
            client,
            make_manifest(),
            channel_id="chan1",
            message_ids=["5001", "5001", "5003"],
            confirm=True,
        )
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["message_ids"], ["5001", "5003"])
        self.assertEqual(result["deleted"], ["5001", "5003"])
        self.assertEqual(
            client.delete_calls, [("chan1", "5001"), ("chan1", "5003")]
        )
        self.assertEqual([m["id"] for m in client.history], ["5002"])


class DiscordClientMessageEndpointTests(unittest.TestCase):
    def test_edit_message_uses_patch_and_delete_uses_delete(self):
        opener = FakeUrlopen(
            [
                FakeResponse({"id": "m1", "content": "updated"}),
                EmptyResponse(),
            ]
        )
        client = DiscordClient("secret-token", urlopen=opener)
        edited = client.edit_message("chan1", "m1", "updated")
        self.assertEqual(edited["content"], "updated")
        patch = opener.requests[0]
        self.assertEqual(patch.get_method(), "PATCH")
        self.assertEqual(
            patch.full_url,
            "https://discord.com/api/v10/channels/chan1/messages/m1",
        )
        self.assertEqual(
            json.loads(patch.data.decode("utf-8")), {"content": "updated"}
        )
        client.delete_message("chan1", "m1")
        delete = opener.requests[1]
        self.assertEqual(delete.get_method(), "DELETE")
        self.assertEqual(
            delete.full_url,
            "https://discord.com/api/v10/channels/chan1/messages/m1",
        )
        self.assertIsNone(delete.data)

    def test_message_content_limit_and_empty_fail_loud_before_request(self):
        opener = FakeUrlopen([])
        client = DiscordClient("secret-token", urlopen=opener)
        with self.assertRaisesRegex(ValueError, str(MESSAGE_CONTENT_LIMIT)):
            client.edit_message("chan1", "m1", "x" * (MESSAGE_CONTENT_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, "non-empty"):
            client.edit_message("chan1", "m1", "   ")
        with self.assertRaisesRegex(ValueError, str(MESSAGE_CONTENT_LIMIT)):
            client.create_message("chan1", "x" * (MESSAGE_CONTENT_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, "message_id"):
            client.delete_message("chan1", "  ")
        self.assertEqual(opener.requests, [])

    def test_api_error_on_edit_is_actionable(self):
        error = make_http_error(
            "https://discord.com/api/v10/channels/chan1/messages/m1",
            404,
            "Not Found",
            body=b'{"message":"Unknown Message","code":10008}',
        )
        opener = FakeUrlopen([error])
        client = DiscordClient("secret-token", urlopen=opener)
        with self.assertRaises(DiscordAPIError) as ctx:
            client.edit_message("chan1", "m1", "updated")
        message = str(ctx.exception)
        self.assertIn("HTTP 404", message)
        self.assertIn("Unknown Message", message)
        self.assertNotIn("secret-token", message)


class MessagesCliTests(unittest.TestCase):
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

    def write_manifest(self, locale="en"):
        path = self.project / ".thevoid.json"
        path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "name": "Server",
                    "guild_id": "guild1",
                    "client_id": "app1",
                    "owner_id": "owner",
                    "locale": locale,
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

    def run_cli(self, argv, fake_client=None):
        out = io.StringIO()
        err = io.StringIO()
        if fake_client is not None:
            with mock.patch("thevoid.cli.DiscordClient", return_value=fake_client):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(argv)
        else:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_messages_render_cli_json_en_and_es(self):
        code, out, err = self.run_cli(
            [
                "messages",
                "render",
                "--type",
                "welcome",
                "--locale",
                "es",
                "--server-name",
                "Reino",
                "--rank",
                "Iniciado",
                "--rank",
                "Miembro",
                "--json",
            ]
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["type"], "welcome")
        self.assertEqual(payload["locale"], "es")
        self.assertIn("Bienvenido/a a Reino", payload["content"])
        self.assertIn("- Iniciado", payload["content"])
        self.assertIn("- Miembro", payload["content"])

        self.write_manifest(locale="en")
        code, out, err = self.run_cli(
            [
                "messages",
                "render",
                "--type",
                "notice",
                "--title",
                "Update",
                "--body",
                "Operational notice.",
                "--json",
            ]
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["locale"], "en")
        self.assertIn("### Update", payload["content"])
        self.assertIn("Operational notice.", payload["content"])

        code, out, err = self.run_cli(
            [
                "messages",
                "render",
                "--type",
                "welcome",
                "--locale",
                "fr",
                "--json",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("unsupported locale", err)
        self.assertEqual(out, "")

    def test_messages_publish_cli_json_creates_then_updates_in_place(self):
        self.write_manifest(locale="en")
        self.write_env()
        fake = FakeMessageClient()
        code, out, err = self.run_cli(
            [
                "messages",
                "publish",
                "--channel",
                "chan1",
                "--type",
                "welcome",
                "--rank",
                "Initiate: newcomer",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        created = json.loads(out)
        self.assertEqual(created["action"], "published")
        self.assertTrue(created["created"])
        self.assertEqual(created["message_id"], "9000")
        self.assertEqual(len(fake.history), 1)
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

        code, out, err = self.run_cli(
            [
                "messages",
                "publish",
                "--channel",
                "chan1",
                "--type",
                "welcome",
                "--message-id",
                created["message_id"],
                "--rank",
                "Initiate: updated newcomer",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        updated = json.loads(out)
        self.assertEqual(updated["action"], "updated")
        self.assertTrue(updated["updated"])
        self.assertFalse(updated["created"])
        self.assertEqual(updated["message_id"], "9000")
        self.assertEqual(len(fake.created_calls), 1)
        self.assertEqual(len(fake.edit_calls), 1)
        self.assertEqual(len(fake.history), 1)
        self.assertIn("updated newcomer", fake.history[0]["content"])
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_messages_publish_cli_dry_run_does_not_mutate(self):
        self.write_manifest(locale="es")
        self.write_env()
        fake = FakeMessageClient()
        code, out, err = self.run_cli(
            [
                "messages",
                "publish",
                "--channel",
                "chan1",
                "--type",
                "area_guide",
                "--area",
                "Taberna",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["action"], "would_publish")
        self.assertIsNone(payload["message_id"])
        self.assertIn("Taberna", payload["content"])
        self.assertEqual(fake.created_calls, [])
        self.assertEqual(fake.edit_calls, [])

    def test_messages_list_cli_json(self):
        self.write_manifest()
        self.write_env()
        fake = FakeMessageClient(
            messages=[
                {
                    "id": "5001",
                    "content": "hello",
                    "timestamp": "2024-01-01T00:00:00+00:00",
                    "author": {"id": "bot1", "username": "theVoidBot"},
                }
            ]
        )
        code, out, err = self.run_cli(
            ["messages", "list", "--channel", "chan1", "--limit", "10", "--json"],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["messages"][0]["id"], "5001")
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_messages_delete_cli_fail_loud_and_safe_dry_run_confirm(self):
        self.write_manifest()
        self.write_env()
        fake = FakeMessageClient(
            messages=[
                {"id": "5001", "content": "one", "author": {}, "timestamp": "t1"},
                {"id": "5002", "content": "two", "author": {}, "timestamp": "t2"},
                {"id": "5003", "content": "three", "author": {}, "timestamp": "t3"},
            ]
        )

        code, out, err = self.run_cli(
            [
                "messages",
                "delete",
                "--channel",
                "chan1",
                "--message-id",
                "5001",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 1)
        self.assertIn("--confirm", err)
        self.assertIn("--dry-run", err)
        self.assertEqual(fake.delete_calls, [])

        code, out, err = self.run_cli(
            ["messages", "delete", "--channel", "chan1", "--confirm", "--json"],
            fake,
        )
        self.assertEqual(code, 1)
        self.assertIn("explicit message IDs", err)
        self.assertIn("blind bulk", err)
        self.assertEqual(fake.delete_calls, [])

        code, out, err = self.run_cli(
            [
                "messages",
                "delete",
                "--channel",
                "chan1",
                "--message-id",
                "5001,5002",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["would_delete"], ["5001", "5002"])
        self.assertEqual(payload["deleted"], [])
        self.assertEqual(fake.delete_calls, [])

        code, out, err = self.run_cli(
            [
                "messages",
                "delete",
                "--channel",
                "chan1",
                "--message-id",
                "5001",
                "--message-id",
                "5002",
                "--confirm",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["deleted"], ["5001", "5002"])
        self.assertEqual([m["id"] for m in fake.history], ["5003"])
        self.assertNotIn("very-secret-token", out)
        self.assertNotIn("very-secret-token", err)

    def test_messages_missing_action_fails_loud(self):
        code, out, err = self.run_cli(["messages"])
        self.assertEqual(code, 1)
        self.assertIn("render, publish, list or delete", err)


if __name__ == "__main__":
    unittest.main()
