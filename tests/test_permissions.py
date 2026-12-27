import unittest

from thevoid import __version__
from thevoid.permissions import (
    ADMINISTRATOR,
    ATTACH_FILES,
    CHANGE_NICKNAME,
    DEFAULT_SCOPES,
    EMBED_LINKS,
    LEAST_PRIVILEGE,
    MANAGE_CHANNELS,
    MANAGE_MESSAGES,
    MANAGE_ROLES,
    MANAGE_THREADS,
    PIN_MESSAGES,
    READ_MESSAGE_HISTORY,
    SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS,
    SEND_POLLS,
    VIEW_CHANNEL,
)


class PermissionsTests(unittest.TestCase):
    def test_named_constants_bit_values(self):
        self.assertEqual(MANAGE_CHANNELS, 1 << 4)
        self.assertEqual(VIEW_CHANNEL, 1 << 10)
        self.assertEqual(SEND_MESSAGES, 1 << 11)
        self.assertEqual(MANAGE_MESSAGES, 1 << 13)
        self.assertEqual(EMBED_LINKS, 1 << 14)
        self.assertEqual(ATTACH_FILES, 1 << 15)
        self.assertEqual(READ_MESSAGE_HISTORY, 1 << 16)
        self.assertEqual(CHANGE_NICKNAME, 1 << 26)
        self.assertEqual(MANAGE_ROLES, 1 << 28)
        self.assertEqual(MANAGE_THREADS, 1 << 34)
        self.assertEqual(SEND_MESSAGES_IN_THREADS, 1 << 38)
        self.assertEqual(SEND_POLLS, 1 << 49)
        self.assertEqual(PIN_MESSAGES, 1 << 51)
        self.assertEqual(ADMINISTRATOR, 1 << 3)

    def test_least_privilege_mask_matches_adr(self):
        expected = (
            MANAGE_CHANNELS
            | MANAGE_ROLES
            | MANAGE_MESSAGES
            | MANAGE_THREADS
            | VIEW_CHANNEL
            | SEND_MESSAGES
            | SEND_MESSAGES_IN_THREADS
            | EMBED_LINKS
            | ATTACH_FILES
            | READ_MESSAGE_HISTORY
            | CHANGE_NICKNAME
            | SEND_POLLS
            | PIN_MESSAGES
        )
        self.assertEqual(expected, 2815042160552976)
        self.assertEqual(LEAST_PRIVILEGE, 2815042160552976)
        self.assertFalse(LEAST_PRIVILEGE & ADMINISTRATOR)

    def test_default_scopes_include_applications_commands(self):
        self.assertEqual(DEFAULT_SCOPES, ("bot", "applications.commands"))

    def test_version(self):
        self.assertEqual(__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
