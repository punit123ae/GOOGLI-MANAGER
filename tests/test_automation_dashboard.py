"""Regression checks for the one-command automation dashboard."""
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from cogs import tournament_core as tc
from cogs.automation import (
    Automation, AutomationSettingsView, ConfirmWinnerView, DashboardView, MatchManagerView,
)


def fixture(stage, number):
    return {
        "stage_key": stage, "stage_name": stage.title(), "group_key": stage + "::group",
        "round_no": 1, "match_no": number, "team_a": "Team Alpha", "team_b": "Team Beta",
        "team_a_key": "team alpha", "team_b_key": "team beta", "channel_id": 100,
    }


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.temp.name)
        self.addCleanup(os.chdir, cwd)
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        guild = NS(id=1, get_channel=lambda _cid: None)
        self.bot = NS(db=db, user=NS(id=999), guilds=[guild],
                      get_guild=lambda gid: guild if gid == 1 else None)
        self.cog = Automation(self.bot)

    async def test_one_dashboard_has_main_actions_and_legacy_commands_still_exist(self):
        view = DashboardView(self.cog, 55, 1)
        buttons = {component.label for component in view.children if hasattr(component, "label")}
        self.assertTrue({"Matches", "Settings", "Sync", "Disabled", "Approval", "Automatic"} <= buttons)
        self.assertTrue(self.cog.automation.get_command("result").hidden)
        self.assertTrue(self.cog.automation.get_command("catchhours").hidden)

    async def test_toggle_mode_from_dashboard(self):
        view = DashboardView(self.cog, 55, 1)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        await view._setter("automatic")(interaction)
        self.assertEqual(self.cog.core.mode(1, "results"), "automatic")
        interaction.response.edit_message.assert_awaited_once()

    async def test_matches_with_same_number_stay_separate(self):
        self.cog.core.register_fixtures(1, [fixture("stage 1", 12), fixture("stage 2", 12)])
        view = MatchManagerView(self.cog, 55, 1)
        self.assertEqual(len(view.match_select.options), 2)
        self.assertEqual(len({option.value for option in view.match_select.options}), 2)
        self.assertNotEqual(view.match_select.options[0].description,
                            view.match_select.options[1].description)

    async def test_confirmed_winner_queues_result_only_once(self):
        uid = self.cog.core.register_fixtures(1, [fixture("stage 1", 12)])["created"][0]
        self.cog.core.set_mode(1, "results", "automatic")
        view = ConfirmWinnerView(self.cog, 55, 1, uid, "team alpha")
        interaction = NS(response=NS(edit_message=AsyncMock()))
        await view.confirm(interaction)
        self.assertEqual(self.cog.core.match(uid)["winner_key"], "team alpha")
        self.assertEqual(self.cog.core.match(uid)["result_revision"], 1)
        await view.confirm(interaction)
        self.assertEqual(self.cog.core.match(uid)["result_revision"], 1)

    async def test_settings_reuse_competition_catalog(self):
        view = AutomationSettingsView(self.cog, 55, 1)
        self.assertIn("MAIN TOURNAMENT",
                      {opt.value for opt in view.competition_select.options})
        self.assertEqual(len(view.CHANNELS), 4)
        self.assertIn("Catch scan", view.embed().description)


if __name__ == "__main__":
    unittest.main()
