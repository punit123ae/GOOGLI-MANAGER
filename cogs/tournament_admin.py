"""One-command, independent tournament administration dashboard."""
from __future__ import annotations

import asyncio
from io import BytesIO
import sqlite3

import discord
from discord.ext import commands

from . import tournament_planner as planner
from .utility import is_real_bot_owner, has_command_whitelist

MENTIONS = discord.AllowedMentions.none()


class Cancelled(Exception):
    pass


def approved_teams(guild_id):
    # Read only: registered teams are reused, never modified by the planner.
    from .groups import get_approved_teams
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

    @commands.command(name="automation", aliases=["auto"])
    @commands.guild_only()
    async def automation(self, ctx):
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            await ctx.send("You need Manage Server permission to open the tournament dashboard.")
            return
        active = self.store.current(ctx.guild.id)
        await ctx.send(embed=self.dashboard(active), view=Dashboard(self, ctx.author.id, ctx.guild.id),
                       allowed_mentions=MENTIONS)

    @staticmethod
    def dashboard(active):
        title = active[2]["name"] if active else "Tournament manager"
        if active:
            plan = active[2]
            completed = sum(s["qualified"] is not None for s in plan["stages"])
            recorded = sum(f["winner"] is not None for s in plan["stages"] for f in s["fixtures"])
            total = sum(planner.fixture_count(s) for s in plan["stages"])
            description = f"**{len(plan['teams'])} teams · {len(plan['stages'])} stages**\n{completed} stages complete · {recorded}/{total} results recorded"
        else:
            description = "Select **Setup** to create a tournament. You will see the structure before anything is saved."
        return discord.Embed(title=title, description=description, color=0x346A80)

    async def run_session(self, interaction, action):
        gid = interaction.guild.id
        if gid in self.busy:
            await interaction.response.send_message("A staff member is already editing this tournament.", ephemeral=True)
            return
        self.busy.add(gid)
        session = Session(self, interaction)
        try:
            await interaction.response.defer(ephemeral=True)
            await interaction.followup.send("Follow the questions in this channel.", ephemeral=True)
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
        if not roster:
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
        image = await asyncio.to_thread(planner.structure_image,preview)
        await s.send("**Review your tournament structure**\nThe first stages get fixtures immediately; dependent stages will be scheduled after qualification. The initial team order is the seed order. Groups are balanced automatically, and tied qualifying teams need staff confirmation.",
                     file=discord.File(image,filename="tournament-structure.png"))
        for part in chunks([f"**Stage {st['id']} · {st['competition']} / {st['name']}** — {st['count']} teams, {planner.fixture_count(st)} matches, {st['qualifiers']} advance" for st in preview["stages"]]):
            await s.send(part)
        assignment_lines = ["Tournament seed order:", *[f"{i}. {t}" for i,t in enumerate(preview["teams"],1)]]
        for stage in preview["stages"]:
            assignment_lines.append(f"\nStage {stage['id']}: {stage['competition']} / {stage['name']}")
            if stage["entrants"] is None:
                assignment_lines.append("Entrants and fixtures will be generated after the source stage finishes.")
            else:
                for group,pool in enumerate(stage["pools"],1):
                    assignment_lines.append(f"Group {group}: {', '.join(pool)}")
                if stage.get("bye_teams"):
                    assignment_lines.append("Preliminary byes: " + ", ".join(stage["bye_teams"]))
                for fixture in sorted(stage["fixtures"],key=lambda f:(f["round"],f["group"] or 0)):
                    assignment_lines.append(f"{fixture['id']} | Round {fixture['round']} | {fixture['date'] or 'Undated'} | {fixture['a']} vs {fixture['b']}")
        await s.send("Review the team assignments and currently known fixtures:",
                     file=discord.File(BytesIO("\n".join(assignment_lines).encode()),filename="tournament-preview.txt"))
        warning = " This makes the new tournament active; the previous tournament remains stored." if previous else ""
        await s.confirm("Ready to create the tournament?" + warning)
        self.store.create(gid,preview,expected=expected)
        await s.send("Tournament created! Open `+auto` and select Schedule, Standings or Record result.")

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
        for part in chunks([f"{i}. {r['team']} — {r['points']} points" for i,r in enumerate(rows,1)]):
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
        ordered = await s.ask("Enter the team numbers in final ranking order using your official tiebreak rules. Only equal-point teams may be reordered.",rank)
        await s.confirm("Confirm group order: " + " → ".join(ordered))
        planner.resolve_tie(plan,stage["id"],group,ordered)
        self.store.save(s.guild.id,sid,revision,plan)
        await s.send("Tie-break order saved. Eligible next stages are updated.")

    async def show(self,interaction,kind):
        try:
            _,_,plan = self.require_active(interaction.guild.id)
        except planner.PlanError as exc:
            await interaction.response.send_message(str(exc),ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if kind == "structure":
            image = await asyncio.to_thread(planner.structure_image,plan)
            await interaction.followup.send(file=discord.File(image,filename="tournament-structure.png"),ephemeral=True)
            return
        lines = [plan["name"]]
        for stage in plan["stages"]:
            lines.extend(["", f"STAGE {stage['id']} | {stage['competition']} / {stage['name']} | {planner.stage_state(stage)}"])
            if kind == "schedule":
                for f in sorted(stage["fixtures"],key=lambda f:(f["round"],f["group"] or 0,f["id"])):
                    group = f" | Group {f['group']}" if f["group"] else ""
                    day = f" | {f['date']}" if f["date"] else ""
                    result = f" | Winner: {f['winner']}" if f["winner"] else " | Pending"
                    lines.append(f"{f['id']} | Round {f['round']}{group}{day} | {f['a']} vs {f['b']}{result}")
            else:
                if stage["kind"]=="league" and stage["entrants"]:
                    for g in range(1,stage["groups"]+1):
                        lines.append(f"Group {g} — Team | Played | Won | Lost | Points")
                        for r in planner.standings(stage,g):
                            lines.append(f"{r['team']} | {r['played']} | {r['wins']} | {r['losses']} | {r['points']}")
                if stage["qualified"] is not None:
                    lines.append("Qualified: " + ", ".join(stage["qualified"]))
        await interaction.followup.send(content=f"**{plan['name']}** · {kind.title()}",
                                       file=discord.File(BytesIO("\n".join(lines).encode()),filename=f"{kind}.txt"),
                                       allowed_mentions=MENTIONS,ephemeral=True)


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
        await interaction.response.send_message("Open your own `+auto` dashboard with Manage Server permission.",ephemeral=True)
        return False

    @discord.ui.button(label="Setup",style=discord.ButtonStyle.primary)
    async def setup_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.setup_flow)

    @discord.ui.button(label="Schedule",style=discord.ButtonStyle.secondary)
    async def schedule_button(self,interaction,button):
        await self.cog.show(interaction,"schedule")

    @discord.ui.button(label="Standings",style=discord.ButtonStyle.secondary)
    async def standings_button(self,interaction,button):
        await self.cog.show(interaction,"standings")

    @discord.ui.button(label="Structure",style=discord.ButtonStyle.secondary)
    async def structure_button(self,interaction,button):
        await self.cog.show(interaction,"structure")

    @discord.ui.button(label="Record result",style=discord.ButtonStyle.success,row=1)
    async def result_button(self,interaction,button):
        await self.cog.result_picker(interaction)

    @discord.ui.button(label="Correct result",style=discord.ButtonStyle.secondary,row=1)
    async def correct_button(self,interaction,button):
        await self.cog.result_picker(interaction,correction=True)

    @discord.ui.button(label="Resolve tie",style=discord.ButtonStyle.secondary,row=1)
    async def tie_button(self,interaction,button):
        await self.cog.run_session(interaction,self.cog.tie_flow)

    @discord.ui.button(label="Refresh",style=discord.ButtonStyle.secondary,row=1)
    async def refresh_button(self,interaction,button):
        await interaction.response.edit_message(embed=self.cog.dashboard(self.cog.store.current(self.guild_id)),view=self)


class MatchPicker(discord.ui.View):
    def __init__(self,cog,owner,guild,sid,revision,matches,correction=False):
        super().__init__(timeout=300)
        self.cog,self.owner,self.guild = cog,owner,guild
        self.sid,self.revision,self.matches = sid,revision,matches
        self.correction = correction
        self.page = 0
        self.pages = (len(matches)+24)//25
        self.menu = discord.ui.Select(placeholder="Choose a match",row=0)
        self.menu.callback = self.choose
        self.add_item(self.menu)
        self.fill()

    def fill(self):
        self.menu.options = [discord.SelectOption(
            label=(f"{f['id']} · {f['a']} vs {f['b']}")[:100],value=f["id"],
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
        await interaction.response.edit_message(content=f"Who won **{fixture['id']}**?\nA: **{fixture['a']}**\nB: **{fixture['b']}**",view=view)


class WinnerPicker(discord.ui.View):
    def __init__(self,parent,fixture):
        super().__init__(timeout=180)
        self.parent,self.fixture=parent,fixture

    async def interaction_check(self,interaction):
        return await self.parent.interaction_check(interaction)

    async def select(self,interaction,side):
        await interaction.response.edit_message(
            content=f"Confirm **{self.fixture[side]}** won **{self.fixture['id']}**? This records an official result.",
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
            parent.cog.store.save(parent.guild,sid,rev,plan)
            text=f"Official result saved: **{self.fixture[self.side]}** won {self.fixture['id']}. Standings and eligible rounds updated."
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
