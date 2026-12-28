import unittest
from pathlib import Path
from types import SimpleNamespace

from thevoid.discord_client import DiscordAPIError
from thevoid.profile_claim import (
    ProfileClaimError,
    clean_migrated_headers,
    normalize_message_id,
    resolve_claim_content,
    split_content_blocks,
)


def manifest(guild_id="guild1"):
    return SimpleNamespace(
        path=Path("/tmp/.thevoid.json"),
        slug="srv",
        guild_id=guild_id,
        locale="en",
    )


class FakeClaimClient:
    def __init__(
        self,
        *,
        channels=None,
        channel_map=None,
        messages=None,
        active_threads=None,
        archived_pages=None,
        channel_errors=None,
        message_errors=None,
    ):
        self.channels = list(channels or [])
        self.channel_map = dict(channel_map or {})
        self.messages = {key: list(value) for key, value in (messages or {}).items()}
        self.active_threads = list(active_threads or [])
        self.archived_pages = dict(archived_pages or {})
        self.channel_errors = dict(channel_errors or {})
        self.message_errors = dict(message_errors or {})
        self.calls = []

    def get_guild_channels(self, guild_id):
        self.calls.append(("GET", f"/guilds/{guild_id}/channels", None))
        return list(self.channels)

    def get_channel(self, channel_id):
        self.calls.append(("GET", f"/channels/{channel_id}", None))
        if str(channel_id) in self.channel_errors:
            raise self.channel_errors[str(channel_id)]
        if str(channel_id) in self.channel_map:
            return dict(self.channel_map[str(channel_id)])
        raise DiscordAPIError(
            "Unknown Channel",
            status=404,
            method="GET",
            path=f"/channels/{channel_id}",
        )

    def get_messages(self, channel_id, *, after=None, limit=100):
        self.calls.append(
            ("GET", f"/channels/{channel_id}/messages", {"after": after, "limit": limit})
        )
        if str(channel_id) in self.message_errors:
            raise self.message_errors[str(channel_id)]
        return [dict(message) for message in self.messages.get(str(channel_id), [])]

    def get_active_guild_threads(self, guild_id):
        self.calls.append(("GET", f"/guilds/{guild_id}/threads/active", None))
        return {"threads": [dict(thread) for thread in self.active_threads]}

    def get_archived_public_threads(self, channel_id, *, before=None, limit=100):
        self.calls.append(
            (
                "GET",
                f"/channels/{channel_id}/threads/archived/public",
                {"before": before, "limit": limit},
            )
        )
        if before in self.archived_pages:
            return dict(self.archived_pages[before])
        return {"threads": [], "has_more": False}


FORUM = {"id": "600", "guild_id": "guild1", "type": 15, "name": "character-profiles"}
THREAD = {
    "id": "700",
    "guild_id": "guild1",
    "type": 11,
    "parent_id": "600",
    "name": "Alicia (@alice)",
}


class HeaderCleaningTests(unittest.TestCase):
    def test_clean_migrated_headers_removes_headers_and_preserves_body(self):
        content = (
            "[2024-01-01T10:00:00+00:00] Alicia (@alice):\n"
            "Hola 😀 https://example.com/alice\n"
            "[attachment] portrait.png: https://cdn.example/portrait.png\n"
            "[embed] Sheet (rich)\n"
            "[embed url] https://example.com/sheet\n"
            "\n"
            "[unknown timestamp] bob:\n"
            "Second block 🐉\n"
            "[OOC] Keep this note:"
        )
        cleaned = clean_migrated_headers(content)
        self.assertEqual(
            cleaned,
            "Hola 😀 https://example.com/alice\n"
            "[attachment] portrait.png: https://cdn.example/portrait.png\n"
            "[embed] Sheet (rich)\n"
            "[embed url] https://example.com/sheet\n"
            "\n"
            "Second block 🐉\n"
            "[OOC] Keep this note:",
        )
        self.assertNotIn("Alicia", cleaned)
        self.assertNotIn("unknown timestamp", cleaned)

    def test_clean_migrated_headers_rejects_non_string(self):
        with self.assertRaises(ProfileClaimError) as ctx:
            clean_migrated_headers(None)  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "invalid_response")


class ContentSplitTests(unittest.TestCase):
    def test_split_preserves_content_and_limit(self):
        line = "Texto con emoji 😀 y link https://cdn.example/a.png\n"
        content = line * 120
        self.assertGreater(len(content), 2000)
        chunks = split_content_blocks(content)
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), content)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 2000)
            self.assertTrue(chunk)

    def test_split_hard_cuts_unbroken_content_and_returns_single_small_block(self):
        self.assertEqual(split_content_blocks("short 😀 text"), ["short 😀 text"])
        content = "x" * 2100
        chunks = split_content_blocks(content)
        self.assertEqual([len(chunk) for chunk in chunks], [2000, 100])
        self.assertEqual("".join(chunks), content)

    def test_split_drops_trailing_whitespace_only_remainder(self):
        content = "x" * 1998 + "\n  "
        chunks = split_content_blocks(content)
        self.assertEqual(chunks, ["x" * 1998 + "\n"])
        for chunk in chunks:
            self.assertTrue(chunk.strip())
            self.assertLessEqual(len(chunk), 2000)

    def test_split_rejects_empty_content(self):
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ProfileClaimError) as ctx:
                    split_content_blocks(bad)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.code, "empty_content")


class ResolveClaimContentTests(unittest.TestCase):
    def test_resolves_direct_thread_and_cleans_headers(self):
        client = FakeClaimClient(
            channels=[FORUM],
            channel_map={"700": THREAD},
            messages={
                "700": [
                    {
                        "id": "700",
                        "content": "[2024-01-01T10:00:00+00:00] Alicia (@alice):\nAlice profile 😀",
                    }
                ]
            },
        )
        result = resolve_claim_content(client, manifest(), "700")
        self.assertEqual(result, "Alice profile 😀")
        self.assertIn(
            ("GET", "/channels/700/messages", {"after": "0", "limit": 100}),
            client.calls,
        )

    def test_resolves_initial_message_inside_active_thread_by_thread_list(self):
        client = FakeClaimClient(
            channels=[FORUM],
            active_threads=[THREAD],
            messages={
                "700": [
                    {
                        "id": "701",
                        "content": "[2024-01-01T10:00:00+00:00] Alicia (@alice):\nFirst part ",
                    },
                    {"id": "702", "content": "second part https://example.com/a"},
                ]
            },
        )
        result = resolve_claim_content(client, manifest(), "701")
        self.assertEqual(result, "First part second part https://example.com/a")

    def test_resolves_message_in_archived_thread_across_pages(self):
        archived_thread = {
            **THREAD,
            "id": "703",
            "thread_metadata": {"archive_timestamp": "2024-01-01T00:00:00+00:00"},
        }
        client = FakeClaimClient(
            channels=[FORUM],
            archived_pages={
                None: {
                    "threads": [
                        {
                            **THREAD,
                            "id": "702",
                            "thread_metadata": {
                                "archive_timestamp": "2024-02-01T00:00:00+00:00"
                            },
                        }
                    ],
                    "has_more": True,
                },
                "2024-02-01T00:00:00+00:00": {
                    "threads": [archived_thread],
                    "has_more": False,
                },
            },
            messages={
                "703": [
                    {
                        "id": "703",
                        "content": "[2024-01-01] bob:\nArchived profile",
                    }
                ]
            },
        )
        result = resolve_claim_content(client, manifest(), "703")
        self.assertEqual(result, "Archived profile")
        self.assertIn(
            ("GET", "/channels/600/threads/archived/public", {"before": None, "limit": 100}),
            client.calls,
        )

    def test_rejects_invalid_message_id_format(self):
        for value in ("abc", "", "  ", "12 34", None):
            with self.subTest(value=value):
                with self.assertRaises(ProfileClaimError) as ctx:
                    normalize_message_id(value)
                self.assertIn(
                    ctx.exception.code,
                    {"missing_message_id", "invalid_message_id"},
                )
        self.assertEqual(normalize_message_id(" 12345 "), "12345")

    def test_forum_not_found_and_ambiguous_fail_loud(self):
        empty = FakeClaimClient(channels=[{"id": "c1", "guild_id": "guild1", "type": 0, "name": "general"}])
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(empty, manifest(), "123")
        self.assertEqual(ctx.exception.code, "forum_not_found")

        duplicate = FakeClaimClient(channels=[FORUM, {**FORUM, "id": "601"}])
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(duplicate, manifest(), "123")
        self.assertEqual(ctx.exception.code, "forum_ambiguous")

    def test_outside_forum_channel_or_thread_fails_loud(self):
        text_channel = {"id": "800", "guild_id": "guild1", "type": 0, "name": "other"}
        client = FakeClaimClient(
            channels=[FORUM],
            channel_map={"800": text_channel},
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "800")
        self.assertEqual(ctx.exception.code, "outside_forum")

        other_thread = {**THREAD, "parent_id": "699"}
        client = FakeClaimClient(
            channels=[FORUM],
            channel_map={"700": other_thread},
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "700")
        self.assertEqual(ctx.exception.code, "outside_forum")

    def test_missing_thread_or_message_reports_not_found(self):
        client = FakeClaimClient(
            channels=[FORUM],
            active_threads=[THREAD],
            messages={"700": [{"id": "other", "content": "unrelated"}]},
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "999")
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertEqual(ctx.exception.message_id, "999")

    def test_access_denied_from_channel_or_messages(self):
        forbidden_channel = DiscordAPIError(
            "Missing Access",
            status=403,
            method="GET",
            path="/channels/thread1",
        )
        client = FakeClaimClient(
            channels=[FORUM],
            channel_errors={"700": forbidden_channel},
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "700")
        self.assertEqual(ctx.exception.code, "access_denied")

        forbidden_messages = DiscordAPIError(
            "Missing Access",
            status=403,
            method="GET",
            path="/channels/thread1/messages",
        )
        client = FakeClaimClient(
            channels=[FORUM],
            channel_map={"700": THREAD},
            message_errors={"700": forbidden_messages},
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "700")
        self.assertEqual(ctx.exception.code, "access_denied")

    def test_empty_content_after_header_cleaning_fails_loud(self):
        client = FakeClaimClient(
            channels=[FORUM],
            channel_map={"700": THREAD},
            messages={
                "700": [
                    {"id": "700", "content": "[2024-01-01T10:00:00+00:00] alice:"}
                ]
            },
        )
        with self.assertRaises(ProfileClaimError) as ctx:
            resolve_claim_content(client, manifest(), "700")
        self.assertEqual(ctx.exception.code, "empty_content")


if __name__ == "__main__":
    unittest.main()
