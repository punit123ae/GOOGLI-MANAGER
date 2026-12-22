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
import hashlib
import os
import sqlite3
import sys
import time
from types import SimpleNamespace

import discord
from cogs.tournaments import tournament_flow as flow, tournament_planner as planner
from cogs.shared.brand import display_brand
from cogs.tournaments import competitions as comps
from cogs.tournaments import comp_settings
from cogs.tournaments import tournament_winner as winner
from cogs.standings import ranking
from cogs.rendering import points_table_designs as designs

NONE = discord.AllowedMentions.none()
TRUSTED_STATS_AUTHOR = 753191385296928808
RAW_MARKER = "Raw statistics of the match:"


def norm(value):
    return " ".join(str(value).split()).casefold()


def team_locations(guild_id):
    """Use only existing approved team roles and configured home stadiums."""
    from cogs.tournaments.groups import connect_group_db, TEAM_DB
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
    from cogs.tournaments.groups import VS_EMOJI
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


def team_logos(guild_id, names=None):
    """Read saved, approved logos one at a time and return tiny PNGs for tables."""
    try:
        from cogs.statistics.lb import _team_db_path
        path=_team_db_path()
        if path is None:
            return {}
        wanted = {norm(n) for n in names} if names is not None else None
        output = {}
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro",uri=True,timeout=3)) as db:
            if "logo_data" not in {r[1] for r in db.execute("PRAGMA table_info(registered_teams)")}:
                return {}
            rows = db.execute(
                "SELECT id,name FROM registered_teams WHERE guild_id=? AND status='approved' "
                "AND length(logo_data) BETWEEN 1 AND ?",(int(guild_id),designs.MAX_SAVED_LOGO_BYTES))
            for team_id,name in rows:
                if wanted is not None and norm(name) not in wanted:
                    continue
                row = db.execute("SELECT logo_data FROM registered_teams WHERE id=? AND guild_id=?",
                                 (team_id,int(guild_id))).fetchone()
                if row:
                    thumb = designs.logo_thumbnail_bytes(row[0])
                    if thumb:
                        output[norm(name)] = thumb
        return output
    except (OSError, sqlite3.Error, ValueError):
        return {}


_logo_retry_after = {}


async def load_team_logos(bot, guild, names):
    """Also recover URL-only registrations using the existing guarded teaminfo downloader."""
    logos = await asyncio.to_thread(team_logos, guild.id, names)
    teams = bot.get_cog("TeamRegistration") if hasattr(bot, "get_cog") else None
    if not teams or not hasattr(teams, "_team_logo_bytes") or not hasattr(teams, "db"):
        return logos
    wanted = {norm(n) for n in names} - logos.keys()
    if not wanted:
        return logos
    try:
        missing = [r for r in teams.db.execute(
            "SELECT id,name,logo_url,logo_data,approval_channel_id,approval_message_id FROM registered_teams "
            "WHERE guild_id=? AND status='approved' AND (logo_data IS NULL OR length(logo_data)=0)",
            (guild.id,)) if norm(r["name"]) in wanted]
    except (sqlite3.Error, KeyError, IndexError, TypeError):
        return logos
    sem = asyncio.Semaphore(2)
    async def recover(row):
        key = (guild.id, row["id"], row["logo_url"])
        async with sem:
            if _logo_retry_after.get(key, 0) > time.monotonic():
                return
            try:
                payload = await teams._team_logo_bytes(SimpleNamespace(guild=guild), row)
                thumb = await asyncio.to_thread(designs.logo_thumbnail_bytes, payload) if payload else None
                if thumb:
                    logos[norm(row["name"])] = thumb
                    return
            except (OSError, sqlite3.Error, discord.HTTPException, ValueError):
                pass
            if len(_logo_retry_after) >= 512:
                _logo_retry_after.pop(next(iter(_logo_retry_after)), None)
            _logo_retry_after[key] = time.monotonic() + 300
    # Never hold +points for a long series of expired external URLs.
    try:
        await asyncio.wait_for(asyncio.gather(*(recover(r) for r in missing)), timeout=12)
    except asyncio.TimeoutError:
        pass
    return logos


async def point_pages(bot,guild,plan,stage_id=None):
    mod=points_module(bot)
    pages=[]
    logos=None
    for stage in plan["stages"]:
        if stage_id is not None and stage["id"]!=stage_id:
            continue
        method=planner.table_method(stage)
        if method==ranking.TIEBREAK and designs.CLASSIC_NORMAL:
            for group,part,label,rows in flow.table_pages(stage,mod.MAX_ROWS):
                buf=await asyncio.to_thread(mod.make_table_image,label,rows,display_brand(guild),rank_offset=part*mod.MAX_ROWS)
                pages.append((stage,group,part,label,buf.getvalue()))
            continue
        # The background follows the stage's ranking method; exactly 10 positions per page.
        design=designs.design_for(method)
        if logos is None:
            names={t for st in plan["stages"] if st["kind"]=="league" and
                   (stage_id is None or st["id"]==stage_id) for t in (st["entrants"] or [])}
            logos=await load_team_logos(bot,guild,names)
        for group,part,label,rows in flow.table_pages(stage,designs.ROWS_PER_PAGE):
            rows=[dict(r,logo=logos.get(norm(r["team_name"]))) for r in rows]
            buf=await asyncio.to_thread(designs.render,design,label,rows,rank_offset=part*designs.ROWS_PER_PAGE)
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
        # Distinct tournament competitions must not silently mix player totals,
        # even when two display labels resolve to the same legacy catalog alias.
        active=self.cog.store.current(guild.id)
        if active:
            name=stage["competition"].casefold()
            for other in {s["competition"] for s in active[2]["stages"] if s["competition"].casefold()!=name}:
                other_key=self.store.get(guild.id,"competition:"+other.casefold())
                if other_key is None:
                    other_key=comps.resolve(self.bot.db,guild.id,other)
                    if other_key is None and other.casefold()=="main league":
                        other_key=comps.MAIN
                if other_key==chosen:
                    raise planner.PlanError(f"{stage['competition']} and {other} share a stats competition. Map them to distinct competitions in +auto → Channels.")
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
        if feature=="winner_scan":
            return await self.scan_winner(guild,season,plan,payload)
        if feature=="winner":
            return await self.apply_winner(guild,season,job,payload)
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
                from cogs.tournaments.tournament_admin import PostedScheduleView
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
            evidence=f.get("result_evidence")
            if evidence and evidence["winner"]==f["winner"]:
                url=winner.evidence_link(guild.id,evidence["channel"],evidence["source"])
                loser=f["b"] if f["winner"]==f["a"] else f["a"]
                content=f"# __Match {flow.match_no(plan,f['id'])}__\n**{f['winner']} vs {loser}**\n\n> ***[{f['winner']}]({url}) {evidence['margin']}***"
            await self.upsert(guild,season,"result:"+f["id"],channel,content)
            return f"Result published in {channel.mention}"
        if feature=="points":
            pages=await point_pages(self.bot,guild,plan,payload["stage"])
            if not pages:
                return "No group table for knockout stage"
            channel=self.channel(guild,"points")
            for st,g,part,label,data in pages:
                await self.upsert(guild,season,f"points:{st['id']}:{g}:{part}",channel,
                                  f"**{st['competition']} · {st['name']} · Group {label}** · {planner.table_ranking_label(st)}",
                                  discord.File(BytesIO(data),filename=f"points_{st['id']}_{g}_{part}.png"))
            return f"Updated {len(pages)} branded points image(s)"
        if feature in ("highest","wickets","fantasy"):
            return await self.leaderboard(guild,season,feature,payload["competition"])
        raise planner.PlanError("Unknown feature")

    async def scorecard_candidates(self,guild,season,plan,channel_id,created_at):
        _,stadiums=await asyncio.to_thread(team_locations,guild.id)
        released=dict(self.store.released(guild.id,season,channel_id))
        rounds={(s["id"],r) for s,r in flow.current_rounds(plan)}
        return [(stage,f) for stage in plan["stages"] for f in stage["fixtures"]
                if f["winner"] is None and (stage["id"],f["round"]) in rounds
                and released.get(f["id"])==channel_id
                and stadiums.get(norm(f["a"]))==channel_id
                and 0 < self.store.released_at(guild.id,season,f["id"]) <= created_at]

    async def scorecard_source(self,guild,payload):
        channel=guild.get_channel(payload["channel"])
        if not isinstance(channel,discord.TextChannel):
            raise planner.PlanError("Scorecard stadium no longer exists.")
        message=await channel.fetch_message(payload["source"])
        if message.guild.id!=guild.id or message.channel.id!=channel.id or message.id!=payload["source"]:
            raise planner.PlanError("Scorecard source changed.")
        images=winner.direct_scorecard_images(message)
        if not images or len(images)>2:
            raise planner.PlanError("Expected a trusted Result Scorecard with one or two direct images.")
        return message,images

    async def scan_winner(self,guild,season,plan,payload):
        message,images=await self.scorecard_source(guild,payload)
        candidates=await self.scorecard_candidates(guild,season,plan,message.channel.id,message.created_at.timestamp())
        if not candidates:
            return "No unfinished released match for this scorecard"
        key=os.getenv("OCR_SPACE_API_KEY")
        reader=self.bot.get_cog("AutoResults")
        if not key or reader is None:
            raise planner.PlanError("Scorecard OCR unavailable; configure OCR_SPACE_API_KEY and the result reader.")
        matches=[]
        async with reader._new_session() as session:
            for url,filename,identity in images:
                body=await reader._download(session,url)
                if not body:
                    raise planner.PlanError("Scorecard image unavailable; inspect manually or retry.")
                parsed=await reader._ocr(session,key,body,filename)
                if not parsed:
                    raise planner.PlanError("Scorecard OCR failed; inspect manually or retry.")
                result=winner.identify_scorecard(parsed,candidates)
                if result:
                    matches.append((*result,hashlib.sha256(body).hexdigest(),identity))
        if len(matches)!=1:
            raise planner.PlanError("Could not uniquely verify both teams and the explicit winner/margin. Record result manually.")
        stage,f,winning,losing,margin,digest,identity=matches[0]
        fresh=self.cog.store.current(guild.id)
        if not fresh or fresh[0]!=season or self.store.mode(guild.id,"winner")=="stopped":
            return "Tournament or winner mode changed"
        if not any(x["id"]==f["id"] for _,x in await self.scorecard_candidates(
                guild,season,fresh[2],message.channel.id,message.created_at.timestamp())):
            return "Match no longer eligible"
        if not self.store.reserve_scorecard(guild.id,season,f["id"],message.id,digest):
            return "Scorecard was previously used; no duplicate result"
        self.store.enqueue(guild.id,season,"winner",f"{f['id']}:{message.id}",
                           dict(payload,fixture=f["id"],winner=winning,loser=losing,margin=margin,digest=digest,image=identity))
        self.cog.wake.set()
        return f"Detected {winning} {margin}; winner mode controls official recording"

    async def apply_winner(self,guild,season,job,payload):
        message,images=await self.scorecard_source(guild,payload)
        if payload["image"] not in {i[2] for i in images}:
            raise planner.PlanError("Scorecard image changed; review manually.")
        if not self.store.scorecard_reserved(guild.id,season,payload["fixture"],message.id,payload["digest"]):
            raise planner.PlanError("Scorecard evidence was not verified.")
        current=self.cog.store.current(guild.id)
        if not current or current[0]!=season:
            return "Tournament changed"
        _,revision,plan=current
        if not any(f["id"]==payload["fixture"] for _,f in await self.scorecard_candidates(
                guild,season,plan,message.channel.id,message.created_at.timestamp())):
            return "Match no longer eligible; no result overwritten"
        stage,f=planner.find_match(plan,payload["fixture"])
        if {payload["winner"],payload["loser"]}!={f["a"],f["b"]}:
            raise planner.PlanError("Scorecard teams no longer match.")
        mode=self.store.mode(guild.id,"winner")
        if mode=="stopped":
            return "Winner detection stopped"
        if mode=="approval" and not payload.get("approved"):
            self.store.defer_approval(job)
            return "Awaiting winner approval"
        planner.record_result(plan,f["id"],"a" if f["a"]==payload["winner"] else "b")
        f["result_evidence"]={k:payload[k] for k in ("winner","margin","source","channel")}
        f["flow_event"]={"revision":revision+1,"features":[k for k in ("results","points") if self.store.mode(guild.id,k)!="stopped"]}
        self.cog.store.save(guild.id,season,revision,plan)
        self.cog.wake.set()
        return f"Official result saved: {f['winner']} {payload['margin']}"

    async def import_stats(self,guild,season,stage,f,payload):
        from cogs.statistics.stats import parse_raw_stats
        from cogs.statistics.lb import _team_rosters
        cog=self.bot.get_cog("Stats")
        if cog is None:
            raise planner.PlanError("Stats module unavailable.")
        key=self.stats_competition(guild,stage)
        try:
            comp_settings.require(self.bot.db, guild.id, key)
        except comp_settings.NotConfigured as exc:
            raise planner.PlanError(str(exc)) from exc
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
        report=self.channel(guild,"stats")
        prior=cog.db.execute("SELECT guild_id,competition,imported_by FROM stats_imports WHERE source_message_id=?",(message.id,)).fetchone()
        if prior and (prior[0]!=guild.id or prior[1]!=key):
            raise planner.PlanError("Source already imported into another competition; no duplicate import.")
        if not prior:
            snapshot=cog._match_team_snapshot(guild.id,[row[0] for row in rows])
            cog.store_import(message.id,guild.id,self.bot.user.id,key,rows,{}, {},snapshot)
        rpwr_note=await self.record_rpwr(guild,season,f,message.id,rows,rosters)
        text=(f"**Raw Stats Report — Match {flow.match_no(current[2],f['id'])}**\n"
              f"**Competition:** {comps.label(self.bot.db,guild.id,key)}\n"
              f"**Teams:** {f['a']} vs {f['b']}\n**Players:** {len(rows)} · {'Already imported; no duplicate saved' if prior else 'Imported'}\n"
              f"**Source:** [Raw statistics]({message.jump_url})\n"
              f"**Ranking statistics (RPWR/NRR):** {rpwr_note}\n"
              "**Catch scan:** Not included in automatic import.")
        from cogs.statistics.stats import fantasy_raw_points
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

    async def record_rpwr(self,guild,season,fixture,source,rows,rosters):
        """Store this match's team totals on the fixture so RPWR updates (idempotent, one source per match)."""
        a,b=fixture["a"],fixture["b"]
        ra,rb=rosters.get(a.casefold(),set()),rosters.get(b.casefold(),set())
        totals=ranking.match_totals(rows,lambda u:a if u in ra else b if u in rb else None)
        if totals is None:
            return "Incomplete batting/bowling data; RPWR/NRR unavailable for this match"
        for _ in range(3):
            current=self.cog.store.current(guild.id)
            if not current or current[0]!=season:
                return "Tournament changed; not recorded"
            _,revision,plan=current
            stage,f=planner.find_match(plan,fixture["id"])
            before=json.dumps(f.get("stats"),sort_keys=True)
            if not planner.record_stats(plan,f["id"],source,totals):
                return "Another source is already recorded for this match; not counted twice"
            if json.dumps(f.get("stats"),sort_keys=True)==before:
                return "Already recorded; not counted twice"
            if f["winner"] is not None and stage["kind"]=="league" and self.store.mode(guild.id,"points")!="stopped":
                f["flow_event"]={"revision":revision+1,"features":["points"]}
            try:
                self.cog.store.save(guild.id,season,revision,plan)
            except planner.PlanError:
                continue   # the plan changed meanwhile; re-read and retry
            self.cog.wake.set()
            return "Recorded"
        return "Could not record (tournament kept changing); import again to retry"

    async def leaderboard(self,guild,season,metric,competition):
        from cogs.statistics.lb import LeaderboardView
        cog=self.bot.get_cog("LeaderboardCog")
        if cog is None:
            raise planner.PlanError("Leaderboard module unavailable.")
        if competition not in comps.catalog(self.bot.db,guild.id):
            raise planner.PlanError("Stats competition is archived.")
        try:
            comp_settings.require(self.bot.db, guild.id, competition)
        except comp_settings.NotConfigured as exc:
            raise planner.PlanError(str(exc)) from exc
        ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(id=0, name="Leaderboard", display_avatar=None))
        view = LeaderboardView(cog, ctx, competition=competition, personal=False)
        try:
            view.category={"highest":"Batting","wickets":"Bowling","fantasy":"Fantasy Points"}[metric]
            view.metric_key={"highest":"runs","wickets":"wickets","fantasy":"fantasy"}[metric]
            view.metric_label=dict(view.metrics[view.category])[view.metric_key]
            view._rebuild_items()
            _,card=await view.make_payload()
        finally:
            view.stop()
        if card is None:
            raise planner.PlanError("Expected a leaderboard image.")
        channel=self.channel(guild,metric)
        await self.upsert(guild,season,f"lb:{competition}:{metric}",channel,
                          f"**{flow.FEATURES[metric].upper()}**\n{comps.label(self.bot.db,guild.id,competition)}",card)
        return f"Updated {flow.FEATURES[metric]} using the +lb renderer"
