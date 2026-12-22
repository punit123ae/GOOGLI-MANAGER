"""Regression checks for the one-command automation dashboard."""
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from cogs.tournaments import tournament_core as tc
from cogs.automation.automation import (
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
        view = ConfirmWinnerView(self.cog, 55, 1, uid, "team alpha", 0)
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

    async def test_confirmation_refuses_stale_or_cancelled_matches(self):
        uid = self.cog.core.register_fixtures(1, [fixture("stage 1", 12)])["created"][0]
        stale = ConfirmWinnerView(self.cog, 55, 1, uid, "team beta", 0)
        await self.cog.verify_result(self.cog.core.match(uid), "team alpha", published=False)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        await stale.confirm(interaction)
        self.assertEqual(self.cog.core.match(uid)["winner_key"], "team alpha")
        self.assertIn("changed", interaction.response.edit_message.await_args.kwargs["content"])

        cancelled_uid = self.cog.core.register_fixtures(
            1, [fixture("other stage", 13)])["created"][0]
        self.cog.core.set_status(cancelled_uid, "cancelled")
        cancelled = ConfirmWinnerView(self.cog, 55, 1, cancelled_uid, "team alpha", 0)
        await cancelled.confirm(interaction)
        self.assertEqual(self.cog.core.match(cancelled_uid)["result_revision"], 0)

    async def test_match_status_updates_and_log_stay_in_selected_server(self):
        uid = self.cog.core.register_fixtures(1, [fixture("stage 1", 12)])["created"][0]
        self.cog.core.register_fixtures(2, [fixture("stage 2", 99)])
        view = MatchManagerView(self.cog, 55, 1)
        self.assertEqual(len(view.match_select.options), 1)
        view.status_select._values = ["live"]
        response = NS(edit_message=AsyncMock(), send_message=AsyncMock())
        await view._status(NS(user=NS(id=55), response=response))
        self.assertEqual(self.cog.core.match(uid)["status"], "live")
        self.assertEqual(self.cog.core.matches(2)[0]["status"], "upcoming")
        await view._log(NS(response=response))
        self.assertTrue(response.send_message.await_args.kwargs["ephemeral"])

    async def test_match_pagination_buttons(self):
        for i in range(26):
            self.cog.core.register_fixtures(1, [fixture(f"stage {i}", i + 1)])
        view = MatchManagerView(self.cog, 55, 1)
        self.assertFalse(view.match_select.disabled)
        self.assertEqual(len(view.match_select.options), 25)
        self.assertTrue(view.prev_button.disabled)
        self.assertFalse(view.next_button.disabled)
        await view._navigate(1)(NS(response=NS(edit_message=AsyncMock())))
        self.assertEqual(view.page, 1)
        self.assertEqual(len(view.match_select.options), 1)
        self.assertFalse(view.prev_button.disabled)
        self.assertTrue(view.next_button.disabled)

    async def test_settings_changes_and_invalid_channel_selection(self):
        view = AutomationSettingsView(self.cog, 55, 1)
        response = NS(edit_message=AsyncMock(), send_message=AsyncMock())
        interaction = NS(response=response)
        view.purpose_select._values = ["report"]
        await view._purpose(interaction)
        self.assertEqual(view.channel_kind, "report")
        view.hours_select._values = ["3"]
        await view._hours(interaction)
        self.assertEqual(self.cog.core.config(1, "catch_hours"), "3")

        # Discord can supply a partial channel object with just an ID.
        # A missing or foreign channel is rejected cleanly, not crashed.
        view.channel_select._values = [NS(id=777)]
        await view._channel(interaction)
        response.send_message.assert_awaited_once()
        self.assertIsNone(self.cog.core.config(1, "report_channel"))

        class FakeChannel:
            def __init__(self, id):
                self.id = id
                self.mention = f"<#{id}>"

        guild = NS(id=1, get_channel=lambda channel_id: FakeChannel(channel_id)
                   if channel_id == 777 else None)
        self.bot.get_guild = lambda gid: guild if gid == 1 else None
        with patch("cogs.automation.automation.discord.TextChannel", FakeChannel):
            await view._channel(interaction)
        self.assertEqual(self.cog.core.config(1, "report_channel"), "777")
        await view._clear(interaction)
        self.assertIsNone(self.cog.core.config(1, "report_channel"))

    async def test_dashboard_permissions(self):
        view = MatchManagerView(self.cog, 55, 1)
        unauthorized = NS(guild=NS(id=1), user=NS(id=66),
                          response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(unauthorized))
        unauthorized.response.send_message.assert_awaited_once()
        self.assertTrue(await view.interaction_check(
            NS(guild=NS(id=1), user=NS(id=55))))


if __name__ == "__main__":
    unittest.main()
