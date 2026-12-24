"""One-command, independent tournament administration dashboard."""
from __future__ import annotations

from cogs.shared.prefix_store import prefix_for
import asyncio
from io import BytesIO
import sqlite3
import json
import logging
import time

import discord
from discord.ext import commands

from cogs.tournaments import tournament_planner as planner
from cogs.standings import ranking
from cogs.tournaments import comp_settings
from cogs.tournaments import competitions as comps
from cogs.tournaments import tournament_flow as flow
from cogs.tournaments import tournament_publish as publish
from cogs.tournaments import tournament_winner as winner
from cogs.shared.brand import display_brand
from cogs.admin.utility import is_real_bot_owner, has_command_whitelist

MENTIONS = discord.AllowedMentions.none()


class Cancelled(Exception):
    pass


def approved_teams(guild_id):
    # Read only: registered teams are reused, never modified by the planner.
    from cogs.tournaments.groups import get_approved_teams
    return [name for name, _ in get_approved_teams(guild_id)]


async def staff(bot, member, guild, channel_id):
    if guild is None or member is None:
        return False
    if is_real_bot_owner(bot, member.id):
        return True
    utility = bot.get_cog("Utility")
    if utility is not None:
        if not await utility.ordinary_command_allowed(guild.id,channel_id,member,"automation"):
            return False
        if has_command_whitelist(bot,guild.id,member,"automation"):
            return True
    return (guild.owner_id == member.id or
            getattr(getattr(member,"guild_permissions",None),"manage_guild",False))


def chunks(lines, limit=1800):
    output = []
    current = ""
    for line in lines:
        line = str(line)
        if len(current) + len(line) + 1 > limit and current:
            output.append(current)
            current = ""
        while len(line) > limit:
            output.append(line[:limit])
            line = line[limit:]
        current += ("\n" if current else "") + line
    if current:
        output.append(current)
    return output


class Session:
    def __init__(self, cog, interaction):
        self.cog = cog
        self.guild = interaction.guild
        self.member_id = interaction.user.id
        self.channel = interaction.channel
        self.channel_id = interaction.channel_id

    async def check_staff(self):
        member = self.guild.get_member(self.member_id)
        if member is None or not await staff(self.cog.bot, member, self.guild, self.channel_id):
            raise Cancelled("You no longer have permission to edit the tournament.")

    async def send(self, content=None, **kwargs):
        if content is not None and len(content)>1850 and not kwargs:
            for part in chunks(content.splitlines(),limit=1850):
                await self.channel.send(part,allowed_mentions=MENTIONS)
        else:
            await self.channel.send(content,allowed_mentions=MENTIONS,**kwargs)

    async def ask(self, prompt, parser=lambda v: v):
        while True:
            await self.check_staff()
            await self.send(prompt + "\nType `cancel` to stop.")
            def check(message):
                return (message.author.id == self.member_id and message.channel.id == self.channel_id
                        and message.guild is not None and message.guild.id == self.guild.id
                        and not message.author.bot)
            message = await self.cog.bot.wait_for("message", check=check, timeout=180)
            await self.check_staff()
            response = message.content.strip()
            if response.casefold() == "cancel":
                raise Cancelled("Cancelled. Nothing was saved.")
            try:
                return parser(response)
            except (ValueError, planner.PlanError) as exc:
                await self.send(f"Try again: {exc}")

    async def integer(self, prompt, low, high):
        def parse(raw):
            if not raw.isdecimal() or not low <= int(raw) <= high:
                raise ValueError(f"Enter a whole number between {low} and {high}.")
            return int(raw)
        return await self.ask(prompt, parse)

    async def confirm(self, prompt):
        reply = await self.ask(prompt + " Reply **CONFIRM** to save or **cancel** to discard.")
        if reply.casefold() != "confirm":
            raise Cancelled("Not confirmed. Nothing was saved.")
        await self.check_staff()


class TournamentAdmin(commands.Cog):
    def __init__(self, bot, store=None):
        self.bot = bot
        self.store = store or planner.TournamentStore()
        self.busy = set()
        self.flow = flow.FlowStore(self.store.path)
        self.publisher = publish.Publisher(self,self.flow)
        self.worker = None
        self.wake = asyncio.Event()

    async def cog_load(self):
        self.worker=asyncio.create_task(self._worker())

    def cog_unload(self):
        if self.worker:
            self.worker.cancel()

    async def _worker(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            self.wake.clear()
            for guild in self.bot.guilds:
                try:
                    await self.tick(guild)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logging.getLogger(__name__).exception("Tournament flow error for guild %s",guild.id)
            try:
                await asyncio.wait_for(self.wake.wait(),timeout=20)
            except asyncio.TimeoutError:
                pass

    async def tick(self,guild):
        active=self.store.current(guild.id)
        if not active:
            return
        sid,rev,plan=active
        for stage,rnd in flow.current_rounds(plan):
            self.publisher.schedule_jobs(guild.id,sid,stage,rnd)
            released=dict(self.flow.released(guild.id,sid))
            for f in stage["fixtures"]:
                if f["round"]==rnd and f["winner"] is None and f["id"] in released and self.flow.done(guild.id,sid,"schedule",f"{stage['id']}:{rnd}"):
                    self.flow.enqueue(guild.id,sid,"open",f["id"],{"fixture":f["id"]})
        # Result events are stored with the official result, so publication
        # can be reconstructed if the bot stops between saving and enqueueing.
        for stage in plan["stages"]:
            if stage["kind"]=="league" and stage["entrants"] and not any(f["winner"] for f in stage["fixtures"]):
                self.flow.enqueue(guild.id,sid,"points",f"{stage['id']}:initial",{"stage":stage["id"]})
            for f in stage["fixtures"]:
                event=f.get("flow_event")
                if event and f["winner"]:
                    for feature in event["features"]:
                        payload={"fixture":f["id"],"winner":f["winner"]} if feature=="results" else {"stage":stage["id"]}
                        key=f"{f['id']}:{event['revision']}" if feature=="results" else f"{stage['id']}:{event['revision']}"
                        self.flow.enqueue(guild.id,sid,feature,key,payload)
        # Refresh old leaderboard posts once with the corrected +lb metric,
        # retaining their message IDs and respecting each publication mode.
        for post_key in self.flow.leaderboard_posts(guild.id,sid):
            competition,metric=post_key[3:].rsplit(":",1)
            if metric in ("highest","wickets","fantasy"):
                self.flow.enqueue(guild.id,sid,metric,"metric-v2:"+competition,{"competition":competition})
        # Bound work per tick; a failed remote operation never loops blindly.
        for _ in range(15):
            fresh=self.store.current(guild.id)
            if not fresh or fresh[0]!=sid:
                break
            job=self.flow.claim(guild.id,sid)
            if not job:
                break
            if self.flow.mode(guild.id,job["feature"])=="stopped" and not json.loads(job["payload"]).get("manual"):
                self.flow.finish(job,"stopped","Mode stopped")
                continue
            try:
                note=await self.publisher.run(guild,sid,fresh[2],job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                note=str(exc) if isinstance(exc,planner.PlanError) else f"{type(exc).__name__}: operation failed; check permissions/configuration"
                self.flow.finish(job,"error",note)
            else:
                self.flow.finish(job,"done",note)
        # Approvals and failures are visible even without a log channel.
        channel=self.publisher.channel(guild,"approvals",required=False)
        if channel:
            for job in self.flow.rows(guild.id,sid,("approval","error"),limit=20):
                key=f"job-notice:{job['id']}:{job['state']}"
                if self.flow.post(guild.id,sid,key):
                    continue
                try:
                    payload=json.loads(job["payload"])
                    detail=(" · "+str(payload["winner"])+" "+payload.get("margin","")) if "winner" in payload else ""
                    if "source" in payload:
                        detail+=f" · [{'Scorecard' if flow.mode_feature(job['feature'])=='winner' else 'Raw statistics'}](https://discord.com/channels/{guild.id}/{payload['channel']}/{payload['source']})"
                    await self.publisher.upsert(guild,sid,key,channel,
                        f"**{flow.feature_label(job['feature'])} · {job['work_key']}**{detail}\n"
                        f"{'Awaiting approval' if job['state']=='approval' else 'Needs review'}: {job['note'] or 'Open +auto → Approvals.'}",
                        view=NoticeView(self,guild.id,sid,job["id"]) if job["state"]=="approval" else None)
                except discord.HTTPException:
                    break

    def manages_stadium(self,guild_id,channel_id):
        active=self.store.current(guild_id)
        return bool(active and self.flow.released(guild_id,active[0],channel_id))

    async def observe_scorecard(self,message):
        if not winner.direct_scorecard_images(message):
            return
        guild=message.guild
        if self.flow.mode(guild.id,"winner")=="stopped":
            return
        active=self.store.current(guild.id)
        if not active:
            return
        sid,_,plan=active
        try:
            candidates=await self.publisher.scorecard_candidates(guild,sid,plan,message.channel.id,message.created_at.timestamp())
            if candidates:
                self.flow.enqueue(guild.id,sid,"winner_scan",str(message.id),{"source":message.id,"channel":message.channel.id})
                self.wake.set()
        except (ValueError,sqlite3.Error,FileNotFoundError,AttributeError):
            return

    @commands.Cog.listener()
    async def on_message_edit(self,before,after):
        await self.observe_scorecard(after)

    @commands.Cog.listener()
    async def on_message(self,message):
        await self.observe_scorecard(message)
        guild=message.guild
        if guild is None or message.author.id!=publish.TRUSTED_STATS_AUTHOR or publish.RAW_MARKER not in (message.content or ""):
            return
        if all(self.flow.mode(guild.id,f)=="stopped" for f in ("stats","lock")):
            return
        active=self.store.current(guild.id)
        if not active:
            return
        sid,rev,plan=active
        try:
            from cogs.statistics.stats import parse_raw_stats
            from cogs.statistics.lb import _team_rosters
            _,stadiums=await asyncio.to_thread(publish.team_locations,guild.id)
            if message.channel.id not in stadiums.values():
                return
            released=self.flow.released(guild.id,sid,message.channel.id,unlinked=True)
            if not released:
                return
            rows=parse_raw_stats(message.content)
            rosters={v["name"].casefold():set(v["members"]) for v in _team_rosters(guild.id).values()}
            matched=flow.identify_fixture(plan,released,message.channel.id,[r[0] for r in rows],rosters)
            if not matched:
                return
            _,f=matched
            if stadiums.get(publish.norm(f["a"]))!=message.channel.id:
                return
            fresh=self.store.current(guild.id)
            if not fresh or fresh[:2]!=(sid,rev):
                return
            if not self.flow.bind_raw(guild.id,sid,f["id"],message.id,message.channel.id):
                return
            payload={"fixture":f["id"],"channel":message.channel.id,"source":message.id}
            self.flow.enqueue(guild.id,sid,"stats",f["id"],payload)
            if self.flow.mode(guild.id,"lock")!="stopped":
                legacy=self.bot.get_cog("AutoLock")
                delay=0
                if legacy:
                    row=legacy.db.execute("SELECT delay_seconds FROM autolock_channels WHERE guild_id=? AND channel_id=?",(guild.id,message.channel.id)).fetchone()
                    delay=max(0,int(row[0] or 0)) if row else 0
                self.flow.enqueue(guild.id,sid,"lock",f["id"],dict(payload,due=time.time()+delay))
            self.wake.set()
        except (ValueError,sqlite3.Error,FileNotFoundError):
            return

    @commands.command(name="automation", aliases=["auto"])
    @commands.guild_only()
    async def automation(self, ctx):
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            await ctx.send("**Permission required.** You need **Manage Server** to open the tournament dashboard.")
            return
        active = self.store.current(ctx.guild.id)
        await ctx.send(embed=self.dashboard(active,ctx.guild.id), view=Dashboard(self, ctx.author.id, ctx.guild.id),
                       allowed_mentions=MENTIONS)

    def dashboard(self,active,gid=None):
        title = active[2]["name"] if active else "Tournament manager"
        if active:
            plan = active[2]
            completed = sum(s["qualified"] is not None for s in plan["stages"])
            recorded = sum(f["winner"] is not None for s in plan["stages"] for f in s["fixtures"])
            total = sum(planner.fixture_count(s) for s in plan["stages"])
            description = f"**{len(plan['teams'])} teams · {len(plan['stages'])} stages**\n{completed} stages complete · {recorded}/{total} results recorded"
        else:
            description = "Select **Setup** to create a tournament. You will see the structure before anything is saved."
        embed=discord.Embed(title=title,description=description,color=0x346A80)
        if gid is not None:
            icons={"automatic":"🟢","approval":"🟡","stopped":"⚪"}
            mode_lines=[]
            for key,label in flow.FEATURES.items():
                mode=self.flow.mode(gid,key)
                mode_lines.append(f"{icons[mode]} **{label}** — {mode.title()}")
            embed.add_field(name="Automation modes",value="\n".join(mode_lines),inline=False)
            settings_lines=self.settings_lines(active,gid)
            if settings_lines:
                embed.add_field(name="Competition settings · change with +compsettings",
                                value="\n".join(settings_lines)[:1024],inline=False)
            if active:
                pending=self.flow.rows(gid,active[0],("approval","error"))
                embed.set_footer(text=f"{len(pending)} jobs awaiting approval/review · Modes first, then Setup or Schedule")
        return embed

    def settings_lines(self,active,gid):
        """One line per competition of the active tournament: its own ranking, fielding, format and points."""
        db=getattr(self.bot,"db",None)
        if not active or db is None:
            return []
        lines=[]
        for name in dict.fromkeys(st["competition"] for st in active[2]["stages"]):
            key=self.stats_key_for(gid,name)
            if key is None:
                continue
            st=comp_settings.get(db,gid,key)
            if not st.configured:
                lines.append(f"**{discord.utils.escape_markdown(name)}** — setup required in +compsettings")
                continue
            lines.append(f"**{discord.utils.escape_markdown(name)}** — {ranking.METHODS[st.ranking][0]} · "
                         f"Fielding {'on' if st.fielding_enabled else 'off'} · {st.format_label()} · "
                         f"W{st.win_points}/L{st.loss_points}")
        return lines

    async def run_session(self, interaction, action):
        gid = interaction.guild.id
        if gid in self.busy:
            await interaction.response.send_message("**Tournament is being edited.** Wait until the other staff member finishes.", ephemeral=True)
            return
        self.busy.add(gid)
        session = Session(self, interaction)
        try:
            await interaction.response.defer(ephemeral=True)
            await interaction.followup.send("Continue in this channel and answer each setup question in order.", ephemeral=True)
            await action(session)
        except Cancelled as exc:
            await session.send(str(exc))
        except asyncio.TimeoutError:
            await session.send("Session expired. No changes were saved.")
        except (planner.PlanError, FileNotFoundError, sqlite3.Error) as exc:
            # Avoid disclosing local database details.
            text = str(exc) if isinstance(exc, planner.PlanError) else "Tournament or team storage could not be read. Please check with the bot administrator."
            await session.send(text)
        finally:
            self.busy.discard(gid)

    async def setup_flow(self, s):
        gid = s.guild.id
        previous = self.store.current(gid)
        expected = previous[:2] if previous else None
        title = await s.ask("**1 · Tournament name**", lambda v: planner.checked_label(v, "Tournament"))
        roster = await asyncio.to_thread(approved_teams, gid)
        if len(roster)<2:
            raise planner.PlanError("Register and approve at least two teams before setup.")
        for part in chunks([f"{i}. {name}" for i,name in enumerate(roster,1)]):
            await s.send(part)
        def select_teams(raw):
            if raw.casefold() == "all":
                chosen = roster
            else:
                try:
                    indices = [int(v.strip()) for v in raw.split(",")]
                    if not all(1 <= i <= len(roster) for i in indices):
                        raise ValueError
                except ValueError:
                    raise ValueError("Select team numbers separated by commas, or type all.") from None
                chosen = [roster[i-1] for i in indices]
            if not 2 <= len(chosen) <= planner.MAX_TEAMS:
                raise ValueError(f"Select 2–{planner.MAX_TEAMS} teams.")
            return planner.unique_names(chosen)
        teams = await s.ask("**2 · Teams and seed order**\nType `all` or comma-separated team numbers in your desired seed order.", select_teams)
        specs = []
        while len(specs) < planner.MAX_STAGES:
            index = len(specs)+1
            competition = await s.ask(f"**Stage {index} · Competition name**\nUse the same competition name for related stages. Example: Main League or The Last Gate.",
                                      lambda v: planner.checked_label(v,"Competition"))
            name = await s.ask("Stage name (such as Group Stage, Playoffs or Final).",
                               lambda v: planner.checked_label(v,"Stage"))
            available = [("all",len(teams),"All selected teams"),("subset",0,"Choose specific teams")]
            if specs:
                existing = planner.validate_plan(title,teams,specs)
                for stage in existing["stages"]:
                    for route, count in (("qualified",stage["qualifiers"]),("eliminated",stage["count"]-stage["qualifiers"])):
                        if count >= 2:
                            available.append(([stage["id"],route],count,f"{stage['competition']} / {stage['name']} — {route} ({count})"))
            source_choice = await s.integer("**Entrants:**\n" + "\n".join(f"{i}. {entry[2]}" for i,entry in enumerate(available,1)),1,len(available))
            source,count,_ = available[source_choice-1]
            if source == "subset":
                for part in chunks([f"{i}. {team}" for i,team in enumerate(teams,1)]):
                    await s.send(part)
                def subset(raw):
                    try:
                        picks=[int(v.strip()) for v in raw.split(",")]
                    except ValueError:
                        raise ValueError("Enter comma-separated team numbers.") from None
                    if len(picks)<2 or len(set(picks))!=len(picks) or not all(1<=v<=len(teams) for v in picks):
                        raise ValueError("Choose at least 2 distinct team numbers.")
                    return [teams[i-1] for i in picks]
                selected=await s.ask("Select your competition's team numbers in seed order.",subset)
                source={"teams":selected}
                count=len(selected)
            format_choice = await s.integer("**Format:**\n1. League / groups (round robin)\n2. Knockout (single elimination to a champion)",1,2)
            kind = "league" if format_choice == 1 else "knockout"
            spec = {"competition":competition,"name":name,"source":source,"kind":kind}
            if kind == "league":
                groups = await s.integer(f"How many groups for {count} teams? Enter 1 for a single league table.",1,count//2)
                legs = await s.integer("How many times should each pair meet? (1 or 2)",1,2)
                top = await s.integer("How many teams qualify **per group**?",1,count//groups)
                spec.update(groups=groups,legs=legs,top=top)
                same=next((x["ranking"] for x in specs if x["competition"].casefold()==competition.casefold() and "ranking" in x),None)
                db = getattr(self.bot, "db", None)
                key = self._setup_stats_key(gid, competition, previous) if db is not None else None
                if key:
                    saved = comp_settings.get(db, gid, key)
                    if saved.configured:
                        same = saved.ranking
                if same is None:
                    def pick_ranking(raw):
                        choice={"1":ranking.TIEBREAK,"2":ranking.RPWR,"3":ranking.NRR}.get(raw.strip())
                        if choice is None:
                            raise ValueError("Enter 1, 2 or 3.")
                        return choice
                    same=await s.ask("**Ranking method for this competition:**\n1. Tie Breakers — existing system\n"
                                     "2. RPWR — Runs Per Wicket Ratio (after points)\n3. NRR — Net Run Rate (after points)",pick_ranking)
                spec["ranking"]=same
            def parse_date(raw):
                if raw.casefold() == "none":
                    return None
                return planner.date.fromisoformat(raw).isoformat()
            start = await s.ask("Start date (YYYY-MM-DD), or `none` for numbered rounds without dates.",parse_date)
            spec["start"] = start
            spec["interval"] = await s.integer("Days between rounds?",1,30) if start else 1
            try:
                preview = planner.validate_plan(title,teams,[*specs,spec])
            except planner.PlanError as exc:
                await s.send(f"Stage not added: {exc}\nPlease configure it again.")
                continue
            specs.append(spec)
            if len(specs) == planner.MAX_STAGES:
                break
            more = await s.integer(f"Stage {index} added.\n1. Add another stage/competition\n2. Preview whole tournament",1,2)
            if more == 2:
                break
        preview = planner.validate_plan(title,teams,specs)
        planner.refresh(preview)
        image = await asyncio.to_thread(planner.structure_image,preview,display_brand(s.guild))
        await s.send("**Review your tournament structure**\nThe first stages get fixtures immediately; dependent stages will be scheduled after qualification. The initial team order is the seed order. Groups are balanced automatically, and tied qualifying teams need staff confirmation.",
                     file=discord.File(image,filename="tournament-structure.png"))
        for part in chunks([f"**Stage {st['id']} · {st['competition']} / {st['name']}** — {st['count']} teams, {planner.fixture_count(st)} matches, {st['qualifiers']} advance" for st in preview["stages"]]):
            await s.send(part)
        assignment_lines = []
        for stage in preview["stages"]:
            assignment_lines.append(f"**{stage['competition']} · {stage['name']}**")
            if stage["entrants"] is None:
                assignment_lines.append("Entrants will be assigned after qualification.")
            else:
                for group,pool in enumerate(stage["pools"],1):
                    assignment_lines.append(f"Group {flow.group_name(group)}: {', '.join(pool)}")
                if stage.get("bye_teams"):
                    assignment_lines.append("Preliminary byes: " + ", ".join(stage["bye_teams"]))
                if not stage["pools"]:
                    assignment_lines.append(f"{len(stage['entrants'])} entrants · {len(stage['fixtures'])} first-round matches")
        for part in chunks(assignment_lines):
            await s.send(part)
        rank_lines = [f"Ranking · {c}: {ranking.METHODS[m][0]}" for c,m in
                      {st["competition"]:planner.stage_method(st) for st in preview["stages"] if st["kind"]=="league"}.items()]
        if rank_lines:
            await s.send("\n".join(rank_lines))
        warning = " This makes the new tournament active; the previous tournament remains stored." if previous else ""
        await s.confirm("Ready to create the tournament and link or create its statistics competitions?" + warning)
        # Re-read the actual registry after the long wizard and confirmation.
        # A deleted/renamed team cannot silently become an unregistered entrant.
        fresh_roster=await asyncio.to_thread(approved_teams,gid)
        if not set(teams)<=set(fresh_roster):
            raise planner.PlanError("Approved teams changed during setup. Start Setup again with the current registered teams.")
        await s.check_staff()
        active = self.store.current(gid)
        if (active[:2] if active else None) != expected:
            raise planner.PlanError("The active tournament changed. Open setup again.")
        # Bind the same statistics competition used by +as, +lb and +compsettings
        # by its stable catalog key. Create new named competitions only after
        # explicit tournament confirmation; never rename or erase old records.
        db=getattr(self.bot,"db",None)
        linked = {}
        notices = []
        previous_links = self._stats_links(gid, previous[2]) if previous and db is not None else None
        if db is not None:
            names={st["competition"].casefold():st["competition"] for st in preview["stages"]}
            for name in names.values():
                try:
                    key=self._setup_stats_key(gid,name,previous)
                    if key is None:
                        archived=comps.resolve(db,gid,name,archived=True)
                        if archived:
                            raise planner.PlanError("Competition is archived; restore or map it in Channels.")
                        key=comps.create(db,gid,name)
                    if key in linked.values():
                        raise planner.PlanError("Another tournament competition uses this stats key; choose a distinct mapping.")
                    linked[name]=key
                    method=next((planner.stage_method(st) for st in preview["stages"] if st["competition"].casefold()==name.casefold() and st["kind"]=="league"),None)
                    saved=comp_settings.get(db,gid,key)
                    if saved.configured:
                        planner.set_table_ranking(preview, name, saved.ranking)
                    elif method:
                        # A wizard ranking choice can seed the editor; it cannot confirm catches setup.
                        comp_settings.update(db, gid, key, getattr(s, "user_id", None), ranking=method)
                    if (saved.win_points,saved.loss_points)!=(comp_settings.DEFAULT_WIN,comp_settings.DEFAULT_LOSS):
                        # This competition already has its own points scheme: new stages use it.
                        planner.set_points(preview, name, saved.win_points, saved.loss_points)
                except (sqlite3.Error,ValueError,ranking.RankingError,planner.PlanError) as exc:
                    notices.append(f"Competition **{name}** needs review in +auto → Channels before importing statistics: {exc}")
            preview["stats_competitions"] = {label: linked.get(name) for label, name in names.items()}
        self.store.create(gid, preview, expected=expected, previous_links=previous_links)
        for notice in notices:
            await s.send(notice)
        if linked:
            await s.send("**Linked statistics competitions:** "+", ".join(f"{n} → {comps.label(db,gid,k)}" for n,k in linked.items()))
            if any(not comp_settings.get(db, gid, key).configured for key in linked.values()):
                await s.send("Run +compsettings to confirm ranking and catches for each new competition before importing statistics.")
        self.wake.set()
        await s.send("Tournament created! Open `+auto` or use the existing tournament commands.")

    def _stats_links(self, guild_id, plan):
        if "stats_competitions" in plan:
            return dict(plan["stats_competitions"])
        return {name.casefold(): self.stats_key_for(guild_id, name, plan=plan, archived=True)
                for name in dict.fromkeys(stage["competition"] for stage in plan["stages"])}

    def _setup_stats_key(self, guild_id, competition, previous):
        name = competition.casefold()
        if previous and any(stage["competition"].casefold() == name for stage in previous[2]["stages"]):
            return self.stats_key_for(guild_id, competition, plan=previous[2])
        db = self.bot.db
        return comps.resolve(db, guild_id, competition) or (comps.MAIN if name == "main league" else None)

    def stats_key_for(self,guild_id,competition, *, plan=None, historical=False, archived=False):
        """The stats competition a tournament competition is mapped to, or None."""
        db=getattr(self.bot,"db",None)
        if db is None:
            return None
        if plan is None:
            active = self.store.current(guild_id)
            plan = active[2] if active else {}
        name = competition.casefold()
        if "stats_competitions" in plan:
            chosen = plan["stats_competitions"].get(name)
        else:
            recorded = self._recorded_stats_keys(db, guild_id, plan, name)
            if recorded or historical:
                chosen = next(iter(recorded)) if len(recorded) == 1 else None
            else:
                chosen = self.flow.get(guild_id, "competition:" + name)
                if chosen is None:
                    chosen = comps.resolve(db, guild_id, competition, archived=archived)
                    if chosen is None and name == "main league":
                        chosen = comps.MAIN
        return chosen if chosen in comps.catalog(db,guild_id,archived=archived) else None

    @staticmethod
    def _recorded_stats_keys(db, guild_id, plan, name):
        sources = {fixture["stats"]["source"] for stage in plan.get("stages", []) if stage["competition"].casefold() == name
                   for fixture in stage["fixtures"] if fixture.get("stats")}
        if not sources or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stats_imports'").fetchone():
            return set()
        return {row[0] or comps.MAIN for source in sources for row in db.execute(
            "SELECT competition FROM stats_imports WHERE guild_id=? AND source_message_id=?", (guild_id, source))}

    def apply_points(self,guild_id,key,win,loss,*,competition=None,season=None):
        """Push a competition's win/loss points into its tournament league stages that have not
        qualified teams yet (completed stages and qualification never change). Returns stage labels."""
        for _ in range(3):
            active=self.store.current(guild_id)
            if not active:
                if season is not None:
                    raise planner.PlanError("The tournament changed. Run +compsettings again.")
                return []
            sid,revision,plan=active
            if season is not None and sid != season:
                raise planner.PlanError("The tournament changed. Run +compsettings again.")
            changed=[]
            for name in dict.fromkeys(st["competition"] for st in plan["stages"]):
                matches = (name.casefold() == competition.casefold() if competition is not None
                           else key is not None and self.stats_key_for(guild_id,name,plan=plan)==key)
                if matches:
                    changed+=planner.set_points(plan,name,win,loss)
            if not changed:
                return []
            try:
                self.store.save(guild_id,sid,revision,plan)
            except planner.PlanError:
                continue
            for stage_id in changed:
                self.flow.enqueue(guild_id,sid,"points",f"{stage_id}:{revision+1}:points",{"stage":stage_id})
            self.wake.set()
            return [f"{plan['stages'][i-1]['competition']} / {plan['stages'][i-1]['name']}" for i in changed]
        raise planner.PlanError("The tournament kept changing; try again.")

    def apply_ranking(self,guild_id,key,method,*,competition=None,season=None):
        """Update the mapped tournament's ranking and finalized table designs.
        An explicit competition/season also supports older, unmapped tournaments.
        Official completed standings and qualification remain unchanged."""
        for _ in range(3):
            active=self.store.current(guild_id)
            if not active:
                if season is not None:
                    raise planner.PlanError("The tournament changed. Run +compsettings again.")
                return []
            sid,revision,plan=active
            if season is not None and sid != season:
                raise planner.PlanError("The tournament changed. Run +compsettings again.")
            changed=[]
            for name in dict.fromkeys(st["competition"] for st in plan["stages"]):
                matches = (name.casefold() == competition.casefold() if competition is not None
                           else key is not None and self.stats_key_for(guild_id,name,plan=plan)==key)
                if matches:
                    changed+=planner.set_table_ranking(plan,name,method)
            if not changed:
                return []
            try:
                self.store.save(guild_id,sid,revision,plan)
            except planner.PlanError:
                continue
            for stage_id in changed:
                self.flow.enqueue(guild_id,sid,"points",f"{stage_id}:{revision+1}:ranking",{"stage":stage_id})
            self.wake.set()
            return [f"{plan['stages'][i-1]['competition']} / {plan['stages'][i-1]['name']}" for i in changed]
        raise planner.PlanError("The tournament kept changing; try again.")

    def require_active(self,gid):
        active = self.store.current(gid)
        if not active:
            raise planner.PlanError("Create a tournament using Setup first.")
        return active

    async def result_picker(self,interaction,correction=False):
        try:
            sid,revision,plan = self.require_active(interaction.guild.id)
        except planner.PlanError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)
            return
        pending = [(stage,f) for stage in plan["stages"] for f in stage["fixtures"] if (planner.can_correct(plan,stage,f) if correction else f["winner"] is None)]
        if not pending:
            await interaction.response.send_message("There are no safely correctable results." if correction else "There are no pending matches.",ephemeral=True)
            return
        view = MatchPicker(self,interaction.user.id,interaction.guild.id,sid,revision,pending,correction)
        await interaction.response.send_message(view.caption(),view=view,ephemeral=True)

    async def tie_flow(self,s):
        sid,revision,plan = self.require_active(s.guild.id)
        waiting = [st for st in plan["stages"] if planner.stage_state(st) == "Waiting for tie-break confirmation"]
        if not waiting:
            raise planner.PlanError("No stages require tie-break confirmation.")
        stage = waiting[await s.integer("Choose a stage:\n" + "\n".join(f"{i}. {st['competition']} / {st['name']}" for i,st in enumerate(waiting,1)),1,len(waiting))-1]
        group = await s.integer(f"Which group? (1–{stage['groups']})",1,stage["groups"])
        rows = planner.standings(stage,group)
        metric=planner.metric_method(stage)
        use_rpwr=metric is not None
        reasons=planner.waiting_reason(stage)
        if reasons:
            await s.send("**Why this stage is waiting**\n"+"\n".join(f"• {r}" for r in reasons))
        for part in chunks([f"{i}. {r['team']} — {r['points']} points"+(f" · {ranking.METHODS[metric][0]} {ranking.display_metric(metric,r[metric])}" if use_rpwr else "") for i,r in enumerate(rows,1)]):
            await s.send(part)
        def rank(raw):
            try:
                numbers = [int(v.strip()) for v in raw.split(",")]
            except ValueError:
                raise ValueError("Enter the team numbers in ranking order, separated by commas.") from None
            if sorted(numbers) != list(range(1,len(rows)+1)):
                raise ValueError("Include every listed team exactly once.")
            names = [rows[n-1]["team"] for n in numbers]
            # Validate before the confirmation without mutating the current plan.
            import copy
            planner.resolve_tie(copy.deepcopy(plan),stage["id"],group,names)
            return names
        ordered = await s.ask("Enter the team numbers in final ranking order using your official tiebreak rules. Only teams level on points"+(" and RPWR" if use_rpwr else "")+" may be reordered.",rank)
        await s.confirm("Confirm group order: " + " → ".join(ordered))
        planner.resolve_tie(plan,stage["id"],group,ordered)
        self.store.save(s.guild.id,sid,revision,plan)
        self.flow.enqueue(s.guild.id,sid,"points",f"{stage['id']}:{revision+1}",{"stage":stage["id"]})
        self.wake.set()
        await s.send("Tie-break order saved. Eligible next stages are updated.")

    async def reset_flow(self,s):
        """Delete this server's tournament and automation data after typed confirmation."""
        await s.check_staff()
        counts=self.flow.reset_summary(s.guild.id)
        if not counts["seasons"] and not any(counts[t] for t in self.flow.RESET_TABLES):
            raise planner.PlanError("There is no tournament or automation data to reset.")
        await s.send("**Reset Automation** will permanently delete for **this server only**:\n"
                     f"• tournament setup, competitions, stages, fixtures and recorded results ({counts['seasons']} tournament record(s))\n"
                     f"• automation modes, channels and competition mappings ({counts['planner_flow_config']} setting(s))\n"
                     f"• pending approvals and scheduled tasks ({counts['planner_flow_jobs']} job(s))\n"
                     f"• saved message references and released matches ({counts['planner_flow_posts']+counts['planner_flow_release']+counts['planner_flow_raw']+counts['planner_flow_scorecards']} record(s))\n"
                     "**Kept:** player statistics, registered teams, team roles, home stadiums, and other servers.\n"
                     "Messages already posted in Discord are not deleted.")
        reply=await s.ask("Type **RESET** to delete this data or **cancel** to keep everything.")
        if reply.strip()!="RESET":
            raise Cancelled("Not confirmed. Nothing was deleted.")
        await s.check_staff()
        await asyncio.to_thread(self.flow.reset,s.guild.id)
        await s.send("Automation has been reset. Use **Setup** on the `+auto` dashboard to start a fresh tournament.")

    async def map_competition(self,s):
        from cogs.tournaments import competitions as comps
        season,_,plan=self.require_active(s.guild.id)
        names=list(dict.fromkeys(st["competition"] for st in plan["stages"]))
        values=comps.catalog(self.bot.db,s.guild.id)
        keys=list(values)
        if not keys:
            raise planner.PlanError("No active statistics competitions.")
        idx=await s.integer("Choose tournament competition:\n"+"\n".join(f"{i}. {n}" for i,n in enumerate(names,1)),1,len(names))
        target=await s.integer("Choose existing stats competition:\n"+"\n".join(f"{i}. {values[k]}" for i,k in enumerate(keys,1)),1,len(keys))
        await s.confirm(f"Map {names[idx-1]} to {values[keys[target-1]]}?")
        sid,revision,current=self.require_active(s.guild.id)
        name=names[idx-1].casefold()
        if sid != season or not any(st["competition"].casefold()==name for st in current["stages"]):
            raise planner.PlanError("Tournament changed. Open Channels again.")
        if keys[target-1] not in comps.catalog(self.bot.db,s.guild.id):
            raise planner.PlanError("Statistics competition was archived. Open Channels again.")
        for other in {st["competition"] for st in current["stages"] if st["competition"].casefold()!=name}:
            if self.stats_key_for(s.guild.id,other,plan=current)==keys[target-1]:
                raise planner.PlanError(f"{other} already uses that stats competition. Choose a distinct one.")
        key = keys[target - 1]
        links = self._stats_links(s.guild.id, current)
        if links.get(name) != key and any(
            f.get("stats") or self.flow.raw_binding(s.guild.id, sid, f["id"])
            for st in current["stages"] if st["competition"].casefold() == name for f in st["fixtures"]
        ):
            raise planner.PlanError("This competition already has linked raw statistics. Keep its original mapping.")
        links[name] = key
        current["stats_competitions"] = links
        self.store.save(s.guild.id, sid, revision, current)
        settings = comp_settings.get(self.bot.db, s.guild.id, key)
        if settings.configured:
            self.apply_ranking(s.guild.id, key, settings.ranking)
            self.apply_points(s.guild.id, key, settings.win_points, settings.loss_points)
            await s.send("Stats competition mapping saved. Its settings now apply to unfinished stages.")
        else:
            await s.send("Stats competition mapping saved. Run +compsettings before importing statistics.")

    async def show(self,interaction,kind):
        try:
            sid,_,plan=self.require_active(interaction.guild.id)
        except planner.PlanError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)
            return
        if kind=="schedule":
            view=ScheduleView(self,interaction.user.id,interaction.guild.id,sid,plan)
            await interaction.response.send_message(view.caption(),view=view,ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if kind=="structure":
            image=await asyncio.to_thread(planner.structure_image,plan,display_brand(interaction.guild))
            await interaction.followup.send(file=discord.File(image,filename="tournament-structure.png"),ephemeral=True)
            return
        try:
            pages=await publish.point_pages(self.bot,interaction.guild,plan)
            if not pages:
                await interaction.followup.send("No group standings have been recorded yet.",ephemeral=True)
                return
            mod=publish.points_module(self.bot)
            # The original points view changes the same image with Prev/Next.
            view=mod.PointsPagesView(interaction.user.id,[(f"{st['name']}_{label}",data) for st,g,part,label,data in pages],plan["name"])
            msg=await interaction.followup.send(content=view.content(),file=view._file(),view=view,ephemeral=True,wait=True)
            view.message=msg
        except (planner.PlanError,FileNotFoundError) as exc:
            await interaction.followup.send(str(exc),ephemeral=True)


class Dashboard(discord.ui.View):
    def __init__(self,cog,owner_id,guild_id):
        super().__init__(timeout=600)
        self.cog=cog
        self.owner_id=owner_id
        self.guild_id=guild_id

    async def interaction_check(self,interaction):
        if (interaction.user.id == self.owner_id and interaction.guild_id == self.guild_id
                and await staff(self.cog.bot,interaction.user,interaction.guild,interaction.channel_id)):
            return True
        await interaction.response.send_message(f'This dashboard belongs to another administrator. Use `{prefix_for(interaction)}auto` with **Manage Server** permission to open your own.',ephemeral=True)
        return False

    @discord.ui.button(label="Modes",style=discord.ButtonStyle.primary,row=0)
    async def modes_button(self,interaction,button):
        v=ModeView(self.cog,self.owner_id,self.guild_id)
        await interaction.response.send_message(v.caption(),view=v,ephemeral=True)

    @discord.ui.button(label="Channels",style=discord.ButtonStyle.secondary,row=0)
    async def channels_button(self,interaction,button):
        v=ChannelView(self.cog,self.owner_id,self.guild_id)
        await interaction.response.send_message(v.caption(),view=v,ephemeral=True)

    @discord.ui.button(label="Approvals",style=discord.ButtonStyle.secondary,row=0)
    async def approvals_button(self,interaction,button):
        v=JobsView(self.cog,self.owner_id,self.guild_id)
        await interaction.response.send_message(v.caption(),view=v,ephemeral=True)

    @discord.ui.button(label="Setup",style=discord.ButtonStyle.primary,row=0)
    async def setup_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.setup_flow)

    @discord.ui.button(label="Schedule",style=discord.ButtonStyle.secondary,row=0)
    async def schedule_button(self,interaction,button):
        await self.cog.show(interaction,"schedule")

    @discord.ui.button(label="Points table",style=discord.ButtonStyle.secondary,row=1)
    async def standings_button(self,interaction,button):
        await self.cog.show(interaction,"standings")

    @discord.ui.button(label="Structure",style=discord.ButtonStyle.secondary,row=1)
    async def structure_button(self,interaction,button):
        await self.cog.show(interaction,"structure")

    @discord.ui.button(label="Record result",style=discord.ButtonStyle.success,row=1)
    async def result_button(self,interaction,button):
        await self.cog.result_picker(interaction)

    @discord.ui.button(label="Correct result",style=discord.ButtonStyle.secondary,row=1)
    async def correct_button(self,interaction,button):
        await self.cog.result_picker(interaction,correction=True)

    @discord.ui.button(label="Resolve tie",style=discord.ButtonStyle.secondary,row=2)
    async def tie_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.tie_flow)

    @discord.ui.button(label="Reset automation",style=discord.ButtonStyle.danger,row=2)
    async def reset_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.reset_flow)

    @discord.ui.button(label="Refresh",style=discord.ButtonStyle.secondary,row=2)
    async def refresh_button(self,interaction,button):
        await interaction.response.edit_message(embed=self.cog.dashboard(self.cog.store.current(self.guild_id),self.guild_id),view=self)

class StaffView(discord.ui.View):
    def __init__(self,cog,owner,guild,timeout=300):
        super().__init__(timeout=timeout)
        self.cog,self.owner,self.guild=cog,owner,guild

    async def interaction_check(self,interaction):
        ok=(interaction.user.id==self.owner and interaction.guild_id==self.guild
            and await staff(self.cog.bot,interaction.user,interaction.guild,interaction.channel_id))
        if not ok:
            await interaction.response.send_message(f'This dashboard belongs to another requester. Run `{prefix_for(interaction)}auto` to open your own.',ephemeral=True)
        return ok


class ModeView(StaffView):
    def __init__(self,cog,owner,guild):
        super().__init__(cog,owner,guild)
        self.selected="schedule"
        self.menu=discord.ui.Select(placeholder="Select automation feature",row=0)
        self.menu.callback=self.choose
        self.add_item(self.menu)
        self.fill()

    def fill(self):
        self.menu.options=[discord.SelectOption(label=label,value=key,
                           description=self.cog.flow.mode(self.guild,key).title(),default=key==self.selected)
                           for key,label in flow.FEATURES.items()]

    def caption(self):
        return "**Automation modes**\n"+"\n".join(f"{label} — **{self.cog.flow.mode(self.guild,key).title()}**" for key,label in flow.FEATURES.items())+f"\n\nSelected: **{flow.FEATURES[self.selected]}**"

    async def choose(self,interaction):
        self.selected=self.menu.values[0]
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    async def change(self,interaction,mode):
        self.cog.flow.set_mode(self.guild,self.selected,mode)
        self.cog.wake.set()
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    @discord.ui.button(label="Automatic",style=discord.ButtonStyle.success,row=1)
    async def automatic(self,interaction,button):
        await self.change(interaction,"automatic")

    @discord.ui.button(label="Wait for approval",style=discord.ButtonStyle.primary,row=1)
    async def approval(self,interaction,button):
        await self.change(interaction,"approval")

    @discord.ui.button(label="Stopped",style=discord.ButtonStyle.secondary,row=1)
    async def stopped(self,interaction,button):
        await self.change(interaction,"stopped")


class ChannelView(StaffView):
    def __init__(self,cog,owner,guild):
        super().__init__(cog,owner,guild)
        self.selected="schedule"
        self.menu=discord.ui.Select(placeholder="Select channel purpose",row=0)
        self.menu.callback=self.choose
        self.add_item(self.menu)
        self.channel_menu=discord.ui.ChannelSelect(placeholder="Select server text channel",
            channel_types=[discord.ChannelType.text],row=1)
        self.channel_menu.callback=self.select_channel
        self.add_item(self.channel_menu)
        self.fill()

    def fill(self):
        self.menu.options=[discord.SelectOption(label=label,value=key,default=key==self.selected)
                           for key,label in flow.CHANNELS.items()]

    def caption(self):
        lines=["**Automation channels**"]
        for key,label in flow.CHANNELS.items():
            cid=self.cog.flow.get(self.guild,"channel:"+key)
            if not cid and key in ("highest","wickets","fantasy"):
                cid=self.cog.flow.get(self.guild,"channel:leaderboards")
            if not cid and key in ("results","stats"):
                guild=self.cog.bot.get_guild(self.guild)
                ch=self.cog.publisher.channel(guild,key,required=False) if guild else None
                cid=ch.id if ch else None
            lines.append(f"{label} — "+(f"<#{cid}>" if cid else "*Not set*"))
        lines.append(f"\nSelected: **{flow.CHANNELS[self.selected]}**")
        return "\n".join(lines)

    async def choose(self,interaction):
        self.selected=self.menu.values[0]
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self,allowed_mentions=MENTIONS)

    async def select_channel(self,interaction):
        channel=interaction.guild.get_channel(self.channel_menu.values[0].id)
        if not isinstance(channel,discord.TextChannel):
            await interaction.response.send_message("Choose a text channel in this server.",ephemeral=True)
            return
        self.cog.flow.put(self.guild,"channel:"+self.selected,channel.id)
        self.cog.wake.set()
        await interaction.response.edit_message(content=self.caption(),view=self,allowed_mentions=MENTIONS)

    @discord.ui.button(label="Map stats competition",style=discord.ButtonStyle.secondary,row=2)
    async def map_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.map_competition)

    @discord.ui.button(label="Clear channel",style=discord.ButtonStyle.secondary,row=2)
    async def clear(self,interaction,button):
        self.cog.flow.put(self.guild,"channel:"+self.selected,None)
        await interaction.response.edit_message(content=self.caption(),view=self,allowed_mentions=MENTIONS)


class JobsView(StaffView):
    def __init__(self,cog,owner,guild):
        super().__init__(cog,owner,guild)
        self.menu=discord.ui.Select(placeholder="Select a job",row=0)
        self.menu.callback=self.choose
        self.add_item(self.menu)
        self.job_id=None
        self.season=None
        self.reload()

    def reload(self):
        active=self.cog.store.current(self.guild)
        self.season=active[0] if active else None
        self.rows=[]
        if active:
            self.rows=self.cog.flow.rows(self.guild,self.season,("approval","error"),25)
            if len(self.rows)<25:
                self.rows+=self.cog.flow.rows(self.guild,self.season,("done","rejected","stopped","pending"),25-len(self.rows))
        if self.job_id not in {r["id"] for r in self.rows}:
            self.job_id=None
        self.menu.options=[discord.SelectOption(label=f"{flow.feature_label(r['feature'])} · {r['work_key']}"[:100],value=str(r["id"]),
                           description=(r["state"]+" — "+r["note"])[:100],default=r["id"]==self.job_id) for r in self.rows] or [discord.SelectOption(label="No jobs",value="none")]
        self.menu.disabled=not self.rows

    def caption(self):
        selected=next((r for r in self.rows if r["id"]==self.job_id),None)
        if selected:
            payload=json.loads(selected["payload"])
            details=[]
            for key in ("fixture","winner","margin","stage","round","competition"):
                if key in payload:
                    details.append(f"**{key.title()}:** {payload[key]}")
            if "source" in payload and "channel" in payload:
                details.append(f"[Review {'scorecard' if flow.mode_feature(selected['feature'])=='winner' else 'raw statistics'}](https://discord.com/channels/{self.guild}/{payload['channel']}/{payload['source']})")
            return f"**{flow.feature_label(selected['feature'])} · {selected['work_key']}**\nState: {selected['state']}\n{selected['note'] or 'No additional details.'}\n"+"\n".join(details)
        return "**Automation activity / approvals**\nSelect a job. Failed deliveries must be reviewed before retrying."

    async def choose(self,interaction):
        value=self.menu.values[0]
        self.job_id=int(value) if value!="none" else None
        self.reload()
        await interaction.response.edit_message(content=self.caption(),view=self)

    async def decide(self,interaction,approve):
        current=self.cog.store.current(self.guild)
        ok=bool(current and current[0]==self.season and self.job_id and self.cog.flow.decide(self.guild,self.season,self.job_id,approve))
        self.cog.wake.set()
        self.reload()
        await interaction.response.edit_message(content=("Decision saved.\n" if ok else "Job is no longer awaiting approval.\n")+self.caption(),view=self)

    @discord.ui.button(label="Approve",style=discord.ButtonStyle.success,row=1)
    async def approve(self,interaction,button):
        await self.decide(interaction,True)

    @discord.ui.button(label="Reject",style=discord.ButtonStyle.secondary,row=1)
    async def reject(self,interaction,button):
        await self.decide(interaction,False)

    @discord.ui.button(label="Retry reviewed error",style=discord.ButtonStyle.secondary,row=1)
    async def retry(self,interaction,button):
        current=self.cog.store.current(self.guild)
        ok=bool(current and current[0]==self.season and self.job_id and self.cog.flow.retry(self.guild,self.season,self.job_id))
        self.cog.wake.set()
        self.reload()
        await interaction.response.edit_message(content=("Retry queued.\n" if ok else "This job cannot be retried.\n")+self.caption(),view=self)

    @discord.ui.button(label="Refresh",style=discord.ButtonStyle.secondary,row=1)
    async def refresh(self,interaction,button):
        self.reload()
        await interaction.response.edit_message(content=self.caption(),view=self)


class ScheduleView(StaffView):
    def __init__(self,cog,owner,guild,season,plan):
        super().__init__(cog,owner,guild)
        self.season=season
        self.plan=plan
        self.page=0
        self.selected=None
        self.menu=discord.ui.Select(placeholder="Choose a stage and round",row=0)
        self.menu.callback=self.choose
        self.add_item(self.menu)
        self.fill()

    def fill(self):
        self.items=flow.rounds(self.plan)
        pages=max(1,(len(self.items)+24)//25)
        self.page=min(self.page,pages-1)
        if not self.selected and self.items:
            stage,rnd=self.items[self.page*25]
            self.selected=(stage["id"],rnd)
        self.menu.options=[discord.SelectOption(label=f"{stage['competition']} · {stage['name']} · Round {rnd}"[:100],
                           value=f"{stage['id']}:{rnd}",default=self.selected==(stage["id"],rnd))
                           for stage,rnd in self.items[self.page*25:(self.page+1)*25]] or [discord.SelectOption(label="No generated rounds",value="none")]
        self.menu.disabled=not self.items
        self.prev.disabled=self.page==0
        self.next.disabled=self.page+1>=pages

    def caption(self):
        stage,rnd=self.selected if self.selected else (None,None)
        selected=f"Stage {stage} · Round {rnd}" if stage else "None"
        return (f"**Schedule manager**\n{len(self.items)} generated rounds · Selected: {selected}\n"
                "Generate creates missing eligible fixtures. Preview uses the +schedule layout. Post sends the selected round to the configured schedule channel.")

    def fresh(self):
        sid,rev,plan=self.cog.require_active(self.guild)
        if sid!=self.season:
            raise planner.PlanError("Tournament changed. Open Schedule again.")
        self.plan=plan
        return sid,rev,plan

    async def choose(self,interaction):
        value=self.menu.values[0]
        self.selected=tuple(map(int,value.split(":"))) if value!="none" else None
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    @discord.ui.button(label="Previous",style=discord.ButtonStyle.secondary,row=1)
    async def prev(self,interaction,button):
        self.page=max(0,self.page-1)
        self.selected=None
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    @discord.ui.button(label="Next",style=discord.ButtonStyle.secondary,row=1)
    async def next(self,interaction,button):
        self.page+=1
        self.selected=None
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    @discord.ui.button(label="Generate schedule",style=discord.ButtonStyle.primary,row=1)
    async def generate(self,interaction,button):
        try:
            sid,rev,plan=self.fresh()
            before=json.dumps(plan,sort_keys=True)
            planner.refresh(plan)
            if json.dumps(plan,sort_keys=True)!=before:
                self.cog.store.save(self.guild,sid,rev,plan)
            self.fill()
            self.cog.wake.set()
            await interaction.response.edit_message(content="Schedule generated / current.\n"+self.caption(),view=self)
        except planner.PlanError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)

    @discord.ui.button(label="Preview",style=discord.ButtonStyle.secondary,row=2)
    async def preview(self,interaction,button):
        await interaction.response.defer(ephemeral=True)
        try:
            _,_,plan=self.fresh()
            if not self.selected:
                raise planner.PlanError("Choose a round.")
            stage,rnd=self.selected
            try:
                roles,stadiums=await asyncio.to_thread(publish.team_locations,self.guild)
            except (sqlite3.Error,FileNotFoundError):
                roles,stadiums={},{}
            messages=publish.schedule_messages(interaction.guild,plan,plan["stages"][stage-1],rnd,roles,stadiums,strict=False)
            for _,_,content,_,_ in messages:
                await interaction.followup.send(content,allowed_mentions=MENTIONS,ephemeral=True)
            if not messages:
                await interaction.followup.send("No fixtures in this round.",ephemeral=True)
        except planner.PlanError as exc:
            await interaction.followup.send(str(exc),ephemeral=True)

    @discord.ui.button(label="Post round",style=discord.ButtonStyle.success,row=2)
    async def post(self,interaction,button):
        try:
            sid,_,plan=self.fresh()
            if not self.selected:
                raise planner.PlanError("Choose a round.")
            stage,rnd=self.selected
            self.cog.publisher.channel(interaction.guild,"schedule")
            await interaction.response.defer(ephemeral=True)
            self.cog.publisher.schedule_jobs(self.guild,sid,plan["stages"][stage-1],rnd,manual=True)
            self.cog.wake.set()
            await interaction.followup.send("Schedule post queued. Check Approvals / activity for status.",ephemeral=True)
        except planner.PlanError as exc:
            if interaction.response.is_done():
                await interaction.followup.send(str(exc),ephemeral=True)
            else:
                await interaction.response.send_message(str(exc),ephemeral=True)

    @discord.ui.button(label="Open round",style=discord.ButtonStyle.secondary,row=2)
    async def open_round(self,interaction,button):
        try:
            sid,_,plan=self.fresh()
            if not self.selected or self.selected not in {(s["id"],r) for s,r in flow.current_rounds(plan)}:
                raise planner.PlanError("Choose the active round before opening matches.")
            stage,rnd=self.selected
            released=dict(self.cog.flow.released(self.guild,sid))
            matches=[f for f in plan["stages"][stage-1]["fixtures"] if f["round"]==rnd and f["winner"] is None]
            if not matches or any(f["id"] not in released for f in matches):
                raise planner.PlanError("Post the entire round to the schedule channel first.")
            for f in matches:
                self.cog.flow.enqueue(self.guild,sid,"open",f["id"],{"fixture":f["id"]},manual=True)
            self.cog.wake.set()
            await interaction.response.send_message("Opening matches queued. Check activity for any stadium conflicts.",ephemeral=True)
        except planner.PlanError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)


class NoticeView(discord.ui.View):
    def __init__(self,cog,guild,season,jid):
        super().__init__(timeout=3600)
        self.cog,self.guild,self.season,self.jid=cog,guild,season,jid

    async def interaction_check(self,interaction):
        ok=interaction.guild_id==self.guild and await staff(self.cog.bot,interaction.user,interaction.guild,interaction.channel_id)
        if not ok:
            await interaction.response.send_message("Tournament staff only.",ephemeral=True)
        return ok

    async def choose(self,interaction,approve):
        active=self.cog.store.current(self.guild)
        ok=bool(active and active[0]==self.season and self.cog.flow.decide(self.guild,self.season,self.jid,approve))
        self.cog.wake.set()
        if not ok:
            await interaction.response.send_message("This job is no longer awaiting approval.",ephemeral=True)
            return
        self.stop()
        content=(interaction.message.content or "Automation job")+"\n**"+("Approved" if approve else "Rejected")+"**"
        await interaction.response.edit_message(content=content[:2000],view=None,allowed_mentions=MENTIONS)

    @discord.ui.button(label="Approve",style=discord.ButtonStyle.success)
    async def approve(self,interaction,button):
        await self.choose(interaction,True)

    @discord.ui.button(label="Reject",style=discord.ButtonStyle.secondary)
    async def reject(self,interaction,button):
        await self.choose(interaction,False)


class PostedScheduleView(discord.ui.View):
    def __init__(self,cog,guild,season,fixtures):
        super().__init__(timeout=3600)
        self.cog,self.guild,self.season,self.fixtures=cog,guild,season,fixtures

    async def interaction_check(self,interaction):
        ok=interaction.guild_id==self.guild and await staff(self.cog.bot,interaction.user,interaction.guild,interaction.channel_id)
        if not ok:
            await interaction.response.send_message("Tournament staff only.",ephemeral=True)
        return ok

    @discord.ui.button(label="Open matches",style=discord.ButtonStyle.primary)
    async def open_matches(self,interaction,button):
        active=self.cog.store.current(self.guild)
        if not active or active[0]!=self.season:
            await interaction.response.send_message("This is an old tournament schedule.",ephemeral=True)
            return
        _,_,plan=active
        rounds={(s["id"],r) for s,r in flow.current_rounds(plan)}
        released=dict(self.cog.flow.released(self.guild,self.season))
        count=0
        for fid in self.fixtures:
            stage,fixture=planner.find_match(plan,fid)
            if fixture["winner"] is None and fid in released and (stage["id"],fixture["round"]) in rounds:
                self.cog.flow.enqueue(self.guild,self.season,"open",fid,{"fixture":fid},manual=True)
                count+=1
        self.cog.wake.set()
        await interaction.response.send_message(f"{count} eligible matches queued. Check +auto activity for status.",ephemeral=True)



class MatchPicker(discord.ui.View):
    def __init__(self,cog,owner,guild,sid,revision,matches,correction=False):
        super().__init__(timeout=300)
        self.cog,self.owner,self.guild = cog,owner,guild
        self.sid,self.revision,self.matches = sid,revision,matches
        self.correction = correction
        active=cog.store.current(guild)
        self.numbers=flow.match_numbers(active[2]) if active and active[0]==sid else {}
        self.page = 0
        self.pages = (len(matches)+24)//25
        self.menu = discord.ui.Select(placeholder="Choose a match",row=0)
        self.menu.callback = self.choose
        self.add_item(self.menu)
        self.fill()

    def fill(self):
        self.menu.options = [discord.SelectOption(
            label=(f"Match {self.numbers.get(f['id'],f['id'])} · {f['a']} vs {f['b']}")[:100],value=f["id"],
            description=(f"{stage['competition']} / {stage['name']} | Round {f['round']}")[:100])
            for stage,f in self.matches[self.page*25:(self.page+1)*25]]
        self.previous.disabled = self.page == 0
        self.next_page.disabled = self.page+1 == self.pages

    def caption(self):
        return f"{'Choose a result to correct' if self.correction else 'Select the finished match'} · page {self.page+1}/{self.pages}"

    async def interaction_check(self,interaction):
        allowed = (interaction.user.id==self.owner and interaction.guild_id==self.guild
                   and await staff(self.cog.bot,interaction.user,interaction.guild,interaction.channel_id))
        if not allowed:
            await interaction.response.send_message("You cannot use this panel.",ephemeral=True)
        return allowed

    @discord.ui.button(label="Previous",style=discord.ButtonStyle.secondary,row=1)
    async def previous(self,interaction,button):
        self.page=max(0,self.page-1)
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    @discord.ui.button(label="Next",style=discord.ButtonStyle.secondary,row=1)
    async def next_page(self,interaction,button):
        self.page=min(self.pages-1,self.page+1)
        self.fill()
        await interaction.response.edit_message(content=self.caption(),view=self)

    async def choose(self,interaction):
        selected = self.menu.values[0]
        fixture = next((f for _,f in self.matches if f["id"]==selected),None)
        if fixture is None:
            await interaction.response.send_message("Match no longer available.",ephemeral=True)
            return
        view = WinnerPicker(self,fixture)
        await interaction.response.edit_message(content=f"Who won **Match {self.numbers.get(fixture['id'],fixture['id'])}**?\nA: **{fixture['a']}**\nB: **{fixture['b']}**",view=view)


class WinnerPicker(discord.ui.View):
    def __init__(self,parent,fixture):
        super().__init__(timeout=180)
        self.parent,self.fixture=parent,fixture

    async def interaction_check(self,interaction):
        return await self.parent.interaction_check(interaction)

    async def select(self,interaction,side):
        await interaction.response.edit_message(
            content=f"Confirm **{self.fixture[side]}** won **Match {self.parent.numbers.get(self.fixture['id'],self.fixture['id'])}**? This records an official result.",
            view=ResultConfirm(self.parent,self.fixture,side))

    @discord.ui.button(label="Team A won",style=discord.ButtonStyle.primary)
    async def team_a(self,interaction,button):
        await self.select(interaction,"a")

    @discord.ui.button(label="Team B won",style=discord.ButtonStyle.primary)
    async def team_b(self,interaction,button):
        await self.select(interaction,"b")

    @discord.ui.button(label="Back",style=discord.ButtonStyle.secondary)
    async def back(self,interaction,button):
        await interaction.response.edit_message(content=self.parent.caption(),view=self.parent)


class ResultConfirm(discord.ui.View):
    def __init__(self,parent,fixture,side):
        super().__init__(timeout=120)
        self.parent,self.fixture,self.side=parent,fixture,side

    async def interaction_check(self,interaction):
        return await self.parent.interaction_check(interaction)

    @discord.ui.button(label="Confirm result",style=discord.ButtonStyle.success)
    async def confirm(self,interaction,button):
        parent=self.parent
        try:
            sid,rev,plan=parent.cog.require_active(parent.guild)
            if (sid,rev)!=(parent.sid,parent.revision):
                raise planner.PlanError("Tournament changed. Reopen Record result for the latest match list.")
            (planner.correct_result if parent.correction else planner.record_result)(plan,self.fixture["id"],self.side)
            _,saved=planner.find_match(plan,self.fixture["id"])
            saved["flow_event"]={"revision":rev+1,"features":[key for key in ("results","points") if parent.cog.flow.mode(parent.guild,key)!="stopped"]}
            parent.cog.store.save(parent.guild,sid,rev,plan)
            parent.cog.wake.set()
            text=f"Official result saved: **{self.fixture[self.side]}** won Match {parent.numbers.get(self.fixture['id'],self.fixture['id'])}. Standings and eligible rounds updated."
        except planner.PlanError as exc:
            text=str(exc)
        except sqlite3.Error:
            text="Could not save the result. Please try again."
        self.stop()
        await interaction.response.edit_message(content=text,view=None,allowed_mentions=MENTIONS)

    @discord.ui.button(label="Cancel",style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. No result saved.",view=None)


async def setup(bot):
    await bot.add_cog(TournamentAdmin(bot))
