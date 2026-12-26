import io
import sqlite3
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw

from cogs.rendering import player_card, stats_design6
from cogs.statistics import player_card as command
from cogs.statistics.player_ratings import rate_player
from cogs.statistics.stats import Stats, totals
from cogs.tournaments import comp_settings, competitions
from tests.stats6_fixture import member, rows


@asynccontextmanager
async def typing():
    yield


class PlayerCardCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.ctx = NS(guild=NS(id=3, owner_id=88), author=NS(id=7, name="Captain"), reply=AsyncMock(), typing=typing)
        self.cog = NS(db=self.db, bot=NS(get_cog=lambda _: None), get_player_rows=Mock(return_value=rows()),
                      get_fielding_stats=Mock(return_value=(9, 3, 15)))
        self.cup = competitions.create(self.db, 3, "Winter Cup")

    def configure(self, key, *, catches=True):
        comp_settings.confirm(self.db, 3, key, ranking="nrr", fielding_enabled=catches)

    async def test_command_registration_and_setup_gate(self):
        self.assertEqual((Stats.player_card.name, Stats.player_card.aliases), ("playercard", ["pc"]))
        comp_settings.confirm(self.db, 4, competitions.MAIN, ranking="nrr", fielding_enabled=True)
        await command.show(self.cog, self.ctx, "")
        self.assertIn("compsettings", self.ctx.reply.await_args.args[0])
        self.cog.get_player_rows.assert_not_called()

    async def test_auto_selects_one_configured_competition(self):
        self.configure(self.cup, catches=False)
        other = NS(id=11, name="Opening Batter")
        for query, expected in (("", self.ctx.author), ("<@11>", other)):
            with patch.object(command.commands.MemberConverter, "convert", AsyncMock(return_value=other)), \
                    patch.object(command, "card_file", AsyncMock(return_value=object())) as file:
                await command.show(self.cog, self.ctx, query)
            file.assert_awaited_once_with(self.cog, self.ctx, expected, self.cup)
            self.assertIn("file", self.ctx.reply.await_args.kwargs)

    async def test_menu_is_requester_only_and_excludes_unconfigured_competitions(self):
        self.configure(competitions.MAIN)
        self.configure(self.cup)
        competitions.create(self.db, 3, "Unconfigured Cup")
        await command.show(self.cog, self.ctx, "")
        view = self.ctx.reply.await_args.kwargs["view"]
        self.addCleanup(view.stop)
        self.assertEqual({o.value for o in view.children[0].options}, {self.cup, competitions.MAIN})
        interaction = NS(user=NS(id=42), response=NS(send_message=AsyncMock()), guild=self.ctx.guild,
                         client=self.cog.bot)
        self.assertFalse(await view.interaction_check(interaction))
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.assertTrue(await view.interaction_check(NS(user=self.ctx.author)))
        competitions.archive(self.db, 3, self.cup)
        self.assertIsNone(await command.card_file(self.cog, self.ctx, self.ctx.author, self.cup))

    async def test_card_and_design6_use_identical_ratings_in_both_modes(self):
        for enabled in (True, False):
            self.configure(self.cup, catches=enabled)
            self.cog.get_fielding_stats.reset_mock()
            with patch.object(command, "fetch_avatar", AsyncMock(return_value=None)), \
                    patch.object(command, "render_png", AsyncMock(return_value=b"png")) as render:
                file = await command.card_file(self.cog, self.ctx, self.ctx.author, self.cup)
            self.addCleanup(file.close)
            payload = render.await_args.kwargs
            expected = stats_design6.collect(member(), self.cog.get_player_rows.return_value,
                                               catches_caught=9, catches_dropped=3,
                                               fielding_enabled=enabled)["ratings"]
            self.assertEqual(payload["ratings"], expected)
            self.assertEqual(payload["competition"], "Winter Cup")
            self.cog.get_player_rows.assert_called_with(3, 7, self.cup)
            self.assertEqual(self.cog.get_fielding_stats.called, enabled)


class PlayerCardRendererTests(unittest.TestCase):
    def test_empty_card_and_catches_layouts(self):
        original = ImageDraw.ImageDraw.text
        for enabled in (True, False):
            labels = []

            def spy(draw, xy, text, *args, **kwargs):
                labels.append(text)
                return original(draw, xy, text, *args, **kwargs)

            with patch.object(ImageDraw.ImageDraw, "text", spy):
                data = player_card.render(name="Long on the Boundary at Midnight", team_name=None, team_color=None,
                                          team_logo=None, avatar=None, competition="Winter Cup", ratings=rate_player([]),
                                          totals=totals([]), caught=0, dropped=0, fielding_enabled=enabled)
            with Image.open(io.BytesIO(data)) as preview:
                self.assertEqual(preview.size, (960, 1280))
            self.assertIn("NO RATING YET", labels)
            self.assertEqual("FIELDING" in labels, enabled)
            self.assertEqual("CATCHES" in labels, enabled)
