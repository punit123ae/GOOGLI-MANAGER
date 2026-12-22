"""Read/write routing for the active sports-only tournament.

Legacy records stay in their own databases. A live planner season is the
authoritative source for fixtures, standings and qualification; do not mirror
or mutate unrelated result systems.
"""
from __future__ import annotations

from cogs.tournaments import tournament_planner as planner, tournament_flow as flow, comp_settings
from cogs.matches import match_scores
from cogs.standings import ranking


def norm(value):
    return " ".join(str(value or "").split()).casefold()


def active(bot, guild_id):
    """(planner cog, season ID, revision, fresh plan), or None."""
    cog=getattr(bot,"get_cog",lambda name:None)("TournamentAdmin")
    if cog is None or getattr(cog,"store",None) is None:
        return None
    found=cog.store.current(guild_id)
    return (cog,*found) if found else None


def stage_label(stage):
    return f"#{stage['id']} · {stage['competition']} / {stage['name']}"


def resolve_stage(plan, selector, *, league_only=False):
    stages=[s for s in plan["stages"] if not league_only or s["kind"]=="league"]
    key=norm(selector)
    if not key:
        raise planner.PlanError("Choose a stage by name or #ID.")
    if key.startswith("#") and key[1:].isdigit():
        matches=[s for s in stages if s["id"]==int(key[1:])]
    else:
        matches=[s for s in stages if key in (norm(s["name"]),norm(s["competition"]+" / "+s["name"]))]
        if not matches:
            matches=[s for s in stages if key==norm(s["competition"])]
    if len(matches)==1:
        return matches[0]
    listing=", ".join(stage_label(s) for s in stages) or "none"
    if len(matches)>1:
        raise planner.PlanError(f"Ambiguous stage; use its #ID. Options: {listing}")
    raise planner.PlanError(f"Stage not found. Options: {listing}")


def selected_stage(state, guild_id, selector=None, *, league_only=True):
    cog,sid,_,plan=state
    if selector and selector.strip():
        return resolve_stage(plan,selector,league_only=league_only)
    stages=[s for s in plan["stages"] if not league_only or s["kind"]=="league"]
    saved=cog.flow.get(guild_id,"bridge:points_stage",{})
    if isinstance(saved,dict) and saved.get("season")==sid:
        match=next((s for s in stages if s["id"]==saved.get("stage")),None)
        if match:
            return match
    if not stages:
        raise planner.PlanError("No league stages in this tournament." if league_only else "No stages in this tournament.")
    return next((s for s in stages if s["entrants"] is not None and s["qualified"] is None),
                next((s for s in reversed(stages) if s["entrants"] is not None),stages[0]))


def remember_stage(state,guild_id,stage):
    cog,sid,_,_=state
    cog.flow.put(guild_id,"bridge:points_stage",{"season":sid,"stage":stage["id"]})


def stage_lines(plan):
    return [f"**{plan['name']} — stages**"]+[f"{stage_label(s)} — {planner.stage_state(s)}" for s in plan["stages"]]


def group_lines(stage):
    out=[f"**{stage_label(stage)}** — {planner.stage_state(stage)}"]
    if stage["entrants"] is None:
        out.append("Waiting for entrants from the previous stage.")
    elif stage["kind"]=="league":
        for index,pool in enumerate(stage["pools"],1):
            out.append(f"**Group {flow.group_name(index)}:** "+", ".join(pool))
    else:
        out.append("Entrants: "+", ".join(stage["entrants"]))
    return out


def team_status(plan,team_name):
    """Official, deterministic stage status; no predictions or simulations."""
    team=next((t for t in plan["teams"] if norm(t)==norm(team_name)),None)
    if team is None:
        return []
    out=[]
    for stage in plan["stages"]:
        if team not in (stage["entrants"] or []):
            continue
        label=stage_label(stage)
        if stage["qualified"] is not None:
            status="Qualified" if team in stage["qualified"] else "Eliminated"
            if stage["kind"]=="knockout" and team in stage["qualified"]:
                status="Stage winner"
        elif stage["kind"]=="league":
            status="Awaiting official tie-break / stats" if planner.stage_state(stage)=="Waiting for tie-break confirmation" else "In progress"
        else:
            lost=any(f["winner"] is not None and f["winner"]!=team and team in (f["a"],f["b"]) for f in stage["fixtures"])
            status="Eliminated" if lost else "In progress"
        if stage["kind"]=="league":
            group=next((i for i,pool in enumerate(stage["pools"],1) if team in pool),None)
            if group is not None:
                rows=planner.standings(stage,group)
                row=next(r for r in rows if r["team"]==team)
                rank=rows.index(row)+1
                remaining=sum(f["winner"] is None and team in (f["a"],f["b"]) for f in stage["fixtures"])
                method=planner.stage_method(stage)
                value=(f" · {method.upper()} {ranking.display_metric(method,row.get(method))}"
                       if method in (ranking.RPWR,ranking.NRR) else "")
                out.append(f"{label} · Group {flow.group_name(group)} · Rank {rank}/{len(rows)} · {row['points']} pts{value} · {remaining} remaining · {status}")
                continue
        out.append(f"{label} · {status}")
    return out or ["Registered entrant — waiting for an assigned stage."]


def team_history(bot, guild_id, team_name):
    """Recorded stages across saved planner seasons, using their qualification rules."""
    cog = bot.get_cog("TournamentAdmin")
    store = getattr(cog, "store", None)
    if store is None:
        return []
    entries = []
    for plan, is_active in store.season_history(guild_id):
        team = next((name for name in plan["teams"] if norm(name) == norm(team_name)), None)
        if team is None:
            continue
        for stage in reversed(plan["stages"]):
            if team not in (stage["entrants"] or []):
                continue
            league = stage["kind"] == "league"
            fixtures = [f for f in stage["fixtures"] if team in (f["a"], f["b"])]
            won = sum(f["winner"] == team for f in fixtures)
            lost = sum(f["winner"] not in (None, team) for f in fixtures)
            qualification = stage["qualified"]
            if qualification is not None:
                status = ("Qualified" if league else "Stage winner") if team in qualification else "Eliminated"
            elif not league and lost:
                status = "Eliminated"
            elif not is_active:
                status = "Not finalized"
            elif league and planner.stage_state(stage) == "Waiting for tie-break confirmation":
                status = "Awaiting official ranking"
            else:
                status = "In progress"
            matches = []
            for fixture in fixtures:
                a, b, winner = fixture["a"], fixture["b"], fixture["winner"]
                opponent = b if a == team else a
                result = ("W" if winner == team else "L") if winner is not None else None
                own = theirs = None
                if fixture.get("score"):
                    score = match_scores.from_payload(fixture["score"])
                    if score.result in (match_scores.TIE, match_scores.NR):
                        result = "T" if score.result == match_scores.TIE else "NR"
                    own_innings, their_innings = (score.a, score.b) if score.team_a == team else (score.b, score.a)
                    if result != "NR":
                        own = f"{own_innings.runs}/{own_innings.wickets}"
                        theirs = f"{their_innings.runs}/{their_innings.wickets}"
                if result:
                    matches.append({"opp": opponent, "result": result, "own": own, "theirs": theirs})
            entry = {"stage": stage["name"], "competition_label": stage["competition"], "season": plan["name"],
                     "won": won, "lost": lost, "tied": sum(m["result"] == "T" for m in matches),
                     "no_results": sum(m["result"] == "NR" for m in matches), "status": status, "matches": matches}
            if hasattr(cog, "stats_key_for"):
                entry["competition_key"] = cog.stats_key_for(guild_id, stage["competition"], plan=plan,
                                                           historical=not is_active, archived=True)
            if league:
                group = next(i for i, pool in enumerate(stage["pools"], 1) if team in pool)
                rows = planner.standings(stage, group)
                rank, row = next((i, r) for i, r in enumerate(rows, 1) if r["team"] == team)
                method = planner.stage_method(stage)
                entry.update(group=f"Group {flow.group_name(group)}", rank=rank, of=len(rows), points=row["points"],
                             method=method, metric=ranking.display_metric(method, row.get(method)))
            entries.append(entry)
    return entries


def pending_matches(plan,stage=None):
    stages=[stage] if stage is not None else plan["stages"]
    return [(s,f) for s in stages for f in s["fixtures"] if f["winner"] is None]


async def send_lines(ctx,lines):
    import discord
    buf=""
    for line in lines:
        # Individual stage/pool lists can be longer than the Discord limit.
        for start in range(0,max(1,len(line)),1750):
            part=line[start:start+1750]
            if buf and len(buf)+len(part)+1>1800:
                await ctx.send(buf,allowed_mentions=discord.AllowedMentions.none())
                buf=""
            buf=(buf+"\n" if buf else "")+part
    if buf:
        await ctx.send(buf,allowed_mentions=discord.AllowedMentions.none())


async def reject_legacy(ctx,bot,action):
    """Block disconnected legacy mutations during a live planner season."""
    if active(bot,ctx.guild.id) is None:
        return False
    await ctx.send(f"This server has an active `+auto` tournament. {action} Historical records were not changed.")
    return True


async def show_schedule(ctx,state,stage_name=None,group=None,round_no=None):
    from cogs.tournaments.tournament_admin import ScheduleView, staff
    cog,sid,_,plan=state
    if not await staff(cog.bot,ctx.author,ctx.guild,ctx.channel.id):
        await ctx.send("You need permission to manage the active tournament.")
        return
    try:
        view=ScheduleView(cog,ctx.author.id,ctx.guild.id,sid,plan)
        if stage_name:
            stage=resolve_stage(plan,stage_name)
            options=[(i,r) for i,(s,r) in enumerate(view.items) if s["id"]==stage["id"]
                     and (round_no is None or round_no==r)]
            if not options:
                raise planner.PlanError("No generated round matches this stage; open the schedule manager after qualification.")
            index,rnd=options[0]
            if group:
                valid={norm(flow.group_name(f["group"])) for f in stage["fixtures"] if f["round"]==rnd}
                if norm(group).removeprefix("group ") not in valid and norm(group) not in valid:
                    raise planner.PlanError("That group has no fixtures in this round.")
            view.page=index//25
            view.selected=(stage["id"],rnd)
            view.fill()
        elif round_no is not None or group:
            raise planner.PlanError("Choose a stage by name or #ID first.")
        await ctx.send(view.caption()+"\nThe active tournament posts the complete selected round (all groups).",view=view)
    except planner.PlanError as exc:
        await send_lines(ctx,[str(exc)])


async def show_results(ctx,state,*,correction=False):
    """Open the existing staff-confirmed planner result picker."""
    from cogs.tournaments.tournament_admin import MatchPicker, staff
    cog,sid,rev,plan=state
    if not await staff(cog.bot,ctx.author,ctx.guild,ctx.channel.id):
        await ctx.send("You need permission to manage the active tournament.")
        return
    matches=[(s,f) for s in plan["stages"] for f in s["fixtures"]
             if (planner.can_correct(plan,s,f) if correction else f["winner"] is None)]
    if not matches:
        await ctx.send("No safely correctable results." if correction else "No pending matches.")
        return
    view=MatchPicker(cog,ctx.author.id,ctx.guild.id,sid,rev,matches,correction)
    await ctx.send(view.caption()+"\nSelect the match and confirm the official winner. This updates the active tournament, not legacy points.",view=view)


async def stats_target(bot,guild,source,rows):
    """Find the one released fixture for a manual raw-stat import, if managed.

    Unrelated channels retain the original +as flow. In a released stadium,
    fail closed rather than assign unknown or ambiguous data to a competition.
    """
    import asyncio
    current=active(bot,guild.id)
    if current is None:
        return None
    from cogs.tournaments import tournament_publish as pub
    cog,sid,_,plan=current
    cid=source.channel.id
    released=cog.flow.released(guild.id,sid,cid)
    if not released:
        return None
    if (getattr(getattr(source,"guild",None),"id",None)!=guild.id
        or source.author.id!=pub.TRUSTED_STATS_AUTHOR or pub.RAW_MARKER not in (source.content or "")):
        raise planner.PlanError("Use the trusted raw-statistics message from this match's home stadium.")
    from cogs.statistics.lb import _team_rosters
    _,stadiums=await asyncio.to_thread(pub.team_locations,guild.id)
    rosters={norm(v["name"]):set(v["members"]) for v in _team_rosters(guild.id).values()}
    # identify_fixture uses the original casefolded registered team names.
    rosters={t.casefold():rosters.get(norm(t),set()) for t in plan["teams"]}
    eligible=[]
    for fid,channel in released:
        _,fixture=planner.find_match(plan,fid)
        bound=cog.flow.raw_binding(guild.id,sid,fid)
        if bound and bound!=(source.id,cid):
            continue
        released_at=cog.flow.released_at(guild.id,sid,fid)
        if stadiums.get(pub.norm(fixture["a"]))!=cid or not released_at or source.created_at.timestamp()<released_at:
            continue
        eligible.append((fid,channel))
    # A previously bound message may be linked idempotently even if another
    # future round contains the same two teams.
    exact=cog.flow.raw_fixture(guild.id,sid,source.id)
    if exact:
        eligible=[pair for pair in eligible if pair[0]==exact]
    matched=flow.identify_fixture(plan,eligible,cid,[r[0] for r in rows],rosters)
    if not matched:
        raise planner.PlanError("Could not uniquely match these statistics to a released fixture and both approved rosters. No statistics imported.")
    stage,fixture=matched
    key=cog.publisher.stats_competition(guild,stage,plan=plan)
    return cog,sid,fixture,key,rosters


def reserve_manual_stats(guild,source,target):
    """Reserve the released fixture before writing the player-stat import."""
    cog,sid,fixture,key,_=target
    if not comp_settings.get(cog.bot.db, guild.id, key).configured:
        raise planner.PlanError(comp_settings.ADMIN_MESSAGE)
    current=cog.store.current(guild.id)
    if not current or current[0]!=sid:
        raise planner.PlanError("Tournament changed; no statistics imported.")
    expected=(source.id,source.channel.id)
    existing=cog.flow.raw_binding(guild.id,sid,fixture["id"])
    if existing==expected:
        return
    if existing or not cog.flow.bind_raw(guild.id,sid,fixture["id"],*expected):
        if cog.flow.raw_binding(guild.id,sid,fixture["id"])!=expected:
            raise planner.PlanError("This fixture already has a statistics source or the tournament changed. No duplicate statistics imported.")


async def link_manual_stats(guild,source,rows,target):
    cog,sid,fixture,key,rosters=target
    if not comp_settings.get(cog.bot.db, guild.id, key).configured:
        raise planner.PlanError(comp_settings.ADMIN_MESSAGE)
    fresh=cog.store.current(guild.id)
    if not fresh or fresh[0]!=sid:
        return "Tournament changed; imported player statistics were preserved but no active fixture was updated."
    bound=cog.flow.raw_binding(guild.id,sid,fixture["id"])
    if bound!=(source.id,source.channel.id):
        if bound or not cog.flow.bind_raw(guild.id,sid,fixture["id"],source.id,source.channel.id):
            if cog.flow.raw_binding(guild.id,sid,fixture["id"])!=(source.id,source.channel.id):
                return "Statistics imported, but the fixture was already linked or the tournament changed; review +auto."
    note=await cog.publisher.record_rpwr(guild,sid,fixture,source.id,rows,rosters)
    for metric in ("highest","wickets","fantasy"):
        cog.flow.enqueue(guild.id,sid,metric,str(source.id),{"competition":key})
    cog.wake.set()
    return f"Active match {flow.match_no(fresh[2],fixture['id'])}: {note}"


async def open_from_post(ctx,state,message,which=""):
    import re
    from cogs.matches.matchday import parse_fixtures
    from cogs.tournaments.tournament_admin import staff
    cog,sid,_,plan=state
    if not await staff(cog.bot,ctx.author,ctx.guild,ctx.channel.id):
        return await ctx.send("You need permission to manage the active tournament.")
    # A copied or historical schedule must not open matches in the new season.
    if getattr(getattr(message,"guild",None),"id",None)!=ctx.guild.id:
        return await ctx.send("Reply to the active tournament's posted schedule in this server.")
    key=cog.flow.schedule_post(ctx.guild.id,sid,message.channel.id,message.id)
    if not key:
        return await ctx.send("That is not a published schedule from the active +auto tournament.")
    parts=key.split(":")
    if len(parts)!=5:
        return await ctx.send("Schedule record is invalid. Repost from +auto.")
    try:
        stage_id,rnd=int(parts[1]),int(parts[2])
    except ValueError:
        return await ctx.send("Schedule record is invalid. Repost from +auto.")
    if which and not re.fullmatch(r"\s*#?\d+\s*",which):
        return await ctx.send("Use +openmatch or +openmatch <match number>.")
    wanted=int(which.strip().lstrip("#")) if which.strip() else None
    # Read only the match numbers actually present in this recorded post.
    _,posted=parse_fixtures(message.content or "")
    numbers={str(x["match_no"]) for x in posted}
    active_rounds={(s["id"],r) for s,r in flow.current_rounds(plan)}
    released=dict(cog.flow.released(ctx.guild.id,sid))
    mapping=flow.match_numbers(plan)
    fixtures=[f for stage in plan["stages"] if stage["id"]==stage_id
              for f in stage["fixtures"] if f["round"]==rnd
              and (stage_id,rnd) in active_rounds and f["winner"] is None
              and str(mapping[f["id"]]) in numbers and f["id"] in released
              and (wanted is None or mapping[f["id"]]==wanted)]
    if not fixtures:
        return await ctx.send("No eligible unfinished match from the current round in that schedule.")
    fresh=cog.store.current(ctx.guild.id)
    if not fresh or fresh[:2]!=(sid,state[2]):
        return await ctx.send("The tournament changed. Reopen the schedule.")
    queued=sum(cog.flow.enqueue(ctx.guild.id,sid,"open",f["id"],{"fixture":f["id"]},manual=True) is not None
               for f in fixtures)
    cog.wake.set()
    await ctx.send(f"Queued {queued} match(es) from the active tournament. Check +auto → Approvals / activity.")
