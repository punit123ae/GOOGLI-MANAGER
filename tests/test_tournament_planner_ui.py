"""Offline interaction tests for the new sports-only dashboard using discord.py.

No Discord connection is made. A real installed discord.py is needed to
construct the views; the chat interactions and team roster are faked.
"""
import importlib.util
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from cogs.tournaments import tournament_planner as p

HAS_DISCORD = importlib.util.find_spec("discord") is not None
if HAS_DISCORD:
    from cogs.tournaments import tournament_admin as a


class FakeSession:
    def __init__(self,answers,confirm=True,guild=1):
        self.answers=iter(answers)
        self.guild=SimpleNamespace(id=guild)
        self.sent=[]
        self.confirmed=confirm
    async def ask(self,prompt,parser=lambda v:v):
        return parser(str(next(self.answers)))
    async def integer(self,prompt,low,high):
        v=int(next(self.answers))
        assert low<=v<=high
        return v
    async def send(self,content=None,**kwargs):
        self.sent.append((content,kwargs))
    async def check_staff(self):
        return None
    async def confirm(self,prompt):
        if not self.confirmed:
            raise a.Cancelled("Cancelled")
        self.sent.append((prompt,{}))


@unittest.skipUnless(HAS_DISCORD,"discord.py is not installed")
class PlannerUITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bot=SimpleNamespace(get_cog=lambda name:None)
        self.store=p.TournamentStore(Path(self.tmp.name)/"tournaments.db")
        self.cog=a.TournamentAdmin(self.bot,self.store)
        self.teams=[f"Team {i}" for i in range(1,5)]

    def wizard_answers(self):
        # Four teams, one league, then knockout from the top two.
        return ["Test Cup","all","Main","Groups",1,1,1,1,2,"1","none",1,
                "Main","Final",3,2,"none",2]

    async def test_complete_setup_with_preview(self):
        session=FakeSession(self.wizard_answers())
        with patch.object(a,"approved_teams",return_value=self.teams):
            await self.cog.setup_flow(session)
        _,_,plan=self.store.current(1)
        self.assertEqual(len(plan["stages"]),2)
        self.assertEqual(len(plan["stages"][0]["fixtures"]),6)
        self.assertIsNone(plan["stages"][1]["entrants"])
        attachments=[kw["file"].filename for _,kw in session.sent if "file" in kw]
        self.assertEqual(attachments,["tournament-structure.png"])

    async def test_cancelled_setup_writes_nothing(self):
        session=FakeSession(self.wizard_answers(),confirm=False)
        with patch.object(a,"approved_teams",return_value=self.teams):
            with self.assertRaises(a.Cancelled):
                await self.cog.setup_flow(session)
        self.assertIsNone(self.store.current(1))

    async def test_dashboard_and_result_picker(self):
        plan=p.validate_plan("Large", [f"T{i}" for i in range(12)],
            [dict(competition="Main", name="League",source="all",kind="league",groups=1,legs=1,top=2)])
        self.store.create(1,plan)
        dashboard=a.Dashboard(self.cog,1,1)
        self.assertEqual(len(dashboard.children),12)
        sid,rev,body=self.store.current(1)
        pending=[(s,f) for s in body["stages"] for f in s["fixtures"]]
        picker=a.MatchPicker(self.cog,1,1,sid,rev,pending)
        self.assertEqual(picker.pages,3)
        self.assertEqual(len(picker.menu.options),25)
        picker.page=2
        picker.fill()
        self.assertEqual(len(picker.menu.options),16)
        self.assertTrue(picker.next_page.disabled)

    async def test_stale_result_confirm_never_mutates(self):
        plan=p.validate_plan("Cup",self.teams,[dict(competition="Main",name="Final",source="all",kind="knockout")])
        self.store.create(1,plan)
        sid,rev,body=self.store.current(1)
        pending=[(s,f) for s in body["stages"] for f in s["fixtures"]]
        picker=a.MatchPicker(self.cog,1,1,sid,rev,pending)
        self.store.save(1,sid,rev,body)
        confirm=a.ResultConfirm(picker,pending[0][1],"a")
        interaction=SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await confirm.confirm.callback(interaction)
        message=interaction.response.edit_message.call_args.kwargs["content"]
        self.assertIn("changed",message)
        self.assertIsNone(self.store.current(1)[2]["stages"][0]["fixtures"][0]["winner"])

    async def test_staff_isolation(self):
        guild=SimpleNamespace(id=1,owner_id=1)
        member=SimpleNamespace(id=2,guild_permissions=SimpleNamespace(manage_guild=False))
        self.assertFalse(await a.staff(self.bot,member,guild,10))
        member.guild_permissions.manage_guild=True
        self.assertTrue(await a.staff(self.bot,member,guild,10))

    async def test_button_success(self):
        plan=p.validate_plan("Cup",self.teams,[dict(competition="Main",name="Final",source="all",kind="knockout")])
        self.store.create(1,plan)
        sid,rev,body=self.store.current(1)
        pending=[(s,f) for s in body["stages"] for f in s["fixtures"]]
        picker=a.MatchPicker(self.cog,1,1,sid,rev,pending)
        confirm=a.ResultConfirm(picker,pending[0][1],"a")
        interaction=SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await confirm.confirm.callback(interaction)
        self.assertEqual(self.store.current(1)[2]["stages"][0]["fixtures"][0]["winner"],pending[0][1]["a"])


if __name__=="__main__":
    unittest.main()
