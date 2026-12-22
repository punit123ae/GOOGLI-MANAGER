"""Regression coverage for the catch parser retained after removing the old cog."""
import unittest
from types import SimpleNamespace as NS
from cogs.statistics.catch_parsing import find_member_id, invalidate_name_index, parse_opportunity
from cogs.statistics.batcatches import BatterCatches


class CatchParsingTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_name_cache_is_guild_scoped_and_invalidated(self):
        invalidate_name_index()
        self.addCleanup(invalidate_name_index)
        a = NS(id=10, members=[NS(id=1, name='player', display_name='player')])
        b = NS(id=20, members=[NS(id=2, name='player', display_name='player')])
        self.assertEqual(find_member_id(a, 'player'), 1)
        self.assertEqual(find_member_id(b, 'player'), 2)
        a.members = [NS(id=3, name='player', display_name='player')]
        await BatterCatches.on_member_join(None, NS(guild=a))
        self.assertEqual(find_member_id(a, 'player'), 3)
        self.assertEqual(find_member_id(b, 'player'), 2)

    async def test_opportunity_still_extracts_batter_not_fielder(self):
        msg = NS(content='CHANCE OF WICKET! If <@123> takes this catch, <@456> will be out!', embeds=[])
        self.assertEqual(parse_opportunity(msg), (456, None))
        msg.content = 'CHANCE OF WICKET! If <@123> takes this catch, @Player.Name will be out!'
        self.assertEqual(parse_opportunity(msg), (None, 'player.name'))
