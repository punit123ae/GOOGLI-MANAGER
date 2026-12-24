import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import discord
from cogs.statistics.balltrack import BallTrack
from cogs.predictions import Predictions
from cogs.automation.autoresults import AutoResults
from cogs.matches.result_identity import ResultPublisher

def db_at(path):
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    return db

class Channel:
    def __init__(self):
        self.id=20;self.guild=NS(id=10);self.mention="#results"
        self.messages=[];self.fail=False;self.no_history=False;self.send_count=0
    async def send(self,content=None,**kw):
        self.send_count+=1
        msg=NS(id=100+self.send_count,author=NS(id=5),content=content)
        self.messages.append(msg)
        if self.fail:
            raise ConnectionError("upload outcome uncertain")
        return msg
    async def history(self,**kw):
        if self.no_history:
            raise PermissionError("history disabled")
        for msg in self.messages:yield msg

class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"bot.db"
        self.db=db_at(self.path)
        self.addCleanup(lambda:self.db.close())
        self.ch=Channel()
    def ball(self):
        c=BallTrack(NS(db=self.db,user=NS(id=5),get_channel=lambda _:self.ch))
        c.active.add(20)
        c._matches=Mock(return_value=[dict(message_id=9,number=1)])
        c._result_info=Mock(return_value=(dict(balls=[1]*6,afks=[]),dict(result="A won")))
        c._render_cards=AsyncMock(side_effect=lambda *a:[discord.File(io.BytesIO(b"png"),filename="analysis.png")])
        c._headline=Mock(return_value="")
        return c
    async def test_ball_ambiguous_send_restart_and_missing_history(self):
        c=self.ball();job="20:9"
        c._delivery.enqueue(job,{"match_id":9},20);self.db.commit()
        self.ch.fail=True
        with self.assertRaises(ConnectionError):await c._post_analysis(c._delivery.get(job))
        c._delivery.retry(job)
        self.db.close();self.db=db_at(self.path)
        c=self.ball()
        self.ch.fail=False;self.ch.no_history=True
        with self.assertRaises(PermissionError):await c._post_analysis(c._delivery.get(job))
        self.assertEqual(self.ch.send_count,1)
        self.ch.no_history=False
        await c._post_analysis(c._delivery.get(job))
        self.assertEqual(c._delivery.get(job)["state"],"sent")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ball_posted").fetchone()[0],1)
        await c._post_analysis({"job":job})
        self.assertEqual(self.ch.send_count,1)
    async def test_prediction_correction_retry_and_atomic_failure(self):
        guild=NS(id=10,get_channel=lambda _:self.ch)
        bot=NS(db=self.db,user=NS(id=5),get_guild=lambda _:guild,get_cog=lambda _:object())
        c=Predictions(bot)
        teams={1:{"id":1,"name":"A"},2:{"id":2,"name":"B"}}
        c._team_by_id=lambda tid:teams[tid]
        c._roster=lambda team:[team["id"]+10]
        c.result_card=AsyncMock(return_value=b"png")
        self.db.execute("INSERT INTO predict_matches(id,guild_id,number,team_a_id,team_b_id) VALUES(1,10,1,1,2)")
        self.db.execute("INSERT INTO predict_picks(guild_id,number,user_id,picks) VALUES(10,1,8,'{}')")
        self.db.commit()
        row=self.db.execute("SELECT * FROM predict_matches").fetchone()
        ctx=NS(guild=guild,channel=self.ch,reply=AsyncMock())
        with patch("cogs.predictions.grade_picks",side_effect=lambda p,r,*a:(5+r["winner"],{})):
            await c._apply_result(ctx,row,teams[1],teams[2],1,{"winner":0})
            self.ch.fail=True
            with self.assertRaises(ConnectionError):await c._deliver_result(c._delivery.get("1:1"))
            c._delivery.retry("1:1")
            self.ch.fail=False
            await c._deliver_result(c._delivery.get("1:1"))
            self.assertEqual(self.ch.send_count,1)
            await c._apply_result(ctx,row,teams[1],teams[2],1,{"winner":1})
            await c._deliver_result(c._delivery.get("1:2"))
            self.assertEqual(self.ch.send_count,2)
            self.assertIn("updated result",self.ch.messages[-1].content)
            self.assertEqual(c.result_card.call_args.args[-1],[(8,6)])
            self.assertEqual(self.db.execute("SELECT points FROM predict_scores").fetchone()[0],6)
            await c._apply_result(ctx,row,teams[1],teams[2],1,{"winner":1})
            self.assertEqual(c._delivery.due(),[])
        with patch("cogs.predictions.grade_picks",side_effect=RuntimeError("grading failure")):
            with self.assertRaises(RuntimeError):await c._apply_result(ctx,row,teams[1],teams[2],1,{"winner":0})
        self.assertEqual(json.loads(self.db.execute("SELECT result FROM predict_results").fetchone()[0]),{"winner":1})
        self.assertEqual(self.db.execute("SELECT points FROM predict_scores").fetchone()[0],6)
    async def test_legacy_result_number_review_and_source_dedup(self):
        pub=ResultPublisher(self.root_path())
        status=NS(edit=AsyncMock())
        schedule=NS(id=200)
        source=NS(id=300,jump_url="https://discord.com/channels/10/20/300")
        ref_channel=NS(fetch_message=AsyncMock(return_value=schedule))
        ctx=NS(guild=NS(id=10,get_channel=lambda _:ref_channel),channel=ref_channel,
               message=NS(reference=NS(channel_id=20,message_id=200)),send=AsyncMock(return_value=status),reply=AsyncMock())
        @asynccontextmanager
        async def session():yield None
        cog=NS(_result_channel=lambda _:self.ch,_already_posted=lambda _:{1},_publisher=pub,
               _new_session=session,_find_results=AsyncMock(side_effect=lambda *a,**k:({1:("A","B","won by 1 run","https://example.org/a",source)},[])),
               _ask_yes=AsyncMock(return_value=True),bot=NS(user=NS(id=5)),_show_preview=AutoResults._show_preview)
        with patch.dict("os.environ",{"OCR_SPACE_API_KEY":"test"}),patch("cogs.automation.autoresults.parse_schedule",return_value=[(1,1,2,20)]):
            await AutoResults.autoresult.callback(cog,ctx)
            self.assertEqual(self.ch.send_count,1)
            self.assertIn("legacy posting history",status.edit.call_args.kwargs["content"])
            schedule.id=201
            await AutoResults.autoresult.callback(cog,ctx)
            self.assertEqual(self.ch.send_count,1)
            source.id=301
            await AutoResults.autoresult.callback(cog,ctx)
            self.assertEqual(self.ch.send_count,2)
    def root_path(self):
        return str(self.path.parent/"results.db")
