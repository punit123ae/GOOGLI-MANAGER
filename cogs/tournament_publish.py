"""Discord adapters for the independent tournament planner.

Reuses the original sports-only renderers and matchday helpers. All uploads
are limited to explicitly selected guild channels and mode-controlled jobs.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import closing
from io import BytesIO
import json
import sqlite3
import sys
from types import SimpleNamespace

import discord
from . import tournament_flow as flow, tournament_planner as planner
from .brand import display_brand
from . import competitions as comps

NONE = discord.AllowedMentions.none()
TRUSTED_STATS_AUTHOR = 753191385296928808
RAW_MARKER = "Raw statistics of the match:"


def norm(value):
    return " ".join(str(value).split()).casefold()


def team_locations(guild_id):
    """Use only existing approved team roles and configured home stadiums."""
    from .groups import connect_group_db, TEAM_DB
    with closing(connect_group_db()) as db:
        stadiums = {norm(r[0]):int(r[1]) for r in db.execute(
            "SELECT team_name,channel_id FROM team_home_stadiums WHERE guild_id=?",(guild_id,))}
    with closing(sqlite3.connect(f"file:{TEAM_DB}?mode=ro",uri=True)) as db:
        roles = {}
        for name,rid in db.execute("SELECT t.name,s.role_id FROM registered_teams t JOIN team_role_settings s ON s.team_id=t.id WHERE t.guild_id=? AND LOWER(t.status)='approved'",(guild_id,)):
            if rid:
                roles[norm(name)]=int(rid)
    return roles,stadiums


def fixture_info(guild,plan,f,roles,stadiums,strict=True,numbers=None):
    a,b=roles.get(norm(f["a"])),roles.get(norm(f["b"]))
    cid=stadiums.get(norm(f["a"]))
    role_a,role_b=guild.get_role(a or 0),guild.get_role(b or 0)
    channel=guild.get_channel(cid or 0)
    if strict and (not role_a or not role_b or a==b or not isinstance(channel,discord.TextChannel)):
        raise planner.PlanError(f"Missing/distinct team roles or home stadium for {f['a']} vs {f['b']}. Configure them before posting.")
    return {"match_no":str((numbers or flow.match_numbers(plan))[f["id"]]),"role_a":a,"role_b":b,
            "channel_id":cid,"group":flow.group_name(f["group"]),
            "role_a_obj":role_a,"role_b_obj":role_b,"channel":channel}


def schedule_messages(guild,plan,stage,rnd,roles,stadiums,strict=True):
    """The same markdown/role/venue layout as +schedule, split below 2k."""
    from .groups import VS_EMOJI
    fixtures=[f for f in stage["fixtures"] if f["round"]==rnd]
    output=[]
    numbers=flow.match_numbers(plan)
    for group in sorted({f["group"] for f in fixtures},key=lambda v:v or 0):
        rows=[f for f in fixtures if f["group"]==group]
        group_label=flow.group_name(group)
        head=f"# {display_brand(guild).upper()} — {stage['name'].upper()}\n## ROUND {rnd}\n## __GROUP {group_label}__"
        # Competition and date follow the standard fixture heading, not the match line.
        if rows and rows[0]["date"]:
            head+=f"\n**Date:** {rows[0]['date']}"
        lines=[head]
        pings=[]
        records=[]
        part=0
        def push():
            nonlocal part,lines,pings,records
            if records:
                output.append((group_label,part,"\n".join(lines),list(pings),list(records)))
                part+=1
            lines=[head]; pings=[]; records=[]
        for f in rows:
            x=fixture_info(guild,plan,f,roles,stadiums,strict,numbers)
            a=x["role_a_obj"].mention if x["role_a_obj"] else f"**{f['a']}**"
            b=x["role_b_obj"].mention if x["role_b_obj"] else f"**{f['b']}**"
            venue=f" in <#{x['channel_id']}>" if x["channel_id"] and x["channel"] else ""
            entry=f"\n**Match {x['match_no']}**\n- {a} {VS_EMOJI} {b}{venue}"
            if len("\n".join(lines))+len(entry)>1750:
                push()
            lines.append(entry)
            pings.extend(r for r in (x["role_a_obj"],x["role_b_obj"]) if r)
            records.append((f["id"],x["channel_id"]))
        if group is not None:
            playing={t for f in rows for t in (f["a"],f["b"])}
            rest=[t for t in stage["pools"][group-1] if t not in playing]
            if rest:
                labels=[]
                for t in rest:
                    role=guild.get_role(roles.get(norm(t),0))
                    labels.append(role.mention if role else f"**{t}**")
                    if role:
                        pings.append(role)
                lines.append("**Rest:** "+", ".join(labels))
        push()
    return output


def points_module(bot):
    cog=bot.get_cog("PointsTable")
    if cog is None:
        raise planner.PlanError("The points-table cog is unavailable.")
    return sys.modules[type(cog).__module__]


async def point_pages(bot,guild,plan,stage_id=None):
    mod=points_module(bot)
    pages=[]
    for stage in plan["stages"]:
        if stage_id is not None and stage["id"]!=stage_id:
            continue
        for group,part,label,rows in flow.table_pages(stage,mod.MAX_ROWS):
            buf=await asyncio.to_thread(mod.make_table_image,label,rows,display_brand(guild),rank_offset=part*mod.MAX_ROWS)
            pages.append((stage,group,part,label,buf.getvalue()))
    return pages


class Publisher:
    def __init__(self,cog,store):
        self.cog=cog
        self.bot=cog.bot
        self.store=store

    def channel(self,guild,purpose,required=True):
        cid=self.store.get(guild.id,"channel:"+purpose)
        if not cid and purpose in ("highest","wickets","fantasy"):
            cid=self.store.get(guild.id,"channel:leaderboards")
        if not cid and purpose=="results":
            cog=self.bot.get_cog("ResultsCog")
            cid=cog.result_channels.get(str(guild.id)) if cog else None
        if not cid and purpose=="stats":
            cog=self.bot.get_cog("Stats")
            cid=cog.get_raw_stats_report_channel_id(guild.id) if cog else None
        channel=guild.get_channel(int(cid)) if cid else None
        if not isinstance(channel,discord.TextChannel):
            if required:
                raise planner.PlanError(f"Configure the {flow.CHANNELS.get(purpose,purpose)} channel in +auto.")
            return None
        return channel

    async def upsert(self,guild,season,key,channel,content,card=None,pings=None,view=None,embed=None):
        current=self.store.post(guild.id,season,key)
        if current and current[0]==channel.id:
            old_cid,mid=current
            # Edit the same message when its configured channel is unchanged.
            old=guild.get_channel(old_cid)
            if not isinstance(old,discord.TextChannel):
                raise planner.PlanError("Original publication channel no longer exists; review the message before reposting.")
            try:
                msg=await old.fetch_message(mid)
            except discord.NotFound:
                raise planner.PlanError("Original publication was deleted; review before reposting.")
            kwargs={"content":content,"allowed_mentions":NONE}
            if card:
                kwargs["attachments"]=[card]
            if embed is not None:
                kwargs["embed"]=embed
            if view is not None:
                kwargs["view"]=view
            await msg.edit(**kwargs)
            return msg
        kwargs={"content":content,"allowed_mentions":discord.AllowedMentions(everyone=False,users=False,roles=pings or [],replied_user=False)}
        if card:
            kwargs["file"]=card
        if embed is not None:
            kwargs["embed"]=embed
        if view is not None:
            kwargs["view"]=view
        msg=await channel.send(**kwargs)
        self.store.save_post(guild.id,season,key,channel.id,msg.id)
        return msg

    def stats_competition(self,guild,stage):
        chosen=self.store.get(guild.id,"competition:"+stage["competition"].casefold())
        catalog=comps.catalog(self.bot.db,guild.id)
        if chosen is None:
            chosen=comps.resolve(self.bot.db,guild.id,stage["competition"])
            if chosen is None and stage["competition"].casefold()=="main league":
                chosen=comps.MAIN
        if chosen not in catalog:
            raise planner.PlanError(f"Map {stage['competition']} to an active stats competition in +auto → Channels.")
        return chosen

    def schedule_jobs(self,guild,season,stage,rnd,manual=False):
        return self.store.enqueue(guild,season,"schedule",f"{stage['id']}:{rnd}",{"stage":stage["id"],"round":rnd},manual)

    def result_jobs(self,gid,season,revision,plan,fixture):
        stage,f=planner.find_match(plan,fixture)
        self.store.enqueue(gid,season,"results",f"{fixture}:{revision}",{"fixture":fixture,"winner":f["winner"]})
        self.store.enqueue(gid,season,"points",f"{stage['id']}:{revision}",{"stage":stage["id"]})

    async def run(self,guild,season,plan,job):
        feature=job["feature"]
        payload=json.loads(job["payload"])
        if feature=="schedule":
            stage=plan["stages"][payload["stage"]-1]
            rnd=payload["round"]
            roles,stadiums=await asyncio.to_thread(team_locations,guild.id)
            messages=schedule_messages(guild,plan,stage,rnd,roles,stadiums)
            if not messages:
                raise planner.PlanError("No generated fixtures for this round.")
            channel=self.channel(guild,"schedule")
            # Validate all groups before sending any.
            for group,part,content,pings,records in messages:
                from .tournament_admin import PostedScheduleView
                view=PostedScheduleView(self.cog,guild.id,season,[fid for fid,_ in records])
                await self.upsert(guild,season,f"schedule:{stage['id']}:{rnd}:{group}:{part}",channel,content,pings=pings,view=view)
                self.store.release(guild.id,season,records)
            return f"Posted round {rnd} in {channel.mention}"
        if feature in ("open","lock","stats","results"):
            stage,f=planner.find_match(plan,payload["fixture"])
        if feature=="open":
            if f["winner"] is not None:
                return "Match already completed"
            if (stage["id"],f["round"]) not in {(s["id"],r) for s,r in flow.current_rounds(plan)}:
                raise planner.PlanError("Only the current round may open automatically.")
            roles,stadiums=await asyncio.to_thread(team_locations,guild.id)
            x=fixture_info(guild,plan,f,roles,stadiums)
            if (f["id"],x["channel_id"]) not in self.store.released(guild.id,season):
                raise planner.PlanError("Schedule must be posted before opening the match.")
            md=self.bot.get_cog("MatchDay")
            if md is None:
                raise planner.PlanError("Matchday module unavailable.")
            # +openmatch normally supersedes other negotiations. Automation
            # must never cancel an unrelated negotiation or scheduled match.
            live=md.db.execute("SELECT * FROM matchday_negotiations WHERE guild_id=? AND channel_id=? AND status IN ('open','awaiting','approved','confirmed') ORDER BY id DESC LIMIT 1",
                               (guild.id,x["channel_id"])).fetchone()
            if live:
                released_at=self.store.released_at(guild.id,season,f["id"])
                if (str(live["match_no"])==x["match_no"] and int(live["role_a_id"])==x["role_a"]
                    and int(live["role_b_id"])==x["role_b"] and released_at>0
                    and float(live["opened_at"])>=released_at-1):
                    return "Match negotiation already exists"
                numbers=flow.match_numbers(plan)
                previous=next((pf for st in plan["stages"] for pf in st["fixtures"]
                               if str(numbers[pf["id"]])==str(live["match_no"])
                               and (pf["a"],pf["b"])==(live["team_a_name"],live["team_b_name"])
                               and pf["winner"] is not None
                               and (pf["id"],x["channel_id"]) in self.store.released(guild.id,season)
                               and 0 < self.store.released_at(guild.id,season,pf["id"]) <= float(live["opened_at"])+1),None)
                if previous is None:
                    raise planner.PlanError("Stadium already has another active negotiation; resolve it first.")
                if live["match_id"] and md.db.execute("SELECT 1 FROM matches WHERE id=? AND status='scheduled'",(live["match_id"],)).fetchone():
                    raise planner.PlanError("Stadium still has another scheduled match.")
            ok,note=await md._open_one(SimpleNamespace(guild=guild,author=guild.me),x,f["round"])
            if not ok:
                raise planner.PlanError(note)
            return note
        if feature=="lock":
            _,stadiums=await asyncio.to_thread(team_locations,guild.id)
            channel=guild.get_channel(payload["channel"])
            if not isinstance(channel,discord.TextChannel) or stadiums.get(norm(f["a"]))!=channel.id:
                raise planner.PlanError("Home stadium changed; not locking any channel.")
            if (f["id"],channel.id) not in self.store.released(guild.id,season):
                raise planner.PlanError("Match was not released in this stadium.")
            md=self.bot.get_cog("MatchDay")
            if md is not None:
                live=md.db.execute("SELECT match_no FROM matchday_negotiations WHERE guild_id=? AND channel_id=? AND status IN ('open','awaiting','approved','confirmed') ORDER BY id DESC LIMIT 1",(guild.id,channel.id)).fetchone()
                if live and str(live[0])!=str(flow.match_no(plan,f["id"])):
                    raise planner.PlanError("Another match is now active in this stadium; refusing stale lock.")
            # Recheck the source after a delayed staff approval.
            source=await channel.fetch_message(payload["source"])
            if source.author.id!=TRUSTED_STATS_AUTHOR or RAW_MARKER not in (source.content or ""):
                raise planner.PlanError("Raw-statistics source changed; refusing to lock.")
            autolock=self.bot.get_cog("AutoLock")
            if autolock is None:
                raise planner.PlanError("AutoLock module unavailable.")
            # Reuse the permission helper, not its autonomous legacy listener.
            await autolock.planner_lock(channel)
            return f"Locked {channel.mention}"
        if feature=="stats":
            return await self.import_stats(guild,season,stage,f,payload)
        if feature=="results":
            if f["winner"]!=payload["winner"]:
                return "Superseded result; no message posted"
            channel=self.channel(guild,"results")
            content=f"# __Match {flow.match_no(plan,f['id'])}__\n**{f['a']} vs {f['b']}**\n\n> ***{f['winner']} won the match***"
            await self.upsert(guild,season,"result:"+f["id"],channel,content)
            return f"Result published in {channel.mention}"
        if feature=="points":
            pages=await point_pages(self.bot,guild,plan,payload["stage"])
            if not pages:
                return "No group table for knockout stage"
            channel=self.channel(guild,"points")
            for st,g,part,label,data in pages:
                await self.upsert(guild,season,f"points:{st['id']}:{g}:{part}",channel,
                                  f"**{st['competition']} · {st['name']} · Group {label}**",
                                  discord.File(BytesIO(data),filename=f"points_{st['id']}_{g}_{part}.png"))
            return f"Updated {len(pages)} branded points image(s)"
        if feature in ("highest","wickets","fantasy"):
            return await self.leaderboard(guild,season,feature,payload["competition"])
        raise planner.PlanError("Unknown feature")

    async def import_stats(self,guild,season,stage,f,payload):
        from .stats import parse_raw_stats
        from .lb import _team_rosters
        cog=self.bot.get_cog("Stats")
        if cog is None:
            raise planner.PlanError("Stats module unavailable.")
        _,stadiums=await asyncio.to_thread(team_locations,guild.id)
        channel=guild.get_channel(payload["channel"])
        if not isinstance(channel,discord.TextChannel) or stadiums.get(norm(f["a"]))!=channel.id:
            raise planner.PlanError("Raw stats source is not the current home stadium.")
        message=await channel.fetch_message(payload["source"])
        if message.guild.id!=guild.id or message.author.id!=TRUSTED_STATS_AUTHOR or RAW_MARKER not in message.content:
            raise planner.PlanError("Source is not a trusted raw-statistics message.")
        rows=parse_raw_stats(message.content)
        rosters={v["name"].casefold():set(v["members"]) for v in _team_rosters(guild.id).values()}
        current=self.cog.store.current(guild.id)
        if not current or current[0]!=season or not flow.identify_fixture(current[2],[(f["id"],channel.id)],channel.id,[row[0] for row in rows],rosters):
            raise planner.PlanError("Raw stats no longer match the two teams' approved rosters.")
        key=self.stats_competition(guild,stage)
        report=self.channel(guild,"stats")
        prior=cog.db.execute("SELECT guild_id,competition,imported_by FROM stats_imports WHERE source_message_id=?",(message.id,)).fetchone()
        if prior and (prior[0]!=guild.id or prior[1]!=key):
            raise planner.PlanError("Source already imported into another competition; no duplicate import.")
        if not prior:
            snapshot=cog._match_team_snapshot(guild.id,[row[0] for row in rows])
            cog.store_import(message.id,guild.id,self.bot.user.id,key,rows,{}, {},snapshot)
        text=(f"**Raw Stats Report — Match {flow.match_no(current[2],f['id'])}**\n"
              f"**Competition:** {comps.label(self.bot.db,guild.id,key)}\n"
              f"**Teams:** {f['a']} vs {f['b']}\n**Players:** {len(rows)} · {'Already imported; no duplicate saved' if prior else 'Imported'}\n"
              f"**Source:** [Raw statistics]({message.jump_url})\n"
              "**Catch scan:** Not included in automatic import.")
        from .stats import fantasy_raw_points
        reports=[text]
        for row in rows:
            uid,runs,balls,conceded,bowled,wickets,not_out=row
            member=guild.get_member(uid)
            name=discord.utils.escape_markdown(member.display_name if member else str(uid))
            _,_,points=fantasy_raw_points([{"user_id":uid,"runs":runs,"balls_faced":balls,"runs_conceded":conceded,"balls_bowled":bowled,"wickets":wickets,"not_out":bool(not_out)}])
            line=f"\n• **{name}** — {runs} runs · {wickets} wickets · {points:.2f} fantasy points"
            if len(reports[-1])+len(line)>1800:
                reports.append(f"**Match {flow.match_no(current[2],f['id'])} — Raw Stats (continued)**")
            reports[-1]+=line
        for i,body in enumerate(reports):
            embed=discord.Embed(title=f"📊 Raw Stats Report — Match {flow.match_no(current[2],f['id'])}",description=body,color=discord.Color.from_rgb(55,150,255))
            await self.upsert(guild,season,f"stats:{f['id']}:{i}",report,None,embed=embed)
        for metric in ("highest","wickets","fantasy"):
            self.store.enqueue(guild.id,season,metric,str(message.id),{"competition":key})
        return f"Imported {len(rows)} players and posted report"

    async def leaderboard(self,guild,season,metric,competition):
        from .lb import LeaderboardView, METRICS, LAST_GATE_METRICS
        cog=self.bot.get_cog("LeaderboardCog")
        if cog is None:
            raise planner.PlanError("Leaderboard module unavailable.")
        if competition not in comps.catalog(self.bot.db,guild.id):
            raise planner.PlanError("Stats competition is archived.")
        view=LeaderboardView(cog,SimpleNamespace(guild=guild,author=guild.me),modern_background=True)
        try:
            view.competition=competition
            view.metrics=LAST_GATE_METRICS if competition==comps.GATE else METRICS
            view.category={"highest":"Batting","wickets":"Bowling","fantasy":"Fantasy Points"}[metric]
            view.metric_key=metric
            view.metric_label=flow.FEATURES[metric]
            view.page=0
            view.rows_by_user=cog._rows(guild.id,competition)
            view.fielding_by_user=cog._fielding_rows(guild.id,competition)
            view.batter_impact_by_user=cog._batter_impact_rows(guild.id,competition)
            view._rebuild_items()
            _,card=await view.make_payload()
        finally:
            view.stop()
        if card is None:
            raise planner.PlanError("Expected a leaderboard image.")
        channel=self.channel(guild,metric)
        await self.upsert(guild,season,f"lb:{competition}:{metric}",channel,
                          f"**{comps.label(self.bot.db,guild.id,competition)} — {flow.FEATURES[metric].upper()}**",card)
        return f"Updated {flow.FEATURES[metric]} using the +lb renderer"
