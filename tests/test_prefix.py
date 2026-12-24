import sqlite3
import unittest
from types import SimpleNamespace

from cogs.shared.prefix_store import DEFAULT_PREFIX, PrefixStore, validate, prefix_for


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

    def test_context_and_interaction_use_guild_prefix(self):
        self.store.set(1, "g!")
        guild = SimpleNamespace(id=1)
        bot = SimpleNamespace(prefix_store=self.store)
        self.assertEqual(prefix_for(SimpleNamespace(bot=bot, guild=guild, prefix="@bot ")), "g!")
        self.assertEqual(prefix_for(SimpleNamespace(client=bot, guild=guild)), "g!")
        self.assertEqual(prefix_for(bot, guild), "g!")
        self.assertEqual(prefix_for(SimpleNamespace(bot=bot, guild=None)), DEFAULT_PREFIX)

    def test_failed_commit_keeps_cache_and_storage_consistent(self):
        class FailingCommit(sqlite3.Connection):
            fail = False

            def commit(self):
                if self.fail:
                    raise sqlite3.OperationalError("simulated write failure")
                return super().commit()

        db = sqlite3.connect(":memory:", factory=FailingCommit)
        self.addCleanup(db.close)
        store = PrefixStore(db)
        store.set(1, "g!")
        db.fail = True
        for prefix in ("!", DEFAULT_PREFIX):
            with self.assertRaises(sqlite3.OperationalError):
                store.set(1, prefix)
            self.assertEqual(store.get(1), "g!")
            self.assertEqual(db.execute("SELECT prefix FROM guild_prefixes WHERE guild_id=1").fetchone()[0], "g!")
        db.fail = False
        store.set(1, "!")
        self.assertEqual(store.get(1), "!")

    def test_setting_default_clears_row(self):
        self.store.set(1, "!")
        self.store.set(1, DEFAULT_PREFIX)
        self.assertEqual(self.store.get(1), DEFAULT_PREFIX)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM guild_prefixes").fetchone()[0], 0)
        self.assertEqual(PrefixStore(self.db).get(1), DEFAULT_PREFIX)


if __name__ == "__main__":
    unittest.main()
