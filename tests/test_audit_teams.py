"""Captaincy and roster integrity."""
import contextlib
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from cogs.teams.registration import TeamRegistration

GUILD = 1


class CaptaincyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The cog opens team_registration.db in the working directory.
        with contextlib.chdir(tmp.name):
            self.cog = TeamRegistration(NS(get_cog=lambda name: None, get_user=lambda uid: None, fetch_user=AsyncMock(return_value=NS(id=10, name="old"))))
        self.db = self.cog.db
        self.addCleanup(self.db.close)
        self.cog._command_allowed = AsyncMock(return_value=True)
        self.cog._sync_base_role_member = AsyncMock()
        self.cog._dm = AsyncMock()
        self.cog._dm_captain = AsyncMock()

    def team(self, name, captain, status="approved", vice=None):
        cursor = self.db.execute(
            "INSERT INTO registered_teams(guild_id,name,name_key,captain_id,vice_captain_id,logo_url,status,"
            "applicant_id,created_at) VALUES(?,?,?,?,?,'',?,?,'2026')",
            (GUILD, name, name.lower(), captain, vice, status, captain))
        if status == "approved":
            for user in filter(None, (captain, vice)):
                self.db.execute("INSERT INTO team_players VALUES(?,?,?,'2026')", (cursor.lastrowid, user, captain))
        self.db.commit()
        return cursor.lastrowid

    def row(self, team_id):
        return self.db.execute("SELECT * FROM registered_teams WHERE id=?", (team_id,)).fetchone()

    async def test_vice_captain_promoted_to_captain_stops_being_vice(self):
        team = self.team("Alpha", 10, vice=11)
        member = NS(id=11, name="vice")
        self.cog._get_member = AsyncMock(return_value=member)
        ctx = NS(guild=NS(id=GUILD, get_member=lambda uid: None, fetch_member=AsyncMock(return_value=None)),
                 author=NS(id=99), reply=AsyncMock())
        await self.cog.set_captain.callback(self.cog, ctx, "11", team_name="Alpha")
        self.assertEqual(self.row(team)["captain_id"], 11)
        self.assertIsNone(self.row(team)["vice_captain_id"])
        self.assertEqual(self.cog._team_player_ids(team), {10, 11})

    async def test_approval_refused_when_captain_already_has_a_team(self):
        self.team("Alpha", 10)
        second = self.team("Beta", 10, status="pending")
        response = NS(send_message=AsyncMock(), edit_message=AsyncMock())
        interaction = NS(guild_id=GUILD, user=NS(id=99), response=response)
        await self.cog.decide_application(interaction, second, "approved")
        self.assertEqual(self.row(second)["status"], "pending")
        self.assertIn("already", response.send_message.await_args.args[0])
