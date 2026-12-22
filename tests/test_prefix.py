import sqlite3
import unittest

from cogs.shared.prefix_store import DEFAULT_PREFIX, PrefixStore, validate


class ValidateTests(unittest.TestCase):
    def test_accepts_normal_symbols(self):
        for p in ("!", "-", "g!", "$$", "?"):
            self.assertEqual(validate(p), (p, ""), p)

    def test_rejects_bad_prefixes(self):
        for p in ("", " ", "a b", "abc", "123", "@", "<", "#x", "`", "\\", "toolong!", "g\n"):
            clean, reason = validate(p)
            self.assertIsNone(clean, p)
            self.assertTrue(reason, p)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.store = PrefixStore(self.db)

    def test_default_and_dm(self):
        self.assertEqual(self.store.get(1), DEFAULT_PREFIX)
        self.assertEqual(self.store.get(None), DEFAULT_PREFIX)

    def test_set_is_per_guild(self):
        self.store.set(1, "!")
        self.assertEqual(self.store.get(1), "!")
        self.assertEqual(self.store.get(2), DEFAULT_PREFIX)

    def test_persists_across_instances(self):
        self.store.set(1, "g!")
        self.assertEqual(PrefixStore(self.db).get(1), "g!")

    def test_setting_default_clears_row(self):
        self.store.set(1, "!")
        self.store.set(1, DEFAULT_PREFIX)
        self.assertEqual(self.store.get(1), DEFAULT_PREFIX)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM guild_prefixes").fetchone()[0], 0)
        self.assertEqual(PrefixStore(self.db).get(1), DEFAULT_PREFIX)


if __name__ == "__main__":
    unittest.main()
