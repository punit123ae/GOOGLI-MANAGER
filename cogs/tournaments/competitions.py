"""Guild-local competition metadata; existing statistics keys are never rewritten."""
import sqlite3
import uuid
import discord
from discord.ext import commands

MAIN = "MAIN TOURNAMENT"
GATE = "THE LAST GATE"
ALIASES = {"main": MAIN, "main tournament": MAIN, "kashmir titans s1": MAIN, "last gate": GATE, "the last gate": GATE}
PAGE_PREV = "__competition_prev__"
PAGE_NEXT = "__competition_next__"

def norm(name):
    return " ".join(str(name or "").split()).casefold()

def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS competition_catalog (
        guild_id INTEGER NOT NULL, storage_key TEXT NOT NULL, label TEXT NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id,storage_key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS competition_defaults (
        guild_id INTEGER PRIMARY KEY, storage_key TEXT NOT NULL)""")

def catalog(db, gid, *, archived=False):
    ensure(db)
    data = {MAIN: ("Main Tournament", False)}
    for table in ("stats_imports", "recorded_scores", "batter_catch_events", "batter_catch_channel_competition"):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            cols = {r[1] for r in db.execute("PRAGMA table_info("+table+")")}
            if {"guild_id","competition"} <= cols:
                for (key,) in db.execute("SELECT DISTINCT competition FROM "+table+" WHERE guild_id=?", (gid,)):
                    if key:
                        data.setdefault(key, (key, False))
    for key, label, hidden in db.execute("SELECT storage_key,label,archived FROM competition_catalog WHERE guild_id=?", (gid,)):
        data[key] = (label, bool(hidden))
    return {k:label for k,(label,hidden) in data.items() if archived or not hidden}

def default(db,gid):
    entries = catalog(db,gid)
    row = db.execute("SELECT storage_key FROM competition_defaults WHERE guild_id=?", (gid,)).fetchone()
    return row[0] if row and row[0] in entries else MAIN

def resolve(db,gid,name="", *, archived=False):
    entries = catalog(db,gid,archived=archived)
    if not norm(name):
        return default(db,gid)
    # Stable IDs and legacy aliases remain usable after display-name changes.
    if name in entries:
        return name
    wanted = norm(name)
    alias = ALIASES.get(wanted)
    if alias in entries:
        return alias
    hits = [k for k,v in entries.items() if norm(v)==wanted or norm(k)==wanted]
    return hits[0] if len(hits)==1 else None

def label(db,gid,key):
    return catalog(db,gid,archived=True).get(key,key)

def checked_name(name):
    name = " ".join(str(name).split())
    if not name or len(name)>80 or "|" in name or norm(name).startswith("comp:") or norm(name) in (PAGE_PREV, PAGE_NEXT):
        raise ValueError("Use a name of 1–80 characters without |.")
    return name

def create(db,gid,name):
    name = checked_name(name)
    with db:
        entries = catalog(db,gid,archived=True)
        if resolve(db,gid,name,archived=True) or ALIASES.get(norm(name)) == MAIN:
            raise ValueError("That competition name is already reserved or in use.")
        key = GATE if norm(name) in ("last gate","the last gate") else "comp:"+uuid.uuid4().hex
        db.execute("INSERT INTO competition_catalog(guild_id,storage_key,label) VALUES(?,?,?)",(gid,key,name))
    return key

def rename(db,gid,key,name):
    name = checked_name(name)
    with db:
        entries = catalog(db,gid)
        if key not in entries:
            raise ValueError("Competition not found.")
        other = resolve(db,gid,name,archived=True)
        if other is not None and other != key or norm(name) in ("main","main tournament","kashmir titans s1") and key != MAIN or norm(name) in ("last gate","the last gate") and key != GATE:
            raise ValueError("That competition name is already reserved or in use.")
        db.execute("""INSERT INTO competition_catalog(guild_id,storage_key,label) VALUES(?,?,?)
            ON CONFLICT(guild_id,storage_key) DO UPDATE SET label=excluded.label""",(gid,key,name))

def archive(db,gid,key):
    with db:
        entries = catalog(db,gid)
        if key==MAIN or key not in entries:
            raise ValueError("Main Tournament cannot be archived, or competition not found.")
        db.execute("""INSERT INTO competition_catalog(guild_id,storage_key,label,archived) VALUES(?,?,?,1)
            ON CONFLICT(guild_id,storage_key) DO UPDATE SET archived=1""",(gid,key,entries[key]))
        db.execute("DELETE FROM competition_defaults WHERE guild_id=? AND storage_key=?",(gid,key))

def restore(db,gid,key):
    with db:
        if not db.execute("UPDATE competition_catalog SET archived=0 WHERE guild_id=? AND storage_key=? AND archived=1",(gid,key)).rowcount:
            raise ValueError("Archived competition not found.")

def options(db, gid, selected=None, page=None, *, allowed=None):
    entries = catalog(db, gid)
    if allowed is not None:
        entries = {key: label for key, label in entries.items() if key in allowed}
    keys = list(entries)
    size = 23 if len(keys) > 25 else 25
    pages = max(1, (len(keys) + size - 1) // size)
    if page is None:
        page = keys.index(selected) // size if selected in keys else 0
    page = max(0, min(page, pages - 1))
    result = [discord.SelectOption(label=entries[k][:100], value=k, default=k == selected)
              for k in keys[page * size:(page + 1) * size]]
    if page > 0:
        result.append(discord.SelectOption(label=f"Previous competitions ({page}/{pages})", value=PAGE_PREV))
    if page + 1 < pages:
        result.append(discord.SelectOption(label=f"Next competitions ({page+2}/{pages})", value=PAGE_NEXT))
    return result


class CompetitionMenu(discord.ui.Select):
    """Shared paginated menu; navigation changes options, never selects data."""
    def __init__(self, db, gid, selected=None, *, allowed=None, **kwargs):
        self.db, self.gid, self.selected = db, gid, selected
        self.allowed = allowed
        keys = [key for key in catalog(db, gid) if allowed is None or key in allowed]
        self.competition_page = keys.index(selected) // (23 if len(keys)>25 else 25) if selected in keys else 0
        super().__init__(min_values=1, max_values=1,
                         options=options(db, gid, selected, self.competition_page, allowed=allowed), **kwargs)

    async def navigate(self, interaction):
        value = self.values[0]
        if value not in (PAGE_PREV, PAGE_NEXT):
            return False
        keys = [key for key in catalog(self.db, self.gid) if self.allowed is None or key in self.allowed]
        size = 23 if len(keys)>25 else 25
        self.competition_page = max(0, min(self.competition_page + (1 if value==PAGE_NEXT else -1), (len(keys)-1)//size))
        self.options = options(self.db, self.gid, self.selected, self.competition_page, allowed=self.allowed)
        await interaction.response.edit_message(view=self.view)
        return True


class Competitions(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        ensure(bot.db)
        bot.db.commit()

    @commands.command(name="competition", aliases=["comp"])
    @commands.guild_only()
    async def competition(self,ctx,action="list",*,argument=""):
        from cogs.admin.utility import owner_or_whitelisted, is_bot_owner_id
        db,gid=self.bot.db,ctx.guild.id
        action=action.lower()
        if action not in ("list","info"):
            if not (ctx.author.guild_permissions.manage_guild or is_bot_owner_id(self.bot,ctx.author.id) or await owner_or_whitelisted(ctx,"competition")):
                return await ctx.reply("**Permission required.** Competition management is restricted to authorized server staff.",mention_author=False)
        try:
            if action=="list":
                entries=catalog(db,gid,archived=True)
                active=catalog(db,gid)
                lines=["**Competitions**"]
                if len(active)>25:
                    lines.append("Use Previous/Next competitions in the dropdown to browse every active competition.")
                for key,name in entries.items():
                    lines.append(f"• {discord.utils.escape_markdown(name)}"+(" (archived)" if key not in active else " (default)" if key==default(db,gid) else ""))
                for line in lines[1:]:
                    if len(lines[0])+len(line)>1800:
                        await ctx.send(lines[0],allowed_mentions=discord.AllowedMentions.none())
                        lines[0]=""
                    lines[0]+="\n"+line
                return await ctx.send(lines[0],allowed_mentions=discord.AllowedMentions.none())
            if action=="create":
                key=create(db,gid,argument)
                msg=f"Created **{label(db,gid,key)}**. Run `+compsettings` and save the settings before importing with `+as`."
            elif action=="rename":
                old,sep,new=argument.partition("|")
                key=resolve(db,gid,old.strip())
                if not sep or not old.strip() or key is None:
                    raise ValueError("**Usage:** `+competition rename old name | new name`")
                rename(db,gid,key,new)
                msg=f"Renamed to **{label(db,gid,key)}**; statistics unchanged."
            elif action in ("delete","archive"):
                name,sep,confirm=argument.partition("|")
                if not name.strip():
                    raise ValueError("Specify a competition name.")
                key=resolve(db,gid,name.strip())
                if key is None:
                    raise ValueError("Competition not found.")
                if not sep or norm(confirm)!="confirm":
                    return await ctx.send("**Confirm archive**\nHistorical statistics will be retained. Run: `+competition archive "+label(db,gid,key)+" | confirm`",allowed_mentions=discord.AllowedMentions.none())
                archive(db,gid,key)
                msg="**Competition archived.** Historical statistics have been retained."
            elif action=="restore":
                key=resolve(db,gid,argument,archived=True) if argument.strip() else None
                restore(db,gid,key)
                msg="**Competition restored.** It is available again."
            elif action == "linkstage":
                from cogs.standings.points_table import find_stage
                stage_name, sep, label_name = argument.partition("|")
                if not sep or not stage_name.strip() or not label_name.strip():
                    raise ValueError("**Usage:** `+competition linkstage <legacy stage> | <competition>`")
                stage = find_stage(gid, stage_name)
                key = resolve(db, gid, label_name.strip())
                points = self.bot.get_cog("PointsTable")
                if stage is None or key is None or points is None:
                    raise ValueError("Legacy stage or active competition not found.")
                points.link_stage_competition(gid, stage[0], key)
                msg = f"Linked **{stage[1]}** to **{label(db, gid, key)}**."
            elif action in ("info","default"):
                key=resolve(db,gid,argument,archived=action=="info") if argument.strip() else None
                if key is None:
                    raise ValueError("Competition not found.")
                if action=="default":
                    with db:
                        db.execute("INSERT INTO competition_defaults VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET storage_key=excluded.storage_key",(gid,key))
                    msg=f"Default competition: **{label(db,gid,key)}**."
                else:
                    count=db.execute("SELECT COUNT(*) FROM stats_imports WHERE guild_id=? AND competition=?",(gid,key)).fetchone()[0]
                    msg=f"**{label(db,gid,key)}** — {count} imported matches. ID: {key}"
            else:
                raise ValueError("Use list, create, rename, archive, restore, info, default or linkstage.")
        except ValueError as exc:
            msg=str(exc)
        await ctx.send(msg,allowed_mentions=discord.AllowedMentions.none())
