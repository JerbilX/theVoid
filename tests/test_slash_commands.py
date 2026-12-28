import asyncio
import io
import json
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from types import SimpleNamespace

from thevoid.discord_client import DiscordAPIError, DiscordClient
from thevoid.gateway import GatewayClient
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW,
    MANAGE_CHANNELS,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    VIEW_CHANNEL,
)
from thevoid.profile_claim import split_content_blocks
from thevoid.slash_commands import (
    APPLICATION_COMMAND,
    BOOLEAN,
    CHANNEL,
    CHANNEL_MESSAGE_WITH_SOURCE,
    CHAT_INPUT,
    DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
    DEFAULT_TEMPLATE_KEYS,
    EPHEMERAL_FLAG,
    INVITE_OVERWRITE_ALLOW,
    STRING,
    SUB_COMMAND,
    USER,
    SlashCommandError,
    build_command_schemas,
    defer_ephemeral,
    edit_deferred_response,
    handle_interaction,
    register_slash_command_handlers,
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


def manifest(locale="en", guild_id="100", client_id="200", enabled_commands=("create", "invite")):
    return SimpleNamespace(
        locale=locale,
        guild_id=guild_id,
        client_id=client_id,
        enabled_commands=enabled_commands,
    )


class CommandSchemaTests(unittest.TestCase):
    def test_schemas_for_en_and_es_match_canonical_surface(self):
        expected_descriptions = {
            "en": (
                "Create a managed [IC] roleplay channel in the shadows",
                "Summon a player into a restricted [IC] channel",
            ),
            "es": (
                "Forja un canal de rol [IC] gestionado en las sombras",
                "Convoca a un jugador a un canal [IC] restringido",
            ),
        }
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                schemas = build_command_schemas(locale, enabled_commands=("create", "invite"))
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

    def test_profile_claim_schema_registers_required_string_option(self):
        for locale in ("en", "es"):
            with self.subTest(locale=locale):
                schemas = build_command_schemas(
                    locale, enabled_commands=("create", "invite", "profile")
                )
                self.assertEqual(
                    [schema["name"] for schema in schemas],
                    ["create", "invite", "profile"],
                )
                profile = schemas[2]
                self.assertEqual(profile["type"], CHAT_INPUT)
                self.assertTrue(profile["description"])
                self.assertEqual(len(profile["options"]), 1)
                claim = profile["options"][0]
                self.assertEqual(claim["name"], "claim")
                self.assertEqual(claim["type"], SUB_COMMAND)
                self.assertTrue(claim["description"])
                self.assertEqual(len(claim["options"]), 1)
                message_id = claim["options"][0]
                self.assertEqual(message_id["name"], "message_id")
                self.assertEqual(message_id["type"], STRING)
                self.assertTrue(message_id["required"])
                self.assertTrue(message_id["description"])

    def test_custom_template_keys_extend_choices(self):
        schemas = build_command_schemas(
            "en", template_keys=("tavern", "duel"), enabled_commands=("create",)
        )
        template = schemas[0]["options"][1]
        self.assertEqual(
            [choice["value"] for choice in template["choices"]],
            ["tavern", "duel"],
        )
        self.assertEqual(template["choices"][1]["name"], "Duel")

    def test_build_command_schemas_defaults_to_empty_and_filters_subset(self):
        self.assertEqual(build_command_schemas("en"), [])
        self.assertEqual(build_command_schemas("es", enabled_commands=()), [])
        only_create = build_command_schemas("en", enabled_commands=("create",))
        self.assertEqual([schema["name"] for schema in only_create], ["create"])
        only_invite = build_command_schemas("en", enabled_commands=("invite",))
        self.assertEqual([schema["name"] for schema in only_invite], ["invite"])

    def test_invalid_locale_template_keys_and_enabled_commands_fail_loud(self):
        with self.assertRaises(SlashCommandError):
            build_command_schemas("fr")
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", template_keys=(), enabled_commands=("create",))
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", template_keys="scene", enabled_commands=("create",))
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", enabled_commands="create")
        with self.assertRaises(SlashCommandError):
            build_command_schemas("en", enabled_commands=("unknown",))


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
                    [
                        entry["description"]
                        for entry in build_command_schemas(
                            locale, enabled_commands=("create", "invite")
                        )
                    ],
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

    def test_sync_defaults_to_empty_list_to_clear_guild_commands(self):
        opener = FakeUrlopen([FakeResponse([])])
        client = DiscordClient(TOKEN, urlopen=opener)
        manifest_without_commands = SimpleNamespace(
            locale="en", guild_id="100", client_id="200"
        )
        result = sync_guild_commands(client, manifest_without_commands)
        self.assertEqual(result, [])
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.requests[0].get_method(), "PUT")
        self.assertEqual(json.loads(opener.requests[0].data.decode("utf-8")), [])

    def test_sync_filters_subset_and_rejects_unknown_command_before_network(self):
        opener = FakeUrlopen([FakeResponse([{"id": "1", "name": "create"}])])
        client = DiscordClient(TOKEN, urlopen=opener)
        sync_guild_commands(client, manifest(enabled_commands=("create",)))
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual([entry["name"] for entry in payload], ["create"])

        empty_opener = FakeUrlopen([])
        empty_client = DiscordClient(TOKEN, urlopen=empty_opener)
        with self.assertRaises(SlashCommandError):
            sync_guild_commands(empty_client, manifest(enabled_commands=("bogus",)))
        self.assertEqual(empty_opener.requests, [])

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
            client.bulk_overwrite_guild_commands("200", "100", "not-a-list")
        with self.assertRaises(ValueError):
            client.bulk_overwrite_guild_commands("200", "100", ["not-a-dict"])
        with self.assertRaises(ValueError):
            client.bulk_overwrite_guild_commands("", "100", [{"name": "create"}])


class FakeGatewayTransport:
    def __init__(self, frames, on_stop=None):
        self.frames = list(frames)
        self.sent = []
        self.closed_codes = []
        self.connected_urls = []
        self._index = 0
        self._on_stop = on_stop

    async def connect(self, url):
        self.connected_urls.append(url)

    async def recv(self):
        if self._index < len(self.frames):
            frame = self.frames[self._index]
            self._index += 1
            return json.dumps(frame)
        if self._on_stop is not None:
            self._on_stop()
        await asyncio.sleep(30)

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def close(self, code=1000):
        self.closed_codes.append(code)


def _interaction_manifest(
    locale="en",
    guild_id="100",
    client_id="200",
    owner_id="900",
    raw=None,
    enabled_commands=("create", "invite"),
):
    return SimpleNamespace(
        locale=locale,
        guild_id=guild_id,
        client_id=client_id,
        owner_id=owner_id,
        enabled_commands=enabled_commands,
        raw=raw if raw is not None else {},
    )


def _interaction(
    name,
    options=None,
    *,
    interaction_id="int-1",
    token=INTERACTION_TOKEN,
    application_id="200",
    channel_id="500",
    user_id="400",
    permissions="0",
):
    return {
        "id": interaction_id,
        "type": APPLICATION_COMMAND,
        "token": token,
        "application_id": application_id,
        "channel_id": channel_id,
        "data": {
            "name": name,
            "options": options or [],
        },
        "member": {
            "user": {"id": user_id},
            "permissions": str(permissions),
        },
    }


def _find_overwrite(overwrites, target_id, target_type):
    for entry in overwrites:
        if entry["id"] == str(target_id) and entry["type"] == target_type:
            return entry
    return None


class SlashCommandHandlerTests(unittest.TestCase):
    def test_create_public_scene_in_configured_category_with_dual_ic_mark(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer callback
                FakeResponse({"id": "700"}),  # GET /users/@me (bot id)
                FakeResponse({"id": "801", "name": "moonlit-road"}),  # POST /guilds/100/channels
                FakeResponse([]),  # GET /channels/801/pins
                FakeResponse({"id": "901"}),  # POST /channels/801/messages (pinned notice)
                FakeResponse(b""),  # PUT /channels/801/pins/901
                FakeResponse({"content": "ok"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        owners = {}
        manifest_obj = _interaction_manifest(raw={"category_id": "333"})
        handle_interaction(
            client,
            manifest_obj,
            _interaction(
                "create",
                [
                    {"name": "name", "value": "moonlit-road"},
                    {"name": "template", "value": "scene"},
                ],
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            room_owners=owners,
        )
        self.assertEqual(len(opener.requests), 7)

        defer_payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(
            defer_payload,
            {
                "type": DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
                "data": {"flags": EPHEMERAL_FLAG},
            },
        )

        create_payload = json.loads(opener.requests[2].data.decode("utf-8"))
        self.assertEqual(create_payload["parent_id"], "333")
        self.assertTrue(create_payload["topic"].startswith("[IC] "))
        bot_ow = _find_overwrite(create_payload["permission_overwrites"], "700", 1)
        self.assertIsNotNone(bot_ow)
        self.assertEqual(int(bot_ow["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        self.assertIsNone(_find_overwrite(create_payload["permission_overwrites"], "100", 0))
        self.assertNotIn("801", owners)

        final_payload = json.loads(opener.requests[6].data.decode("utf-8"))
        self.assertIn("<#801>", final_payload["content"])
        self.assertIn("public", final_payload["content"])
        self.assertIn("Sealed", final_payload["content"])

    def test_create_restricted_plot_grants_creator_and_bot_overwrites(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer callback
                FakeResponse({"id": "700"}),  # GET /users/@me
                FakeResponse({"id": "802", "name": "secret-vault"}),  # POST channel
                FakeResponse([]),  # GET /channels/802/pins
                FakeResponse({"id": "902"}),  # POST pinned notice
                FakeResponse(b""),  # PUT pin
                FakeResponse({"content": "ok"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        owners = {}
        handle_interaction(
            client,
            _interaction_manifest(locale="es"),
            _interaction(
                "create",
                [
                    {"name": "name", "value": "secret-vault"},
                    {"name": "template", "value": "plot"},
                ],
                user_id="444",
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            category_id="555",
            room_owners=owners,
        )
        create_payload = json.loads(opener.requests[2].data.decode("utf-8"))
        self.assertEqual(create_payload["parent_id"], "555")
        self.assertTrue(create_payload["topic"].startswith("[IC] "))
        overwrites = create_payload["permission_overwrites"]
        everyone_ow = _find_overwrite(overwrites, "100", 0)
        bot_ow = _find_overwrite(overwrites, "700", 1)
        creator_ow = _find_overwrite(overwrites, "444", 1)
        self.assertIsNotNone(everyone_ow)
        self.assertEqual(int(everyone_ow["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertIsNotNone(bot_ow)
        self.assertEqual(int(bot_ow["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        self.assertIsNotNone(creator_ow)
        self.assertEqual(int(creator_ow["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(owners["802"], "444")

        final_payload = json.loads(opener.requests[6].data.decode("utf-8"))
        self.assertIn("<#802>", final_payload["content"])
        self.assertIn("restringido", final_payload["content"])
        self.assertIn("Se selló", final_payload["content"])

    def test_create_missing_name_replies_immediately_ephemeral(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(),
            _interaction("create", []),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 1)
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
        self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)

    def test_create_api_error_redacts_secrets_and_omits_traceback(self):
        error = make_http_error(
            "https://discord.com/api/v10/guilds/100/channels",
            403,
            "Forbidden",
            body=json.dumps(
                {"message": f"Missing Permissions for {TOKEN} and {INTERACTION_TOKEN}", "code": 50013}
            ).encode("utf-8"),
        )
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer callback
                FakeResponse({"id": "700"}),  # GET /users/@me
                error,  # POST channel fails
                FakeResponse({"content": "err"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(),
            _interaction("create", [{"name": "name", "value": "blocked-room"}]),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        final_payload = json.loads(opener.requests[3].data.decode("utf-8"))
        content = final_payload["content"]
        self.assertNotIn(TOKEN, content)
        self.assertNotIn(INTERACTION_TOKEN, content)
        self.assertNotIn("Traceback", content)
        self.assertIn("403", content)

    def test_invite_by_owner_grants_explicit_bits_and_preserves_bot_overwrite(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer callback
                FakeResponse(
                    {
                        "id": "802",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Private plot",
                        "permission_overwrites": [
                            {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                            {"id": "700", "type": 1, "allow": str(BOT_OVERWRITE_ALLOW), "deny": "0"},
                        ],
                    }
                ),  # GET /channels/802 (validation)
                FakeResponse(
                    {
                        "id": "802",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Private plot",
                        "permission_overwrites": [
                            {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                            {"id": "700", "type": 1, "allow": str(BOT_OVERWRITE_ALLOW), "deny": "0"},
                        ],
                    }
                ),  # GET /channels/802 (grant_access)
                FakeResponse({"id": "700"}),  # GET /users/@me
                FakeResponse({"id": "802"}),  # PATCH /channels/802
                FakeResponse({"content": "ok"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        owners = {"802": "444"}
        handle_interaction(
            client,
            _interaction_manifest(),
            _interaction(
                "invite",
                [{"name": "user", "value": "555"}],
                channel_id="802",
                user_id="444",
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            room_owners=owners,
        )
        patch_payload = json.loads(opener.requests[4].data.decode("utf-8"))
        overwrites = patch_payload["permission_overwrites"]
        invited_ow = _find_overwrite(overwrites, "555", 1)
        bot_ow = _find_overwrite(overwrites, "700", 1)
        self.assertIsNotNone(invited_ow)
        expected = VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY
        self.assertEqual(INVITE_OVERWRITE_ALLOW, expected)
        self.assertEqual(int(invited_ow["allow"]) & expected, expected)
        self.assertIsNotNone(bot_ow)
        self.assertEqual(int(bot_ow["allow"]) & BOT_OVERWRITE_ALLOW, BOT_OVERWRITE_ALLOW)
        final_payload = json.loads(opener.requests[5].data.decode("utf-8"))
        self.assertIn("<@555>", final_payload["content"])
        self.assertIn("<#802>", final_payload["content"])
        self.assertIn("The Veil", final_payload["content"])

    def test_invite_authorized_by_manage_channels_operator(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer
                FakeResponse(
                    {
                        "id": "802",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Plot",
                        "permission_overwrites": [],
                    }
                ),
                FakeResponse(
                    {
                        "id": "802",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Plot",
                        "permission_overwrites": [],
                    }
                ),
                FakeResponse({"id": "700"}),
                FakeResponse({"id": "802"}),
                FakeResponse({"content": "ok"}),
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(owner_id="999"),
            _interaction(
                "invite",
                [{"name": "user", "value": "555"}, {"name": "channel", "value": "802"}],
                user_id="321",
                permissions=str(MANAGE_CHANNELS),
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            room_owners={},
        )
        patch_payload = json.loads(opener.requests[4].data.decode("utf-8"))
        self.assertIsNotNone(_find_overwrite(patch_payload["permission_overwrites"], "700", 1))
        self.assertIsNotNone(_find_overwrite(patch_payload["permission_overwrites"], "555", 1))

    def test_invite_denied_without_owner_or_operator_role(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(owner_id="999"),
            _interaction(
                "invite",
                [{"name": "user", "value": "555"}],
                channel_id="802",
                user_id="123",
                permissions="0",
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            room_owners={"802": "444"},
        )
        self.assertEqual(len(opener.requests), 1)
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
        self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)

    def test_invite_rejects_ooc_channel(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer
                FakeResponse(
                    {
                        "id": "803",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[OOC] General chat",
                        "permission_overwrites": [],
                    }
                ),
                FakeResponse({"content": "err"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(owner_id="444"),
            _interaction(
                "invite",
                [{"name": "user", "value": "555"}],
                channel_id="803",
                user_id="444",
            ),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 3)
        final_payload = json.loads(opener.requests[2].data.decode("utf-8"))
        self.assertIn("803", final_payload["content"])
        self.assertIn("[IC]", final_payload["content"])

    def test_unknown_command_replies_ephemeral(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(),
            _interaction("mystery"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 1)
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
        self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)
        self.assertIn("mystery", payload["data"]["content"])

    def test_disabled_commands_reply_ephemeral_without_mutating_state(self):
        for cmd, allowed, expected_locale, expected_word in (
            ("create", (), "en", "disabled"),
            ("invite", (), "es", "deshabilitado"),
            ("invite", ("create",), "en", "disabled"),
        ):
            with self.subTest(cmd=cmd, allowed=allowed, locale=expected_locale):
                opener = FakeUrlopen([FakeResponse(b"")])
                client = DiscordClient(TOKEN, urlopen=opener)
                owners = {}
                handle_interaction(
                    client,
                    _interaction_manifest(locale=expected_locale, enabled_commands=allowed),
                    _interaction(cmd, [{"name": "name", "value": "room"}]),
                    credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
                    room_owners=owners,
                )
                self.assertEqual(len(opener.requests), 1)
                self.assertEqual(owners, {})
                payload = json.loads(opener.requests[0].data.decode("utf-8"))
                self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
                self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)
                self.assertIn(cmd, payload["data"]["content"])
                self.assertIn(expected_word, payload["data"]["content"])

    def test_missing_enabled_commands_attribute_fails_closed(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        manifest_without_attr = SimpleNamespace(
            locale="en", guild_id="100", client_id="200", owner_id="900", raw={}
        )
        handle_interaction(
            client,
            manifest_without_attr,
            _interaction("create", [{"name": "name", "value": "room"}]),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 1)
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
        self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)
        self.assertIn("disabled", payload["data"]["content"])

    def test_gateway_dispatches_create_and_invite_end_to_end(self):
        opener = FakeUrlopen(
            [
                # GET /gateway/bot
                FakeResponse(
                    {
                        "url": "wss://gateway.discord.gg",
                        "session_start_limit": {"remaining": 100},
                    }
                ),
                # /create
                FakeResponse(b""),
                FakeResponse({"id": "700"}),
                FakeResponse({"id": "810", "name": "night-court"}),
                FakeResponse([]),
                FakeResponse({"id": "910"}),
                FakeResponse(b""),
                FakeResponse({"content": "created"}),
                # /invite
                FakeResponse(b""),
                FakeResponse(
                    {
                        "id": "810",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Private plot",
                        "permission_overwrites": [
                            {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                            {"id": "700", "type": 1, "allow": str(BOT_OVERWRITE_ALLOW), "deny": "0"},
                        ],
                    }
                ),
                FakeResponse(
                    {
                        "id": "810",
                        "guild_id": "100",
                        "type": 0,
                        "topic": "[IC] Private plot",
                        "permission_overwrites": [
                            {"id": "100", "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)},
                            {"id": "700", "type": 1, "allow": str(BOT_OVERWRITE_ALLOW), "deny": "0"},
                        ],
                    }
                ),
                FakeResponse({"id": "700"}),
                FakeResponse({"id": "810"}),
                FakeResponse({"content": "invited"}),
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        frames = [
            {"op": 10, "d": {"heartbeat_interval": 60000}},
            {
                "op": 0,
                "s": 1,
                "t": "READY",
                "d": {"session_id": "sess-1", "resume_gateway_url": "wss://resume.discord.gg"},
            },
            {
                "op": 0,
                "s": 2,
                "t": "INTERACTION_CREATE",
                "d": _interaction(
                    "create",
                    [
                        {"name": "name", "value": "night-court"},
                        {"name": "template", "value": "plot"},
                    ],
                    interaction_id="int-create",
                    user_id="444",
                ),
            },
            {
                "op": 0,
                "s": 3,
                "t": "INTERACTION_CREATE",
                "d": _interaction(
                    "invite",
                    [{"name": "user", "value": "555"}],
                    interaction_id="int-invite",
                    channel_id="810",
                    user_id="444",
                ),
            },
        ]

        async def _run():
            # FakeUrlopen consumes ordered outcomes; serialize to_thread handlers.
            asyncio.get_running_loop().set_default_executor(
                ThreadPoolExecutor(max_workers=1)
            )
            gateway_ref = {}
            transport = FakeGatewayTransport(frames, on_stop=lambda: gateway_ref["gw"].stop())
            gateway = GatewayClient(
                client,
                TOKEN,
                transport=transport,
                sleep=lambda _: asyncio.sleep(0),
                drain_timeout=2.0,
            )
            gateway_ref["gw"] = gateway
            owners = register_slash_command_handlers(
                gateway,
                client,
                _interaction_manifest(raw={"category_id": "333"}),
                credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
            )
            await gateway.run()
            return gateway, owners

        gateway, owners = asyncio.run(_run())
        self.assertEqual(list(gateway.handler_errors), [])
        self.assertEqual(owners["810"], "444")
        self.assertEqual(len(opener.requests), 14)


def _profile_interaction(message_id, **kwargs):
    options = [{"name": "claim", "type": SUB_COMMAND, "options": []}]
    if message_id is not None:
        options[0]["options"].append(
            {"name": "message_id", "type": STRING, "value": message_id}
        )
    return _interaction("profile", options, **kwargs)


class ProfileClaimInteractionTests(unittest.TestCase):
    def test_profile_claim_single_block_replies_ephemerally_with_cleaned_content(self):
        opener = FakeUrlopen(
            [
                FakeResponse(b""),  # defer callback
                FakeResponse(
                    [
                        {
                            "id": "600",
                            "guild_id": "100",
                            "type": 15,
                            "name": "character-profiles",
                        }
                    ]
                ),  # GET /guilds/100/channels
                FakeResponse(
                    {
                        "id": "700",
                        "guild_id": "100",
                        "type": 11,
                        "parent_id": "600",
                    }
                ),  # GET /channels/700
                FakeResponse(
                    [
                        {
                            "id": "700",
                            "content": (
                                "[2024-01-01T10:00:00+00:00] Alicia (@alice):\n"
                                "Hola 😀\n"
                                "[attachment] portrait.png: https://cdn.example/portrait.png"
                            ),
                        }
                    ]
                ),  # GET /channels/700/messages
                FakeResponse({"content": "ok"}),  # PATCH @original
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(enabled_commands=("profile",)),
            _profile_interaction("700"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 5)
        defer_payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertEqual(
            defer_payload,
            {
                "type": DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE,
                "data": {"flags": EPHEMERAL_FLAG},
            },
        )
        final_payload = json.loads(opener.requests[4].data.decode("utf-8"))
        self.assertEqual(
            final_payload,
            {
                "content": (
                    "Hola 😀\n"
                    "[attachment] portrait.png: https://cdn.example/portrait.png"
                )
            },
        )

    def test_profile_claim_multi_block_uses_ephemeral_followups(self):
        cleaned = "\n".join(["Perfil 😀 https://example.com/a"] * 80)
        chunks = split_content_blocks(cleaned)
        self.assertGreater(len(chunks), 1)
        outcomes = [
            FakeResponse(b""),
            FakeResponse(
                [
                    {
                        "id": "600",
                        "guild_id": "100",
                        "type": 15,
                        "name": "character-profiles",
                    }
                ]
            ),
            FakeResponse(
                {
                    "id": "700",
                    "guild_id": "100",
                    "type": 11,
                    "parent_id": "600",
                }
            ),
            FakeResponse(
                [
                    {
                        "id": "700",
                        "content": (
                            "[2024-01-01T10:00:00+00:00] Alice:\n" + cleaned
                        ),
                    }
                ]
            ),
            FakeResponse({"content": "ok"}),
        ]
        outcomes.extend(
            FakeResponse({"id": f"followup-{index}"})
            for index in range(1, len(chunks))
        )
        opener = FakeUrlopen(outcomes)
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(enabled_commands=("profile",)),
            _profile_interaction("700"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 4 + len(chunks))
        patch_payload = json.loads(opener.requests[4].data.decode("utf-8"))
        self.assertEqual(patch_payload, {"content": chunks[0]})
        received = [patch_payload["content"]]
        for index, request in enumerate(opener.requests[5:], start=1):
            payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(payload["flags"], EPHEMERAL_FLAG)
            self.assertLessEqual(len(payload["content"]), 2000)
            received.append(payload["content"])
            self.assertEqual(
                request.full_url,
                f"https://discord.com/api/v10/webhooks/200/{INTERACTION_TOKEN}",
            )
        self.assertEqual("".join(received), cleaned)
        self.assertEqual(received, chunks)

    def test_profile_claim_invalid_or_missing_message_id_replies_immediately(self):
        cases = (
            (_profile_interaction("not-a-snowflake"), "Invalid message_id"),
            (_profile_interaction(None), "message_id"),
        )
        for interaction, expected in cases:
            with self.subTest(expected=expected):
                opener = FakeUrlopen([FakeResponse(b"")])
                client = DiscordClient(TOKEN, urlopen=opener)
                handle_interaction(
                    client,
                    _interaction_manifest(enabled_commands=("profile",)),
                    interaction,
                    credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
                )
                self.assertEqual(len(opener.requests), 1)
                payload = json.loads(opener.requests[0].data.decode("utf-8"))
                self.assertEqual(payload["type"], CHANNEL_MESSAGE_WITH_SOURCE)
                self.assertEqual(payload["data"]["flags"], EPHEMERAL_FLAG)
                self.assertIn(expected, payload["data"]["content"])

    def test_profile_claim_forum_not_found_and_outside_forum_errors(self):
        forum = {
            "id": "600",
            "guild_id": "100",
            "type": 15,
            "name": "character-profiles",
        }
        scenarios = (
            (
                [FakeResponse(b""), FakeResponse([]), FakeResponse({"content": "err"})],
                3,
                "character-profiles",
            ),
            (
                [
                    FakeResponse(b""),
                    FakeResponse([forum]),
                    FakeResponse(
                        {
                            "id": "700",
                            "guild_id": "100",
                            "type": 11,
                            "parent_id": "999",
                        }
                    ),
                    FakeResponse({"content": "err"}),
                ],
                4,
                "character-profiles",
            ),
        )
        for outcomes, expected_requests, expected_text in scenarios:
            with self.subTest(expected_requests=expected_requests):
                opener = FakeUrlopen(outcomes)
                client = DiscordClient(TOKEN, urlopen=opener)
                handle_interaction(
                    client,
                    _interaction_manifest(enabled_commands=("profile",)),
                    _profile_interaction("700"),
                    credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
                )
                self.assertEqual(len(opener.requests), expected_requests)
                final_payload = json.loads(
                    opener.requests[-1].data.decode("utf-8")
                )
                self.assertIn(expected_text, final_payload["content"])

    def test_profile_claim_not_found_and_access_denied_errors(self):
        forum = {
            "id": "600",
            "guild_id": "100",
            "type": 15,
            "name": "character-profiles",
        }
        not_found = make_http_error(
            "https://discord.com/api/v10/channels/700",
            404,
            "Not Found",
            body=json.dumps({"message": "Unknown Channel"}).encode("utf-8"),
        )
        opener = FakeUrlopen(
            [
                FakeResponse(b""),
                FakeResponse([forum]),
                not_found,
                FakeResponse({"threads": []}),
                FakeResponse({"threads": [], "has_more": False}),
                FakeResponse({"content": "err"}),
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(enabled_commands=("profile",)),
            _profile_interaction("700"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 6)
        final_payload = json.loads(opener.requests[-1].data.decode("utf-8"))
        self.assertIn("700", final_payload["content"])
        self.assertIn("character-profiles", final_payload["content"])

        forbidden = make_http_error(
            "https://discord.com/api/v10/channels/700",
            403,
            "Forbidden",
            body=json.dumps(
                {
                    "message": (
                        f"Missing Access for {TOKEN} and {INTERACTION_TOKEN}"
                    ),
                    "code": 50001,
                }
            ).encode("utf-8"),
        )
        opener = FakeUrlopen(
            [
                FakeResponse(b""),
                FakeResponse([forum]),
                forbidden,
                FakeResponse({"content": "err"}),
            ]
        )
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(enabled_commands=("profile",)),
            _profile_interaction("700"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 4)
        final_payload = json.loads(opener.requests[-1].data.decode("utf-8"))
        self.assertIn("permissions", final_payload["content"])
        self.assertNotIn(TOKEN, final_payload["content"])
        self.assertNotIn(INTERACTION_TOKEN, final_payload["content"])

    def test_profile_command_respects_enabled_commands_fail_closed(self):
        opener = FakeUrlopen([FakeResponse(b"")])
        client = DiscordClient(TOKEN, urlopen=opener)
        handle_interaction(
            client,
            _interaction_manifest(enabled_commands=("create",)),
            _profile_interaction("700"),
            credentials=SimpleNamespace(bot_token=TOKEN, client_id="200"),
        )
        self.assertEqual(len(opener.requests), 1)
        payload = json.loads(opener.requests[0].data.decode("utf-8"))
        self.assertIn("disabled", payload["data"]["content"])


if __name__ == "__main__":
    unittest.main()
