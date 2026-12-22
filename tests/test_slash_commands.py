import io
import json
import unittest
import urllib.error
from email.message import Message
from types import SimpleNamespace

from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.slash_commands import (
    BOOLEAN,
    CHANNEL,
    CHANNEL_MESSAGE_WITH_SOURCE,
    CHAT_INPUT,
    DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
    DEFAULT_TEMPLATE_KEYS,
    EPHEMERAL_FLAG,
    STRING,
    USER,
    SlashCommandError,
    build_command_schemas,
    defer_ephemeral,
    edit_deferred_response,
    reply_ephemeral,
    send_ephemeral_followup,
    sync_guild_commands,
)

TOKEN = "very-secret-bot-token"
INTERACTION_TOKEN = "interaction-token-secret"


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (dict, list)):
            self._data = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, bytes):
            self._data = payload
        else:
            self._data = str(payload).encode("utf-8")

    def read(self):
        return self._data

    def close(self):
        return None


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


def make_http_error(url, code, message, *, body=b"", headers=None):
    return urllib.error.HTTPError(
        url,
        code,
        message,
        Message(headers or {}),
        io.BytesIO(body),
    )


def manifest(locale="en", guild_id="100", client_id="200"):
    return SimpleNamespace(locale=locale, guild_id=guild_id, client_id=client_id)


class CommandSchemaTests(unittest.TestCase):
    def test_schemas_for_en_and_es_match_canonical_surface(self):
        expected_descriptions = {
            "en": (
                "Create a managed [IC] roleplay channel",
                "Invite a player to a restricted [IC] channel",
            ),
            "es": (
                "Crea un canal de rol [IC] gestionado",
                "Invita a un jugador a un canal [IC] restringido",
            ),
        }
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                schemas = build_command_schemas(locale)
                self.assertEqual([schema["name"] for schema in schemas], ["create", "invite"])
                self.assertNotIn("new", [schema["name"] for schema in schemas])
                create, invite = schemas
                self.assertEqual(
                    (create["description"], invite["description"]),
                    expected_descriptions[locale],
                )
                self.assertEqual(create["type"], CHAT_INPUT)
                self.assertEqual(
                    [option["name"] for option in create["options"]],
                    ["name", "template", "restricted", "topic"],
                )
                by_name = {option["name"]: option for option in create["options"]}
                self.assertEqual(by_name["name"]["type"], STRING)
                self.assertTrue(by_name["name"]["required"])
                self.assertEqual(by_name["template"]["type"], STRING)
                self.assertFalse(by_name["template"]["required"])
                self.assertEqual(
                    [choice["value"] for choice in by_name["template"]["choices"]],
                    list(DEFAULT_TEMPLATE_KEYS),
                )
                self.assertEqual(by_name["restricted"]["type"], BOOLEAN)
                self.assertFalse(by_name["restricted"]["required"])
                self.assertEqual(by_name["topic"]["type"], STRING)
                self.assertFalse(by_name["topic"]["required"])

                self.assertEqual(invite["type"], CHAT_INPUT)
                invite_options = {option["name"]: option for option in invite["options"]}
                self.assertEqual(list(invite_options), ["user", "channel"])
                self.assertEqual(invite_options["user"]["type"], USER)
                self.assertTrue(invite_options["user"]["required"])
                self.assertEqual(invite_options["channel"]["type"], CHANNEL)
                self.assertFalse(invite_options["channel"]["required"])
                self.assertEqual(invite_options["channel"]["channel_types"], [0])

    def test_custom_template_keys_extend_choices(self):
        schemas = build_command_schemas("en", template_keys=("tavern", "duel"))
        template = schemas[0]["options"][1]
        self.assertEqual(
            [choice["value"] for choice in template["choices"]],
            ["tavern", "duel"],
        )
        self.assertEqual(template["choices"][1]["name"], "Duel")

    def test_invalid_locale_and_template_keys_fail_loud(self):
        with self.assertRaises(SlashCommandError):
            build_command_schemas("fr")
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", template_keys=())
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", template_keys="scene")


class SyncGuildCommandsTests(unittest.TestCase):
    def test_sync_bulk_overwrites_guild_commands_idempotently(self):
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                opener = FakeUrlopen(
                    [
                        FakeResponse([{"id": "1", "name": "create"}]),
                        FakeResponse([{"id": "1", "name": "create"}]),
                    ]
                )
                client = DiscordClient(TOKEN, urlopen=opener)
                first = sync_guild_commands(client, manifest(locale=locale))
                second = sync_guild_commands(client, manifest(locale=locale))
                self.assertEqual(first, second)
                self.assertEqual(len(opener.requests), 2)
                first_request, second_request = opener.requests
                self.assertEqual(first_request.get_method(), "PUT")
                self.assertEqual(
                    first_request.full_url,
                    "https://discord.com/api/v10/applications/200/guilds/100/commands",
                )
                self.assertEqual(first_request.get_header("Authorization"), f"Bot {TOKEN}")
                self.assertEqual(first_request.data, second_request.data)
                payload = json.loads(first_request.data.decode("utf-8"))
                self.assertEqual([entry["name"] for entry in payload], ["create", "invite"])
                self.assertEqual(
                    [entry["description"] for entry in payload],
                    [entry["description"] for entry in build_command_schemas(locale)],
                )

    def test_application_id_resolution_order(self):
        manifest_with_ids = manifest()
        credentials = SimpleNamespace(client_id="300")

        cases = [
            ("999", credentials, manifest_with_ids, "999"),
            (None, credentials, manifest_with_ids, "300"),
            (None, SimpleNamespace(client_id=None), manifest_with_ids, "200"),
        ]
        for explicit, creds, manifest_obj, expected_app_id in cases:
            with self.subTest(expected_app_id=expected_app_id):
                opener = FakeUrlopen([FakeResponse([{"id": "1"}])])
                client = DiscordClient(TOKEN, urlopen=opener)
                sync_guild_commands(
                    client,
                    manifest_obj,
                    credentials=creds,
                    application_id=explicit,
                )
                self.assertEqual(
                    opener.requests[0].full_url,
                    f"https://discord.com/api/v10/applications/{expected_app_id}"
                    "/guilds/100/commands",
                )

    def test_application_id_falls_back_to_get_current_application(self):
        opener = FakeUrlopen([FakeResponse({"id": "777"}), FakeResponse([])])
        client = DiscordClient(TOKEN, urlopen=opener)
        result = sync_guild_commands(client, manifest(client_id=None))
        self.assertEqual(result, [])
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(
            opener.requests[0].full_url,
            "https://discord.com/api/v10/applications/@me",
        )
        self.assertEqual(
            opener.requests[1].full_url,
            "https://discord.com/api/v10/applications/777/guilds/100/commands",
        )

    def test_missing_guild_id_fails_loud_before_network(self):
        opener = FakeUrlopen([])
        client = DiscordClient(TOKEN, urlopen=opener)
        with self.assertRaises(SlashCommandError):
            sync_guild_commands(client, manifest(guild_id=None))
        self.assertEqual(opener.requests, [])

    def test_invalid_locale_fails_loud_before_network(self):
        opener = FakeUrlopen([])
        client = DiscordClient(TOKEN, urlopen=opener)
        with self.assertRaises(SlashCommandError):
            sync_guild_commands(client, manifest(locale="fr"))
        self.assertEqual(opener.requests, [])

    def test_bulk_overwrite_validates_response_shape(self):
        opener = FakeUrlopen([FakeResponse({"unexpected": True})])
        client = DiscordClient(TOKEN, urlopen=opener)
        with self.assertRaises(DiscordAPIError):
            client.bulk_overwrite_guild_commands("200", "100", [{"name": "create"}])


class InteractionHelperTests(unittest.TestCase):
    def _call(self, helper, response=None):
        opener = FakeUrlopen([FakeResponse(response if response is not None else b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        result = helper(client)
        self.assertEqual(len(opener.requests), 1)
        return result, opener.requests[0]

    def test_reply_ephemeral_endpoint_auth_and_payload(self):
        result, request = self._call(
            lambda client: reply_ephemeral(
                client,
                interaction_id="interaction-1",
                interaction_token=INTERACTION_TOKEN,
                content="Room created",
            )
        )
        self.assertIsNone(result)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.full_url,
            f"https://discord.com/api/v10/interactions/interaction-1/"
            f"{INTERACTION_TOKEN}/callback",
        )
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {
                "type": CHANNEL_MESSAGE_WITH_SOURCE,
                "data": {"content": "Room created", "flags": EPHEMERAL_FLAG},
            },
        )

    def test_defer_ephemeral_endpoint_auth_and_payload(self):
        result, request = self._call(
            lambda client: defer_ephemeral(
                client,
                interaction_id="interaction-1",
                interaction_token=INTERACTION_TOKEN,
            )
        )
        self.assertIsNone(result)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.full_url,
            f"https://discord.com/api/v10/interactions/interaction-1/"
            f"{INTERACTION_TOKEN}/callback",
        )
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {
                "type": DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
                "data": {"flags": EPHEMERAL_FLAG},
            },
        )

    def test_edit_deferred_response_endpoint_auth_and_payload(self):
        result, request = self._call(
            lambda client: edit_deferred_response(
                client,
                application_id="200",
                interaction_token=INTERACTION_TOKEN,
                content="Room ready",
            ),
            response={"content": "Room ready"},
        )
        self.assertEqual(result, {"content": "Room ready"})
        self.assertEqual(request.get_method(), "PATCH")
        self.assertEqual(
            request.full_url,
            f"https://discord.com/api/v10/webhooks/200/{INTERACTION_TOKEN}"
            "/messages/@original",
        )
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {"content": "Room ready"},
        )

    def test_send_ephemeral_followup_endpoint_auth_and_payload(self):
        result, request = self._call(
            lambda client: send_ephemeral_followup(
                client,
                application_id="200",
                interaction_token=INTERACTION_TOKEN,
                content="Extra detail",
            ),
            response={"id": "message-1"},
        )
        self.assertEqual(result, {"id": "message-1"})
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.full_url,
            f"https://discord.com/api/v10/webhooks/200/{INTERACTION_TOKEN}",
        )
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {"content": "Extra detail", "flags": EPHEMERAL_FLAG},
        )

    def test_helpers_fail_loud_on_empty_content_or_ids(self):
        opener = FakeUrlopen([])
        client = DiscordClient(TOKEN, urlopen=opener)
        with self.assertRaises(SlashCommandError):
            reply_ephemeral(
                client,
                interaction_id="interaction-1",
                interaction_token=INTERACTION_TOKEN,
                content="",
            )
        with self.assertRaises(SlashCommandError):
            reply_ephemeral(
                client,
                interaction_id="interaction-1",
                interaction_token=INTERACTION_TOKEN,
                content="   ",
            )
        with self.assertRaises(SlashCommandError):
            defer_ephemeral(
                client,
                interaction_id="",
                interaction_token=INTERACTION_TOKEN,
            )
        with self.assertRaises(SlashCommandError):
            edit_deferred_response(
                client,
                application_id="200",
                interaction_token=INTERACTION_TOKEN,
                content=" ",
            )
        with self.assertRaises(SlashCommandError):
            send_ephemeral_followup(
                client,
                application_id="200",
                interaction_token="",
                content="hello",
            )
        self.assertEqual(opener.requests, [])

    def test_interaction_errors_redact_interaction_token_and_bot_token(self):
        error = make_http_error(
            "https://discord.com/api/v10/interactions/1/token/callback",
            401,
            "Unauthorized",
            body=json.dumps(
                {
                    "message": f"Invalid Interaction Token {INTERACTION_TOKEN}",
                    "code": 50027,
                }
            ).encode("utf-8"),
        )
        opener = FakeUrlopen([error])
        client = DiscordClient(TOKEN, urlopen=opener)
        with self.assertRaises(DiscordAPIError) as ctx:
            reply_ephemeral(
                client,
                interaction_id="interaction-1",
                interaction_token=INTERACTION_TOKEN,
                content="hello",
            )
        message = str(ctx.exception)
        self.assertNotIn(INTERACTION_TOKEN, message)
        self.assertNotIn(TOKEN, message)
        self.assertIn("[redacted]", message)

    def test_interaction_response_shape_errors_redact_interaction_token(self):
        for call, expected_method in (
            (
                lambda client: edit_deferred_response(
                    client,
                    application_id="200",
                    interaction_token=INTERACTION_TOKEN,
                    content="done",
                ),
                "PATCH",
            ),
            (
                lambda client: send_ephemeral_followup(
                    client,
                    application_id="200",
                    interaction_token=INTERACTION_TOKEN,
                    content="done",
                ),
                "POST",
            ),
        ):
            with self.subTest(method=expected_method):
                opener = FakeUrlopen([FakeResponse(["unexpected"])])
                client = DiscordClient(TOKEN, urlopen=opener)
                with self.assertRaises(DiscordAPIError) as ctx:
                    call(client)
                self.assertNotIn(INTERACTION_TOKEN, str(ctx.exception))
                self.assertNotIn(TOKEN, str(ctx.exception))

    def test_client_methods_validate_empty_arguments(self):
        client = DiscordClient(TOKEN, urlopen=FakeUrlopen([]))
        with self.assertRaises(ValueError):
            client.create_interaction_response("", INTERACTION_TOKEN, {"type": 4})
        with self.assertRaises(ValueError):
            client.create_interaction_response("id", INTERACTION_TOKEN, {})
        with self.assertRaises(ValueError):
            client.edit_original_interaction_response("200", "", {"content": "x"})
        with self.assertRaises(ValueError):
            client.create_followup_message("", INTERACTION_TOKEN, {"content": "x"})
        with self.assertRaises(ValueError):
            client.bulk_overwrite_guild_commands("200", "100", [])
        with self.assertRaises(ValueError):
            client.bulk_overwrite_guild_commands("", "100", [{"name": "create"}])


if __name__ == "__main__":
    unittest.main()
