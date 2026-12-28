import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thevoid.cli import main

from thevoid.channel_core import PINNED_NOTICES, _is_taxonomy_notice
from thevoid.channels import (
    ChannelError,
    IC_TEMPLATES,
    CREATE_PRIVATE_THREADS,
    CREATE_PUBLIC_THREADS,
    READ_ONLY_DENY,
    apply_mark_to_topic,
    copy_channel_messages,
    create_managed_channel,
    delete_managed_channel,
    list_ic_templates,
    mark_managed_channel,
    move_managed_channel,
    notice_text,
    parse_topic_mark,
    rename_managed_channel,
    resolve_ic_template,
    set_channel_read_only,
)
from thevoid.config import Manifest
from thevoid.permissions import (
    BOT_OVERWRITE_ALLOW as EXPECTED_BOT_ALLOW,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    VIEW_CHANNEL,
)


def make_manifest(locale="en", guild_id="guild1", ranks=None):
    return Manifest(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        client_id="app1",
        owner_id="owner",
        locale=locale,
        mirror_visibility="public",
        mirror_path=Path("/tmp/rp-mirror--srv"),
        ranks=ranks or {},
    )


def overwrite_for(overwrites, target_id, target_type):
    for overwrite in overwrites:
        if str(overwrite["id"]) == str(target_id) and int(overwrite["type"]) == target_type:
            return overwrite
    return None


class FakeChannelClient:
    def __init__(self):
        self.created = []
        self.messages = []
        self.pinned = []
        self.unpinned = []
        self.pinned_messages = {}
        self.messages_by_id = {}
        self.modified = []
        self.channel = {
            "id": "chan1",
            "guild_id": "guild1",
            "type": 0,
            "name": "roleplay",
            "topic": None,
            "permission_overwrites": [],
        }

    def get_current_user(self):
        return {"id": "bot1", "username": "theVoidBot"}

    def create_channel(self, guild_id, payload):
        self.created.append((guild_id, payload))
        return {
            "id": "chan1",
            "name": payload["name"],
            "type": payload.get("type"),
            "topic": payload.get("topic"),
            "permission_overwrites": payload.get("permission_overwrites", []),
        }

    def create_message(self, channel_id, content):
        self.messages.append((channel_id, content))
        message_id = f"msg{len(self.messages)}"
        self.messages_by_id[message_id] = {
            "id": message_id,
            "channel_id": channel_id,
            "content": content,
            "author": {"id": "bot1", "username": "theVoidBot"},
        }
        return {"id": message_id}

    def pin_message(self, channel_id, message_id):
        self.pinned.append((channel_id, message_id))
        message = self.messages_by_id.get(message_id)
        if message is None:
            message = {
                "id": message_id,
                "channel_id": channel_id,
                "content": "",
                "author": {"id": "bot1", "username": "theVoidBot"},
            }
        pinned = self.pinned_messages.setdefault(channel_id, [])
        if all(str(item.get("id")) != str(message_id) for item in pinned):
            pinned.append(dict(message))

    def unpin_message(self, channel_id, message_id):
        self.unpinned.append((channel_id, message_id))
        self.pinned_messages[channel_id] = [
            item
            for item in self.pinned_messages.get(channel_id, [])
            if str(item.get("id")) != str(message_id)
        ]

    def get_pinned_messages(self, channel_id):
        return [dict(item) for item in self.pinned_messages.get(channel_id, [])]

    def get_channel(self, channel_id):
        return dict(self.channel)

    def modify_channel(self, channel_id, payload):
        self.modified.append((channel_id, payload))
        return {**self.channel, **payload, "id": channel_id}


class ChannelCreationTests(unittest.TestCase):
    def test_text_channel_gets_dual_mark_ic_en_and_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="en"),
            name="roleplay",
            mark="ic",
            topic="Sala de rol",
        )
        guild_id, payload = client.created[0]
        self.assertEqual(guild_id, "guild1")
        self.assertEqual(payload["type"], 0)
        self.assertEqual(payload["topic"], "[IC] Sala de rol")
        bot_overwrite = overwrite_for(payload["permission_overwrites"], "bot1", 1)
        self.assertIsNotNone(bot_overwrite)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        self.assertEqual(int(bot_overwrite["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(len(client.messages), 1)
        self.assertEqual(client.messages[0][0], "chan1")
        self.assertIn("[IC]", client.messages[0][1])
        self.assertIn("In-Character", client.messages[0][1])
        self.assertIn("The shadows watch", client.messages[0][1])
        self.assertEqual(client.pinned, [("chan1", "msg1")])

    def test_ooc_channel_uses_spanish_notice_for_es_locale(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="es"),
            name="coord",
            mark="ooc",
            topic="Coordinación",
        )
        _, payload = client.created[0]
        self.assertEqual(payload["topic"], "[OOC] Coordinación")
        notice = client.messages[0][1]
        self.assertIn("[OOC]", notice)
        self.assertIn("solo coordinación", notice)
        self.assertIn("Guardá silencio aquí", notice)
        self.assertNotIn("Coordination only", notice)

    def test_restricted_channel_denies_everyone_allows_users_and_bot(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(),
            name="private",
            mark="ic",
            restricted=True,
            allow_user_ids=["user1", "user2"],
        )
        _, payload = client.created[0]
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & VIEW_CHANNEL, 0)
        bot_overwrite = overwrite_for(overwrites, "bot1", 1)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        for user_id in ("user1", "user2"):
            user_overwrite = overwrite_for(overwrites, user_id, 1)
            self.assertIsNotNone(user_overwrite)
            self.assertEqual(int(user_overwrite["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
            self.assertEqual(int(user_overwrite["deny"]) & VIEW_CHANNEL, 0)

    def test_category_is_explicitly_marked_and_has_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(),
            name="historias",
            mark="ooc",
            channel_type="category",
            restricted=True,
        )
        _, payload = client.created[0]
        self.assertEqual(payload["type"], 4)
        self.assertEqual(payload["name"], "[OOC] historias")
        self.assertNotIn("topic", payload)
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "guild1", 0))
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])

    def test_category_with_parent_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "cannot have a parent"):
            create_managed_channel(
                client,
                make_manifest(),
                name="cat",
                mark="ic",
                channel_type="category",
                category_id="parent1",
            )

    def test_missing_guild_id_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "guild_id"):
            create_managed_channel(
                client,
                make_manifest(guild_id=None),
                name="roleplay",
                mark="ic",
            )

    def test_invalid_mark_or_locale_fails_loud(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "invalid mark"):
            create_managed_channel(client, make_manifest(), name="x", mark="neutral")
        self.assertEqual(client.created, [])
        with self.assertRaisesRegex(ChannelError, "unsupported locale"):
            notice_text("fr", "ic")

    def test_pinned_notices_omit_mirror_explanations(self):
        for locale, entries in PINNED_NOTICES.items():
            for mark, text in entries.items():
                self.assertNotIn("mirror", text.lower(), f"{locale}/{mark}")
                self.assertIn(f"[{mark.upper()}]", text, f"{locale}/{mark}")
                self.assertTrue(_is_taxonomy_notice(text), f"{locale}/{mark}")
        self.assertIn("In-Character", PINNED_NOTICES["en"]["ic"])
        self.assertIn("Out-Of-Character", PINNED_NOTICES["en"]["ooc"])
        self.assertIn("In-Character", PINNED_NOTICES["es"]["ic"])
        self.assertIn("Out-Of-Character", PINNED_NOTICES["es"]["ooc"])
        self.assertFalse(_is_taxonomy_notice("Unrelated pinned message"))


class ICChannelTemplateTests(unittest.TestCase):
    def test_catalog_exposes_canonical_keys_and_is_immutable(self):
        self.assertEqual(list_ic_templates(), ["scene", "tavern", "plot"])
        self.assertEqual(tuple(IC_TEMPLATES), ("scene", "tavern", "plot"))
        with self.assertRaises(TypeError):
            IC_TEMPLATES["scene"] = {}

    def test_resolve_templates_in_en_and_es(self):
        expected_context = {
            "en": {
                "scene": "Open roleplay scene in the penumbra",
                "tavern": "Tavern at the edge of the abyss",
                "plot": "Private plot in the shadows",
            },
            "es": {
                "scene": "Escena abierta de rol en la penumbra",
                "tavern": "Taberna al borde del abismo",
                "plot": "Trama privada entre las sombras",
            },
        }
        expected_restricted = {"scene": False, "tavern": False, "plot": True}
        for locale in ("en", "es"):
            for key in ("scene", "tavern", "plot"):
                with self.subTest(locale=locale, key=key):
                    result = resolve_ic_template(key, locale)
                    self.assertEqual(result["topic"], f"[IC] {expected_context[locale][key]}")
                    self.assertIn("[IC]", result["notice"])
                    self.assertIn("In-Character", result["notice"])
                    if locale == "en":
                        self.assertIn("use `[OOC]`", result["notice"])
                    else:
                        self.assertIn("usá `[OOC]`", result["notice"])
                    self.assertEqual(
                        result["default_restricted"], expected_restricted[key]
                    )

    def test_resolve_combines_custom_topic_after_template_context(self):
        result = resolve_ic_template("scene", "en", topic="  Sala de rol  ")
        self.assertEqual(
            result["topic"],
            "[IC] Open roleplay scene in the penumbra — Sala de rol",
        )
        self.assertEqual(result["topic"].count("[IC]"), 1)

    def test_custom_catalog_extends_without_mutating_global_catalog(self):
        custom_templates = {
            "duel": {
                "default_restricted": True,
                "topic": {"en": "Duel arena", "es": "Arena de duelo"},
                "guide": {"en": "Honor duel.", "es": "Duelo de honor."},
            }
        }
        result = resolve_ic_template("duel", "es", templates=custom_templates)
        self.assertEqual(result["topic"], "[IC] Arena de duelo")
        self.assertIn("Duelo de honor.", result["notice"])
        self.assertTrue(result["default_restricted"])
        self.assertNotIn("duel", list_ic_templates())
        self.assertNotIn("duel", IC_TEMPLATES)

    def test_resolve_rejects_unknown_empty_key_and_invalid_locale(self):
        with self.assertRaisesRegex(ChannelError, "unknown IC template"):
            resolve_ic_template("missing", "en")
        with self.assertRaisesRegex(ChannelError, "non-empty"):
            resolve_ic_template("", "en")
        with self.assertRaisesRegex(ChannelError, "non-empty"):
            resolve_ic_template("   ", "en")
        with self.assertRaisesRegex(ChannelError, "unsupported locale"):
            resolve_ic_template("scene", "fr")

    def test_resolve_rejects_topic_exceeding_discord_limit(self):
        with self.assertRaisesRegex(ChannelError, "1024"):
            resolve_ic_template("scene", "en", topic="x" * 1024)


class TemplateChannelCreationTests(unittest.TestCase):
    def test_scene_template_en_creates_dual_mark_and_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="en"),
            name="roleplay",
            mark="ic",
            template="scene",
            topic="Sala de rol",
        )
        _, payload = client.created[0]
        self.assertEqual(
            payload["topic"],
            "[IC] Open roleplay scene in the penumbra — Sala de rol",
        )
        bot_overwrite = overwrite_for(payload["permission_overwrites"], "bot1", 1)
        self.assertIsNotNone(bot_overwrite)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        self.assertIsNone(overwrite_for(payload["permission_overwrites"], "guild1", 0))
        self.assertEqual(len(client.messages), 1)
        self.assertIn("[IC]", client.messages[0][1])
        self.assertIn("In-Character", client.messages[0][1])
        self.assertIn("Open scene for shared roleplay", client.messages[0][1])
        self.assertEqual(client.pinned, [("chan1", "msg1")])

    def test_tavern_template_es_publishes_localized_pinned_notice(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="es"),
            name="mesa",
            mark="ic",
            template="tavern",
        )
        _, payload = client.created[0]
        self.assertEqual(payload["topic"], "[IC] Taberna al borde del abismo")
        notice = client.messages[0][1]
        self.assertIn("[IC]", notice)
        self.assertIn("mantené el roleplay en personaje", notice)
        self.assertIn("Las sombras observan", notice)
        self.assertIn("Punto de encuentro para escenas casuales", notice)
        self.assertNotIn("Open scene for shared roleplay", notice)
        self.assertEqual(client.pinned, [("chan1", "msg1")])

    def test_plot_template_defaults_to_restricted_and_keeps_bot_overwrite(self):
        client = FakeChannelClient()
        create_managed_channel(
            client,
            make_manifest(locale="en"),
            name="trama",
            mark="ic",
            template="plot",
        )
        _, payload = client.created[0]
        overwrites = payload["permission_overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & VIEW_CHANNEL, 0)
        bot_overwrite = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot_overwrite)
        self.assertEqual(int(bot_overwrite["allow"]), EXPECTED_BOT_ALLOW)
        self.assertEqual(payload["topic"], "[IC] Private plot in the shadows")
        self.assertEqual(len(client.messages), 1)
        self.assertEqual(client.pinned, [("chan1", "msg1")])

    def test_explicit_restricted_override_wins_over_template_default(self):
        public_client = FakeChannelClient()
        create_managed_channel(
            public_client,
            make_manifest(),
            name="trama-publica",
            mark="ic",
            template="plot",
            restricted=False,
        )
        _, public_payload = public_client.created[0]
        self.assertIsNone(
            overwrite_for(public_payload["permission_overwrites"], "guild1", 0)
        )
        self.assertIsNotNone(
            overwrite_for(public_payload["permission_overwrites"], "bot1", 1)
        )

        private_client = FakeChannelClient()
        create_managed_channel(
            private_client,
            make_manifest(),
            name="escena-privada",
            mark="ic",
            template="scene",
            restricted=True,
        )
        _, private_payload = private_client.created[0]
        everyone = overwrite_for(
            private_payload["permission_overwrites"], "guild1", 0
        )
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertIsNotNone(
            overwrite_for(private_payload["permission_overwrites"], "bot1", 1)
        )

    def test_create_with_custom_template_catalog(self):
        client = FakeChannelClient()
        custom_templates = {
            "duel": {
                "default_restricted": True,
                "topic": {"en": "Duel arena", "es": "Arena de duelo"},
                "guide": {"en": "Honor duel.", "es": "Duelo de honor."},
            }
        }
        create_managed_channel(
            client,
            make_manifest(locale="es"),
            name="duelo",
            mark="ic",
            template="duel",
            templates=custom_templates,
        )
        _, payload = client.created[0]
        self.assertEqual(payload["topic"], "[IC] Arena de duelo")
        self.assertIn("Duelo de honor.", client.messages[0][1])
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "guild1", 0))
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))

    def test_template_errors_fail_loud_without_api_calls(self):
        cases = [
            (
                {"mark": "ic", "template": "missing"},
                "unknown IC template",
            ),
            (
                {"mark": "ic", "template": ""},
                "non-empty",
            ),
            (
                {"mark": "ooc", "template": "scene"},
                "requires mark 'ic'",
            ),
            (
                {"mark": "ic", "template": "scene", "channel_type": "voice"},
                "requires channel_type 'text'",
            ),
            (
                {"mark": "ic", "template": "scene", "channel_type": "category"},
                "requires channel_type 'text'",
            ),
        ]
        for kwargs, pattern in cases:
            with self.subTest(kwargs=kwargs):
                client = FakeChannelClient()
                with self.assertRaisesRegex(ChannelError, pattern):
                    create_managed_channel(
                        client,
                        make_manifest(),
                        name="room",
                        **kwargs,
                    )
                self.assertEqual(client.created, [])
                self.assertEqual(client.messages, [])
                self.assertEqual(client.pinned, [])

    def test_template_rejects_unsupported_manifest_locale(self):
        client = FakeChannelClient()
        with self.assertRaisesRegex(ChannelError, "unsupported locale"):
            create_managed_channel(
                client,
                make_manifest(locale="fr"),
                name="room",
                mark="ic",
                template="scene",
            )
        self.assertEqual(client.created, [])
        self.assertEqual(client.messages, [])


class MarkUpdateTests(unittest.TestCase):
    def test_mark_existing_text_channel_preserves_overwrites_and_injects_bot(self):
        client = FakeChannelClient()
        client.channel["topic"] = "[OOC] old topic"
        client.channel["permission_overwrites"] = [
            {"id": "roleX", "type": 0, "allow": str(SEND_MESSAGES), "deny": "0"}
        ]
        mark_managed_channel(
            client,
            make_manifest(locale="en"),
            channel_id="chan1",
            mark="ic",
        )
        channel_id, payload = client.modified[0]
        self.assertEqual(channel_id, "chan1")
        self.assertEqual(payload["topic"], "[IC] old topic")
        overwrites = payload["permission_overwrites"]
        self.assertIsNotNone(overwrite_for(overwrites, "roleX", 0))
        self.assertIsNotNone(overwrite_for(overwrites, "bot1", 1))
        self.assertEqual(client.pinned, [("chan1", "msg1")])
        self.assertIn("[IC]", client.messages[0][1])

    def test_mark_category_updates_tagged_name_and_bot_overwrite(self):
        client = FakeChannelClient()
        client.channel["type"] = 4
        client.channel["name"] = "historias"
        mark_managed_channel(
            client,
            make_manifest(),
            channel_id="chan1",
            mark="ooc",
        )
        _, payload = client.modified[0]
        self.assertEqual(payload["name"], "[OOC] historias")
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))
        self.assertEqual(client.messages, [])

    def test_topic_mark_helpers(self):
        self.assertEqual(apply_mark_to_topic("ic", "[OOC] story"), "[IC] story")
        self.assertEqual(apply_mark_to_topic("ooc", "[OOC]"), "[OOC]")
        self.assertEqual(parse_topic_mark("[IC] hello"), "ic")
        self.assertEqual(parse_topic_mark("[OOC] hi"), "ooc")
        self.assertIsNone(parse_topic_mark("plain"))


class FakeLifecycleClient(FakeChannelClient):
    def __init__(self, channels=None, message_history=None):
        super().__init__()
        self.channels = {"chan1": self.channel}
        if channels:
            self.channels.update({key: dict(value) for key, value in channels.items()})
        self.message_history = {
            key: [dict(message) for message in value]
            for key, value in (message_history or {}).items()
        }
        self.deleted = []
        self._next_message_id = 10000

    def get_channel(self, channel_id):
        channel = self.channels.get(channel_id)
        if not isinstance(channel, dict):
            return {}
        return dict(channel)

    def get_guild_channels(self, guild_id):
        return [
            dict(channel)
            for channel in self.channels.values()
            if str(channel.get("guild_id")) == str(guild_id)
        ]

    def modify_channel(self, channel_id, payload):
        self.modified.append((channel_id, payload))
        updated = {**self.channels[channel_id], **payload, "id": channel_id}
        self.channels[channel_id].update(payload)
        return updated

    def create_message(self, channel_id, content):
        self.messages.append((channel_id, content))
        message_id = str(self._next_message_id)
        self._next_message_id += 1
        message = {
            "id": message_id,
            "channel_id": channel_id,
            "timestamp": "2024-01-01T00:00:00+00:00",
            "content": content,
            "author": {"id": "bot1", "username": "theVoidBot"},
            "attachments": [],
        }
        self.message_history.setdefault(channel_id, []).append(message)
        self.messages_by_id[message_id] = dict(message)
        return {"id": message_id}

    def get_messages(self, channel_id, *, after=None):
        items = list(self.message_history.get(channel_id, []))
        if after is not None:
            try:
                after_id = int(after)
            except ValueError:
                after_id = -1
            items = [item for item in items if int(str(item["id"])) > after_id]
        return sorted(items, key=lambda item: int(str(item["id"])), reverse=True)

    def delete_channel(self, channel_id):
        self.deleted.append(channel_id)
        self.channels.pop(channel_id, None)


class ChannelRenameMoveTests(unittest.TestCase):
    def test_rename_text_channel_changes_name_topic_category_and_position_preserving_overwrites(self):
        client = FakeLifecycleClient(
            channels={
                "cat1": {
                    "id": "cat1",
                    "guild_id": "guild1",
                    "type": 4,
                    "name": "[IC] stories",
                    "permission_overwrites": [],
                }
            }
        )
        client.channels["chan1"]["topic"] = "[OOC] old topic"
        client.channels["chan1"]["permission_overwrites"] = [
            {"id": "roleX", "type": 0, "allow": str(SEND_MESSAGES), "deny": "0"}
        ]
        result = rename_managed_channel(
            client,
            make_manifest(),
            channel_id="chan1",
            name="new-room",
            mark="ic",
            topic="fresh topic",
            category_id="cat1",
            position=3,
        )
        self.assertTrue(result["applied"])
        self.assertEqual(result["mark"], "ic")
        _, payload = client.modified[0]
        self.assertEqual(payload["name"], "new-room")
        self.assertEqual(payload["topic"], "[IC] fresh topic")
        self.assertEqual(payload["parent_id"], "cat1")
        self.assertEqual(payload["position"], 3)
        overwrites = payload["permission_overwrites"]
        self.assertIsNotNone(overwrite_for(overwrites, "roleX", 0))
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]), EXPECTED_BOT_ALLOW)

    def test_rename_text_channel_mark_change_publishes_localized_pinned_notice(self):
        cases = [
            ("[IC] old topic", "ooc", "[OOC] old topic", "solo coordinación"),
            ("[OOC] old topic", "ic", "[IC] old topic", "mantené el roleplay"),
        ]
        for initial_topic, mark, expected_topic, expected_notice in cases:
            with self.subTest(mark=mark):
                client = FakeLifecycleClient()
                client.channels["chan1"]["topic"] = initial_topic
                result = rename_managed_channel(
                    client,
                    make_manifest(locale="es"),
                    channel_id="chan1",
                    mark=mark,
                )
                self.assertTrue(result["applied"])
                self.assertTrue(result["changed"])
                self.assertTrue(result["pinned_notice_updated"])
                self.assertEqual(result["mark"], mark)
                self.assertEqual(client.modified[0][1]["topic"], expected_topic)
                self.assertEqual(len(client.messages), 1)
                self.assertEqual(client.messages[0][0], "chan1")
                self.assertIn(f"[{mark.upper()}]", client.messages[0][1])
                self.assertIn(expected_notice, client.messages[0][1])
                self.assertEqual(client.pinned, [("chan1", "10000")])

    def test_rename_mark_toggle_unpins_only_previous_bot_taxonomy_notice(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["topic"] = "[IC] old topic"
        previous_notice = {
            "id": "notice-ic",
            "channel_id": "chan1",
            "content": notice_text("es", "ic") + " Guide suffix",
            "author": {"id": "bot1", "username": "theVoidBot"},
        }
        human_lookalike = {
            "id": "human-pin",
            "channel_id": "chan1",
            "content": notice_text("es", "ooc"),
            "author": {"id": "user1", "username": "alice"},
        }
        bot_other_purpose = {
            "id": "bot-other",
            "channel_id": "chan1",
            "content": "Server rules and announcements",
            "author": {"id": "bot1", "username": "theVoidBot"},
        }
        client.pinned_messages["chan1"] = [
            dict(previous_notice),
            dict(human_lookalike),
            dict(bot_other_purpose),
        ]

        first = rename_managed_channel(
            client,
            make_manifest(locale="es"),
            channel_id="chan1",
            mark="ooc",
        )
        self.assertTrue(first["pinned_notice_updated"])
        self.assertEqual(client.unpinned, [("chan1", "notice-ic")])
        pinned_ids = [str(m["id"]) for m in client.get_pinned_messages("chan1")]
        self.assertEqual(set(pinned_ids), {"human-pin", "bot-other", "10000"})

        second = rename_managed_channel(
            client,
            make_manifest(locale="es"),
            channel_id="chan1",
            mark="ic",
        )
        self.assertTrue(second["pinned_notice_updated"])
        self.assertEqual(
            client.unpinned, [("chan1", "notice-ic"), ("chan1", "10000")]
        )
        pinned = client.get_pinned_messages("chan1")
        pinned_ids = [str(m["id"]) for m in pinned]
        self.assertEqual(set(pinned_ids), {"human-pin", "bot-other", "10001"})
        new_notice = next(m for m in pinned if str(m["id"]) == "10001")
        self.assertTrue(new_notice["content"].startswith(notice_text("es", "ic")))
        self.assertEqual(new_notice["author"]["id"], "bot1")

    def test_rename_without_mark_change_does_not_publish_pinned_notice(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["topic"] = "[IC] old topic"
        same_mark = rename_managed_channel(
            client,
            make_manifest(),
            channel_id="chan1",
            name="renamed",
            mark="ic",
        )
        self.assertTrue(same_mark["applied"])
        self.assertFalse(same_mark["pinned_notice_updated"])
        no_mark = rename_managed_channel(
            client,
            make_manifest(),
            channel_id="chan1",
            topic="fresh topic",
        )
        self.assertTrue(no_mark["applied"])
        self.assertFalse(no_mark["pinned_notice_updated"])
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])

    def test_rename_dry_run_mark_change_does_not_publish_or_pin(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["topic"] = "[IC] old topic"
        client.pinned_messages["chan1"] = [
            {
                "id": "notice-ic",
                "channel_id": "chan1",
                "content": notice_text("en", "ic"),
                "author": {"id": "bot1", "username": "theVoidBot"},
            }
        ]
        result = rename_managed_channel(
            client,
            make_manifest(locale="es"),
            channel_id="chan1",
            mark="ooc",
            dry_run=True,
        )
        self.assertTrue(result["changed"])
        self.assertFalse(result["applied"])
        self.assertFalse(result["pinned_notice_updated"])
        self.assertEqual(result["payload"]["topic"], "[OOC] old topic")
        self.assertEqual(client.modified, [])
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])
        self.assertEqual(client.unpinned, [])

    def test_rename_category_preserves_ic_mark_and_bot_overwrite(self):
        client = FakeLifecycleClient(
            channels={
                "cat1": {
                    "id": "cat1",
                    "guild_id": "guild1",
                    "type": 4,
                    "name": "[OOC] old",
                    "permission_overwrites": [
                        {"id": "roleX", "type": 0, "allow": str(VIEW_CHANNEL), "deny": "0"}
                    ],
                }
            }
        )
        result = rename_managed_channel(
            client,
            make_manifest(),
            channel_id="cat1",
            name="historias",
            mark="ic",
        )
        self.assertEqual(result["mark"], "ic")
        self.assertEqual(result["name"], "[IC] historias")
        self.assertFalse(result["pinned_notice_updated"])
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])
        _, payload = client.modified[0]
        self.assertEqual(payload["name"], "[IC] historias")
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "roleX", 0))
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))

    def test_move_channel_requires_category_or_position_and_dry_run_does_not_mutate(self):
        client = FakeLifecycleClient()
        with self.assertRaisesRegex(ChannelError, "category_id or position"):
            move_managed_channel(client, make_manifest(), channel_id="chan1")
        client.channels["chan1"]["topic"] = "[IC] room"
        preview = move_managed_channel(
            client, make_manifest(), channel_id="chan1", position=4, dry_run=True
        )
        self.assertTrue(preview["dry_run"])
        self.assertTrue(preview["changed"])
        self.assertFalse(preview["applied"])
        self.assertEqual(client.modified, [])

    def test_rename_without_detectable_mark_fails_loud(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["topic"] = "plain topic"
        with self.assertRaisesRegex(ChannelError, r"no detectable \[IC\]/\[OOC\] mark"):
            rename_managed_channel(
                client, make_manifest(), channel_id="chan1", name="renamed"
            )
        self.assertEqual(client.modified, [])

    def test_rename_and_move_forum_channel_preserves_topic_mark_and_skips_pinned_notice(self):
        client = FakeLifecycleClient(
            channels={
                "forum1": {
                    "id": "forum1",
                    "guild_id": "guild1",
                    "type": 15,
                    "name": "artwork",
                    "topic": "[IC] fan art and sketches",
                    "parent_id": "cat1",
                    "position": 1,
                    "permission_overwrites": [],
                },
                "cat2": {
                    "id": "cat2",
                    "guild_id": "guild1",
                    "type": 4,
                    "name": "[OOC] Archive",
                    "permission_overwrites": [],
                },
            }
        )
        preview = move_managed_channel(
            client,
            make_manifest(),
            channel_id="forum1",
            category_id="cat2",
            position=3,
            mark="ooc",
            dry_run=True,
        )
        self.assertTrue(preview["dry_run"])
        self.assertTrue(preview["changed"])
        self.assertFalse(preview["applied"])
        self.assertFalse(preview["pinned_notice_updated"])
        self.assertEqual(client.modified, [])

        result = rename_managed_channel(
            client,
            make_manifest(),
            channel_id="forum1",
            name="gallery",
            mark="ooc",
            category_id="cat2",
            position=3,
        )
        self.assertTrue(result["applied"])
        self.assertEqual(result["mark"], "ooc")
        self.assertEqual(result["name"], "gallery")
        self.assertFalse(result["pinned_notice_updated"])
        self.assertEqual(client.messages, [])
        self.assertEqual(client.pinned, [])
        self.assertEqual(client.unpinned, [])
        _, payload = client.modified[0]
        self.assertEqual(payload["name"], "gallery")
        self.assertEqual(payload["topic"], "[OOC] fan art and sketches")
        self.assertEqual(payload["parent_id"], "cat2")
        self.assertEqual(payload["position"], 3)
        self.assertIsNotNone(overwrite_for(payload["permission_overwrites"], "bot1", 1))

    def test_read_only_supports_forum_channel(self):
        client = FakeLifecycleClient(
            channels={
                "forum1": {
                    "id": "forum1",
                    "guild_id": "guild1",
                    "type": 15,
                    "name": "dwarven-puzzle-box",
                    "topic": "[IC] puzzle notes",
                    "permission_overwrites": [],
                }
            }
        )
        result = set_channel_read_only(
            client, make_manifest(), channel_id="forum1", read_only=True
        )
        self.assertTrue(result["applied"])
        self.assertTrue(result["changed"])
        self.assertIsNotNone(overwrite_for(result["overwrites"], "bot1", 1))
        everyone = overwrite_for(result["overwrites"], "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertTrue(int(everyone["deny"]) & SEND_MESSAGES)


class ReadOnlyModeTests(unittest.TestCase):
    def test_read_only_denies_send_and_threads_while_preserving_view_and_bot_access(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["permission_overwrites"] = [
            {
                "id": "guild1",
                "type": 0,
                "allow": str(SEND_MESSAGES),
                "deny": str(VIEW_CHANNEL),
            },
            {
                "id": "role1",
                "type": 0,
                "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                "deny": "0",
            },
            {
                "id": "role2",
                "type": 0,
                "allow": str(VIEW_CHANNEL | SEND_MESSAGES),
                "deny": "0",
            },
        ]
        manifest = make_manifest(ranks={"officer": "role1"})
        result = set_channel_read_only(
            client,
            manifest,
            channel_id="chan1",
            rank_keys=["officer"],
        )
        self.assertTrue(result["applied"])
        overwrites = result["overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        everyone_deny = int(everyone["deny"])
        self.assertEqual(everyone_deny & READ_ONLY_DENY, READ_ONLY_DENY)
        self.assertEqual(everyone_deny & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(everyone["allow"]) & SEND_MESSAGES, 0)
        for bit in (
            SEND_MESSAGES,
            SEND_MESSAGES_IN_THREADS,
            CREATE_PUBLIC_THREADS,
            CREATE_PRIVATE_THREADS,
        ):
            self.assertEqual(everyone_deny & bit, bit)
        role1 = overwrite_for(overwrites, "role1", 0)
        self.assertIsNotNone(role1)
        self.assertEqual(int(role1["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(role1["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        role2 = overwrite_for(overwrites, "role2", 0)
        self.assertIsNotNone(role2)
        self.assertEqual(int(role2["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        self.assertEqual(int(role2["allow"]) & SEND_MESSAGES, 0)
        self.assertEqual(int(role2["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & EXPECTED_BOT_ALLOW, EXPECTED_BOT_ALLOW)
        self.assertEqual(int(bot["deny"]) & SEND_MESSAGES, 0)
        self.assertEqual(client.modified[0][1]["permission_overwrites"], overwrites)

    def test_read_only_dry_run_reports_change_without_patching(self):
        client = FakeLifecycleClient()
        result = set_channel_read_only(
            client, make_manifest(), channel_id="chan1", dry_run=True
        )
        self.assertTrue(result["dry_run"])
        self.assertTrue(result["changed"])
        self.assertFalse(result["applied"])
        self.assertEqual(client.modified, [])

    def test_read_only_false_clears_read_only_denies_and_preserves_view_and_bot(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["permission_overwrites"] = [
            {
                "id": "guild1",
                "type": 0,
                "allow": "0",
                "deny": str(READ_ONLY_DENY | VIEW_CHANNEL),
            },
            {
                "id": "role1",
                "type": 0,
                "allow": str(VIEW_CHANNEL),
                "deny": str(READ_ONLY_DENY),
            },
        ]
        manifest = make_manifest(ranks={"officer": "role1"})
        result = set_channel_read_only(
            client,
            manifest,
            channel_id="chan1",
            read_only=False,
            rank_keys=["officer"],
        )
        self.assertTrue(result["applied"])
        overwrites = result["overwrites"]
        everyone = overwrite_for(overwrites, "guild1", 0)
        self.assertIsNotNone(everyone)
        self.assertEqual(int(everyone["deny"]) & READ_ONLY_DENY, 0)
        self.assertEqual(int(everyone["deny"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        role1 = overwrite_for(overwrites, "role1", 0)
        self.assertIsNotNone(role1)
        self.assertEqual(int(role1["deny"]) & READ_ONLY_DENY, 0)
        self.assertEqual(int(role1["allow"]) & VIEW_CHANNEL, VIEW_CHANNEL)
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & EXPECTED_BOT_ALLOW, EXPECTED_BOT_ALLOW)

    def test_read_only_false_removes_empty_read_only_overwrite(self):
        client = FakeLifecycleClient()
        client.channels["chan1"]["permission_overwrites"] = [
            {
                "id": "guild1",
                "type": 0,
                "allow": "0",
                "deny": str(READ_ONLY_DENY),
            }
        ]
        result = set_channel_read_only(
            client, make_manifest(), channel_id="chan1", read_only=False
        )
        overwrites = result["overwrites"]
        self.assertIsNone(overwrite_for(overwrites, "guild1", 0))
        bot = overwrite_for(overwrites, "bot1", 1)
        self.assertIsNotNone(bot)
        self.assertEqual(int(bot["allow"]) & EXPECTED_BOT_ALLOW, EXPECTED_BOT_ALLOW)


class CopyChannelMessagesTests(unittest.TestCase):
    def _history(self):
        return {
            "src1": [
                {
                    "id": "8",
                    "timestamp": "2024-01-01T10:05:00+00:00",
                    "content": "second https://example.com/ref",
                    "author": {"id": "u2", "username": "bob"},
                    "attachments": [],
                },
                {
                    "id": "10",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "first",
                    "author": {"id": "u1", "username": "alice", "global_name": "Alicia"},
                    "attachments": [],
                },
                {
                    "id": "11",
                    "timestamp": "2024-01-01T10:10:00+00:00",
                    "content": "z" * 2500,
                    "author": {"id": "u3", "username": "carol"},
                    "attachments": [
                        {
                            "filename": "map.png",
                            "url": "https://cdn.example/map.png",
                        }
                    ],
                },
            ]
        }

    def _client(self):
        channels = {
            "src1": {
                "id": "src1",
                "guild_id": "guild1",
                "type": 0,
                "name": "source",
                "topic": "[IC] source",
                "permission_overwrites": [],
            },
            "dst1": {
                "id": "dst1",
                "guild_id": "guild1",
                "type": 0,
                "name": "target",
                "topic": "[IC] target",
                "permission_overwrites": [],
            },
            "cat1": {
                "id": "cat1",
                "guild_id": "guild1",
                "type": 4,
                "name": "[IC] category",
                "permission_overwrites": [],
            },
        }
        return FakeLifecycleClient(channels=channels, message_history=self._history())

    def test_copy_orders_chronologically_splits_long_messages_and_preserves_metadata(self):
        client = self._client()
        result = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
        )
        self.assertEqual(result["source_messages"], 3)
        self.assertEqual(result["copied"], 3)
        self.assertEqual(result["skipped"], 0)
        target_payloads = [
            content for channel_id, content in client.messages if channel_id == "dst1"
        ]
        self.assertGreater(result["parts_created"], 3)
        for payload in target_payloads:
            self.assertLessEqual(len(payload), 2000)
        first_index = next(i for i, payload in enumerate(target_payloads) if "first" in payload)
        second_index = next(i for i, payload in enumerate(target_payloads) if "second" in payload)
        long_index = next(i for i, payload in enumerate(target_payloads) if "z" * 20 in payload)
        self.assertLess(first_index, second_index)
        self.assertLess(second_index, long_index)
        self.assertIn("Alicia (@alice)", target_payloads[first_index])
        self.assertIn("2024-01-01T10:00:00+00:00", target_payloads[first_index])
        self.assertIn("https://example.com/ref", target_payloads[second_index])
        long_parts = [payload for payload in target_payloads if "theVoid-copy src1:11" in payload]
        self.assertGreater(len(long_parts), 1)
        self.assertEqual(sum(payload.count("z") for payload in long_parts), 2500)
        combined_long = "\n".join(long_parts)
        self.assertIn("https://cdn.example/map.png", combined_long)
        self.assertIn("map.png", combined_long)
        self.assertIn("carol", combined_long)

    def test_copy_dry_run_and_basic_idempotency(self):
        client = self._client()
        preview = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
            dry_run=True,
        )
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["copied"], 0)
        self.assertEqual(preview["would_copy"], 3)
        self.assertEqual(preview["parts_created"], 0)
        self.assertEqual(len(preview["planned"]), 3)
        self.assertTrue(any(entry["part_count"] > 1 for entry in preview["planned"]))
        self.assertEqual(client.messages, [])

        first = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
        )
        self.assertEqual(first["copied"], 3)
        calls_after_first = len(client.messages)
        second = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
        )
        self.assertEqual(second["copied"], 0)
        self.assertEqual(second["skipped"], 3)
        self.assertEqual(len(client.messages), calls_after_first)

    def test_copy_preserves_embeds_with_and_without_url(self):
        channels = {
            "src1": {
                "id": "src1",
                "guild_id": "guild1",
                "type": 0,
                "name": "source",
                "topic": "[IC] source",
                "permission_overwrites": [],
            },
            "dst1": {
                "id": "dst1",
                "guild_id": "guild1",
                "type": 0,
                "name": "target",
                "topic": "[IC] target",
                "permission_overwrites": [],
            },
        }
        history = {
            "src1": [
                {
                    "id": "2",
                    "timestamp": "2024-01-01T10:05:00+00:00",
                    "content": "",
                    "author": {"username": "bob"},
                    "attachments": [],
                    "embeds": [
                        {
                            "title": "Plain embed",
                            "description": "Embed without a URL",
                            "footer": {"text": "Footer text"},
                            "fields": [
                                {"name": "Field", "value": "Value", "inline": True}
                            ],
                        }
                    ],
                },
                {
                    "id": "1",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "with embed",
                    "author": {"username": "alice"},
                    "attachments": [],
                    "embeds": [
                        {
                            "title": "Linked embed",
                            "description": "Embed description",
                            "url": "https://example.com/embed",
                            "provider": {
                                "name": "Provider",
                                "url": "https://provider.example",
                            },
                            "image": {"url": "https://img.example/image.png"},
                            "fields": [{"name": "F", "value": "V"}],
                        }
                    ],
                },
            ],
            "dst1": [],
        }
        client = FakeLifecycleClient(channels=channels, message_history=history)
        result = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
        )
        self.assertEqual(result["copied"], 2)
        payloads = [content for _, content in client.messages]
        combined = "\n".join(payloads)
        self.assertIn("[embed] Linked embed", combined)
        self.assertIn("[embed url] https://example.com/embed", combined)
        self.assertIn("[embed description] Embed description", combined)
        self.assertIn("[embed image] https://img.example/image.png", combined)
        self.assertIn("[embed provider] Provider (https://provider.example)", combined)
        self.assertIn("[embed] Plain embed", combined)
        self.assertIn("[embed description] Embed without a URL", combined)
        self.assertIn("[embed footer] Footer text", combined)
        self.assertIn("[embed field (inline)] Field: Value", combined)
        self.assertIn("[embed field] F: V", combined)

    def test_copy_blocks_ooc_to_ic_but_allows_ooc_to_ooc(self):
        channels = {
            "oocsrc": {
                "id": "oocsrc",
                "guild_id": "guild1",
                "type": 0,
                "name": "coord",
                "topic": "[OOC] coordination",
                "permission_overwrites": [],
            },
            "icsrc": {
                "id": "icsrc",
                "guild_id": "guild1",
                "type": 0,
                "name": "story",
                "topic": "[IC] story",
                "permission_overwrites": [],
            },
            "oocdst": {
                "id": "oocdst",
                "guild_id": "guild1",
                "type": 0,
                "name": "coord2",
                "topic": "[OOC] coordination 2",
                "permission_overwrites": [],
            },
        }
        message = {
            "id": "1",
            "timestamp": "2024-01-01T10:00:00+00:00",
            "content": "ooc note",
            "author": {"username": "alice"},
            "attachments": [],
        }
        client = FakeLifecycleClient(
            channels=channels,
            message_history={"oocsrc": [message], "icsrc": [], "oocdst": []},
        )
        with self.assertRaisesRegex(ChannelError, r"from \[OOC\].*to \[IC\].*ADR-0002"):
            copy_channel_messages(
                client,
                make_manifest(),
                source_channel_id="oocsrc",
                target_channel_id="icsrc",
            )
        self.assertEqual(client.messages, [])
        result = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="oocsrc",
            target_channel_id="oocdst",
        )
        self.assertEqual(result["copied"], 1)

    def test_copy_retry_after_partial_multipart_failure_copies_missing_parts_only(self):
        class FailingClient(FakeLifecycleClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.fail_after: int | None = 1
                self.create_calls = 0

            def create_message(self, channel_id, content):
                if self.fail_after is not None and self.create_calls >= self.fail_after:
                    raise ChannelError("simulated partial copy failure")
                self.create_calls += 1
                return super().create_message(channel_id, content)

        channels = {
            "src1": {
                "id": "src1",
                "guild_id": "guild1",
                "type": 0,
                "name": "source",
                "topic": "[IC] source",
                "permission_overwrites": [],
            },
            "dst1": {
                "id": "dst1",
                "guild_id": "guild1",
                "type": 0,
                "name": "target",
                "topic": "[IC] target",
                "permission_overwrites": [],
            },
        }
        history = {
            "src1": [
                {
                    "id": "1",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "w" * 4500,
                    "author": {"username": "alice"},
                    "attachments": [],
                }
            ],
            "dst1": [],
        }
        client = FailingClient(channels=channels, message_history=history)
        with self.assertRaisesRegex(ChannelError, "simulated partial copy failure"):
            copy_channel_messages(
                client,
                make_manifest(),
                source_channel_id="src1",
                target_channel_id="dst1",
            )
        created_before_retry = len(client.message_history["dst1"])
        self.assertEqual(created_before_retry, 1)

        client.fail_after = None
        retry = copy_channel_messages(
            client,
            make_manifest(),
            source_channel_id="src1",
            target_channel_id="dst1",
        )
        self.assertEqual(retry["copied"], 1)
        self.assertGreater(retry["parts_created"], 0)
        target_messages = client.message_history["dst1"]
        self.assertEqual(len(target_messages), created_before_retry + retry["parts_created"])
        markers = [
            message["content"].split("]", 1)[0] for message in target_messages
        ]
        self.assertEqual(len(markers), len(set(markers)))
        combined = "\n".join(message["content"] for message in target_messages)
        self.assertEqual(combined.count("w"), 4500)
        for message in target_messages:
            self.assertLessEqual(len(message["content"]), 2000)

    def test_copy_ooc_blocked_check_in_renamed_channel_fixture(self):
        # Guard: ensure the OOC->IC block still applies when no source history is fetched.
        channels = {
            "oocsrc": {
                "id": "oocsrc",
                "guild_id": "guild1",
                "type": 0,
                "name": "coord",
                "topic": "[OOC] coordination",
                "permission_overwrites": [],
            },
            "icdst": {
                "id": "icdst",
                "guild_id": "guild1",
                "type": 0,
                "name": "story",
                "topic": "[IC] story",
                "permission_overwrites": [],
            },
        }
        client = FakeLifecycleClient(
            channels=channels,
            message_history={"oocsrc": [], "icdst": []},
        )
        with self.assertRaisesRegex(ChannelError, "ADR-0002"):
            copy_channel_messages(
                client,
                make_manifest(),
                source_channel_id="oocsrc",
                target_channel_id="icdst",
                dry_run=True,
            )


class DeleteChannelTests(unittest.TestCase):
    def _client(self):
        return FakeLifecycleClient(
            channels={
                "chan1": {
                    "id": "chan1",
                    "guild_id": "guild1",
                    "type": 0,
                    "name": "room",
                    "permission_overwrites": [],
                },
                "cat1": {
                    "id": "cat1",
                    "guild_id": "guild1",
                    "type": 4,
                    "name": "[IC] category",
                    "permission_overwrites": [],
                },
                "child1": {
                    "id": "child1",
                    "guild_id": "guild1",
                    "type": 0,
                    "name": "child",
                    "parent_id": "cat1",
                    "permission_overwrites": [],
                },
            }
        )

    def test_delete_requires_confirm_or_dry_run(self):
        client = self._client()
        with self.assertRaisesRegex(ChannelError, "--confirm.*--dry-run"):
            delete_managed_channel(client, make_manifest(), channel_id="chan1")
        self.assertEqual(client.deleted, [])

    def test_delete_dry_run_then_confirm(self):
        client = self._client()
        preview = delete_managed_channel(
            client, make_manifest(), channel_id="chan1", dry_run=True
        )
        self.assertTrue(preview["would_delete"])
        self.assertFalse(preview["deleted"])
        self.assertEqual(client.deleted, [])

        result = delete_managed_channel(
            client, make_manifest(), channel_id="chan1", confirm=True
        )
        self.assertTrue(result["deleted"])
        self.assertEqual(client.deleted, ["chan1"])

    def test_delete_rejects_category_with_children_and_incoherent_dependencies(self):
        client = self._client()
        with self.assertRaisesRegex(ChannelError, "child channels.*child1"):
            delete_managed_channel(
                client, make_manifest(), channel_id="cat1", confirm=True
            )
        client.channels["broken"] = {
            "id": "broken",
            "guild_id": "guild1",
            "type": 0,
            "name": "broken",
            "parent_id": "missing-cat",
            "permission_overwrites": [],
        }
        with self.assertRaisesRegex(ChannelError, "references parent category"):
            delete_managed_channel(
                client, make_manifest(), channel_id="broken", confirm=True
            )
        client.channels["bad-overwrite"] = {
            "id": "bad-overwrite",
            "guild_id": "guild1",
            "type": 0,
            "name": "bad",
            "permission_overwrites": [{"type": 0, "allow": "0", "deny": "0"}],
        }
        with self.assertRaisesRegex(ChannelError, "malformed permission overwrite"):
            delete_managed_channel(
                client, make_manifest(), channel_id="bad-overwrite", confirm=True
            )
        wrong_guild = FakeLifecycleClient(
            channels={
                "other": {
                    "id": "other",
                    "guild_id": "guild2",
                    "type": 0,
                    "name": "other",
                    "permission_overwrites": [],
                }
            }
        )
        with self.assertRaisesRegex(ChannelError, "belongs to guild guild2"):
            delete_managed_channel(
                wrong_guild, make_manifest(), channel_id="other", confirm=True
            )
        self.assertEqual(client.deleted, [])


class ChannelLifecycleCliTests(unittest.TestCase):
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

    def write_manifest(self, ranks=None):
        path = self.project / ".thevoid.json"
        path.write_text(
            json.dumps(
                {
                    "slug": "srv",
                    "guild_id": "guild1",
                    "client_id": "app1",
                    "owner_id": "owner",
                    "locale": "en",
                    "ranks": ranks or {},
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

    def make_client(self):
        channels = {
            "chan1": {
                "id": "chan1",
                "guild_id": "guild1",
                "type": 0,
                "name": "room",
                "topic": "[IC] room",
                "permission_overwrites": [],
            },
            "cat1": {
                "id": "cat1",
                "guild_id": "guild1",
                "type": 4,
                "name": "[IC] category",
                "permission_overwrites": [],
            },
            "src1": {
                "id": "src1",
                "guild_id": "guild1",
                "type": 0,
                "name": "source",
                "topic": "[IC] source",
                "permission_overwrites": [],
            },
            "dst1": {
                "id": "dst1",
                "guild_id": "guild1",
                "type": 0,
                "name": "target",
                "topic": "[IC] target",
                "permission_overwrites": [],
            },
            "coord1": {
                "id": "coord1",
                "guild_id": "guild1",
                "type": 0,
                "name": "coord",
                "topic": "[OOC] coordination",
                "permission_overwrites": [],
            },
        }
        history = {
            "src1": [
                {
                    "id": "1",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "hello from source",
                    "author": {"username": "alice"},
                    "attachments": [],
                }
            ],
            "dst1": [],
            "coord1": [
                {
                    "id": "1",
                    "timestamp": "2024-01-01T10:00:00+00:00",
                    "content": "private ooc note",
                    "author": {"username": "bob"},
                    "attachments": [],
                }
            ],
        }
        return FakeLifecycleClient(channels=channels, message_history=history)

    def run_cli(self, argv, fake_client):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("thevoid.cli.DiscordClient", return_value=fake_client):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_channel_rename_cli_json_dry_run_and_fail_loud(self):
        self.write_manifest()
        self.write_env()
        fake = self.make_client()
        code, out, err = self.run_cli(
            [
                "channel",
                "rename",
                "--channel",
                "chan1",
                "--name",
                "renamed",
                "--mark",
                "ooc",
                "--topic",
                "new topic",
                "--category",
                "cat1",
                "--position",
                "2",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["changed"])
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["mark"], "ooc")
        self.assertEqual(payload["payload"]["name"], "renamed")
        self.assertEqual(payload["payload"]["topic"], "[OOC] new topic")
        self.assertEqual(payload["payload"]["parent_id"], "cat1")
        self.assertEqual(payload["payload"]["position"], 2)
        self.assertIsNotNone(overwrite_for(payload["overwrites"], "bot1", 1))
        self.assertEqual(fake.modified, [])
        self.assertNotIn("very-secret-token", out)

        code, _, err = self.run_cli(["channel", "rename", "--channel", "chan1"], fake)
        self.assertEqual(code, 1)
        self.assertIn("rename requires at least one", err)
        self.assertEqual(fake.modified, [])

    def test_channel_move_cli_json_dry_run_mark_and_fail_loud(self):
        self.write_manifest()
        self.write_env()
        fake = self.make_client()
        code, out, err = self.run_cli(
            [
                "channel",
                "move",
                "--channel",
                "chan1",
                "--category",
                "cat1",
                "--position",
                "3",
                "--mark",
                "ooc",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["mark"], "ooc")
        self.assertEqual(payload["payload"]["parent_id"], "cat1")
        self.assertEqual(payload["payload"]["position"], 3)
        self.assertEqual(fake.modified, [])

        code, _, err = self.run_cli(["channel", "move", "--channel", "chan1"], fake)
        self.assertEqual(code, 1)
        self.assertIn("category_id or position", err)
        self.assertEqual(fake.modified, [])

    def test_channel_read_only_cli_json_dry_run_rank_and_fail_loud(self):
        self.write_manifest({"officer": "501"})
        self.write_env()
        fake = self.make_client()
        code, out, err = self.run_cli(
            [
                "channel",
                "read-only",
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
        self.assertEqual(payload["ranks"], ["officer"])
        channel_result = payload["channels"][0]
        self.assertTrue(channel_result["changed"])
        self.assertFalse(channel_result["applied"])
        self.assertEqual(channel_result["rank_role_ids"], ["501"])
        everyone = overwrite_for(channel_result["overwrites"], "guild1", 0)
        self.assertEqual(int(everyone["deny"]) & READ_ONLY_DENY, READ_ONLY_DENY)
        bot = overwrite_for(channel_result["overwrites"], "bot1", 1)
        self.assertEqual(int(bot["allow"]) & EXPECTED_BOT_ALLOW, EXPECTED_BOT_ALLOW)
        self.assertEqual(fake.modified, [])

        code, out, err = self.run_cli(
            ["channel", "read-only", "--channel", "chan1", "--rank", "officer", "--json"],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["channels"][0]["applied"])
        self.assertEqual(len(fake.modified), 1)

        code, _, err = self.run_cli(
            ["channel", "read-only", "--channel", "chan1", "--rank", "ghost", "--json"],
            fake,
        )
        self.assertEqual(code, 1)
        self.assertIn("unknown rank", err)

    def test_channel_copy_cli_json_dry_run_and_fail_loud(self):
        self.write_manifest()
        self.write_env()
        fake = self.make_client()
        code, out, err = self.run_cli(
            [
                "channel",
                "copy",
                "--source",
                "src1",
                "--target",
                "dst1",
                "--dry-run",
                "--json",
            ],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["copied"], 0)
        self.assertEqual(payload["would_copy"], 1)
        self.assertEqual(fake.messages, [])

        code, out, err = self.run_cli(
            ["channel", "copy", "--source", "src1", "--target", "dst1", "--json"],
            fake,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["copied"], 1)
        self.assertEqual(payload["parts_created"], 1)
        self.assertEqual(len(fake.messages), 1)
        self.assertIn("hello from source", fake.messages[0][1])

        code, _, err = self.run_cli(
            ["channel", "copy", "--source", "coord1", "--target", "dst1", "--json"],
            fake,
        )
        self.assertEqual(code, 1)
        self.assertIn("refusing to copy messages from [OOC]", err)
        self.assertIn("ADR-0002", err)

    def test_channel_delete_cli_json_dry_run_confirm_and_fail_loud(self):
        self.write_manifest()
        self.write_env()
        fake = self.make_client()
        code, out, err = self.run_cli(
            ["channel", "delete", "--channel", "chan1", "--dry-run", "--json"], fake
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["would_delete"])
        self.assertFalse(payload["deleted"])
        self.assertEqual(fake.deleted, [])

        code, _, err = self.run_cli(
            ["channel", "delete", "--channel", "chan1", "--json"], fake
        )
        self.assertEqual(code, 1)
        self.assertIn("--confirm", err)
        self.assertIn("--dry-run", err)
        self.assertEqual(fake.deleted, [])

        code, out, err = self.run_cli(
            ["channel", "delete", "--channel", "chan1", "--confirm", "--json"], fake
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["deleted"])
        self.assertEqual(fake.deleted, ["chan1"])
        self.assertNotIn("very-secret-token", out)


if __name__ == "__main__":
    unittest.main()
