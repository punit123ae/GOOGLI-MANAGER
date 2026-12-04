"""Persistent Googli Manager player auction."""
import sqlite3
import time
from pathlib import Path
import asyncio
import discord
from discord.ext import commands
from cogs.utility import owner_or_whitelisted, is_bot_owner_id

DB = Path(__file__).resolve().parent.parent / "auction.db"

def norm(s):
    return " ".join(str(s or "").casefold().split())

def money(n):
    return f"{int(n):,} HCG"

def amount(s):
    s = str(s or "").strip().lower().replace(",", "").replace("_", "")
    mult = 1
    if s.endswith("k"): mult, s = 1000, s[:-1]
    elif s.endswith("m"): mult, s = 1000000, s[:-1]
    elif s.endswith("b"): mult, s = 1000000000, s[:-1]
    try: n = float(s) * mult
    except (ValueError, TypeError): return None
    if n <= 0 or n > 10**15 or n != n or abs(n-round(n)) > 1e-7: return None
    return int(round(n))

class Auction(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(DB, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS auctions(id INTEGER PRIMARY KEY,guild_id INTEGER,name TEXT,status TEXT,purse INTEGER,base INTEGER,increment INTEGER,max_squad INTEGER,current_player INTEGER,current_bid INTEGER,current_team INTEGER,created_by INTEGER,created_at REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS auction_one_live ON auctions(guild_id) WHERE status IN ('setup','live','paused');
        CREATE TABLE IF NOT EXISTS auction_teams(id INTEGER PRIMARY KEY,auction_id INTEGER,guild_id INTEGER,name TEXT,name_key TEXT,captain INTEGER,purse INTEGER,spent INTEGER DEFAULT 0,UNIQUE(auction_id,name_key),UNIQUE(auction_id,captain));
        CREATE TABLE IF NOT EXISTS auction_players(id INTEGER PRIMARY KEY,auction_id INTEGER,name TEXT,name_key TEXT,category TEXT,base INTEGER,status TEXT DEFAULT 'available',team_id INTEGER,price INTEGER,seq INTEGER,UNIQUE(auction_id,name_key));
        CREATE TABLE IF NOT EXISTS auction_events(id INTEGER PRIMARY KEY,auction_id INTEGER,kind TEXT,payload TEXT,at REAL);
        """)
        cols={r[1] for r in self.db.execute("PRAGMA table_info(auctions)")}
        for col,definition in {"timer_seconds":"INTEGER DEFAULT 20","deadline":"REAL","auto_next":"INTEGER DEFAULT 1","view_channel":"INTEGER","view_message":"INTEGER","next_delay":"INTEGER DEFAULT 3"}.items():
            if col not in cols: self.db.execute(f"ALTER TABLE auctions ADD COLUMN {col} {definition}")
        self.db.commit(); self.timer_tasks={}

    async def cog_load(self):
        await self.bot.wait_until_ready()
        for r in self.db.execute("SELECT id,deadline FROM auctions WHERE status='live' AND current_player IS NOT NULL").fetchall():
            if r["deadline"]: self._schedule(r["id"],max(0,r["deadline"]-time.time()))

    def _schedule(self,aid,delay):
        old=self.timer_tasks.get(aid)
        if old and not old.done(): old.cancel()
        self.timer_tasks[aid]=self.bot.loop.create_task(self._timer(aid,delay))

    async def _timer(self,aid,delay):
        try:
            await asyncio.sleep(max(0,delay)); a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
            if not a or a["status"]!='live' or not a["current_player"] or not a["deadline"]: return
            if a["deadline"]>time.time(): self._schedule(aid,a["deadline"]-time.time()); return
            if a["current_team"]: await self._sell_current(aid)
            else: await self._mark_unsold(aid)
            if a["auto_next"]: await asyncio.sleep(max(0,a["next_delay"] or 0)); await self._auto_next(aid)
        except asyncio.CancelledError: pass
        finally:
            if self.timer_tasks.get(aid) is asyncio.current_task(): self.timer_tasks.pop(aid,None)

    async def _publish(self,aid,note=None):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["view_channel"]: return
        channel=self.bot.get_channel(a["view_channel"])
        if channel is None:
            try: channel=await self.bot.fetch_channel(a["view_channel"])
            except discord.HTTPException: return
        embed=discord.Embed(title=f"🔨 {a['name']} — {a['status'].upper()}",color=discord.Color.gold())
        if a["current_player"]:
            p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
            t=self.db.execute("SELECT name FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone() if a["current_team"] else None
            embed.add_field(name="CURRENT PLAYER",value=f"**{p['name']}**\nBase: {money(p['base'])}\nBid: **{money(a['current_bid'])}**\nHigh team: **{t['name'] if t else 'No bids'}**",inline=False)
            embed.add_field(name="Timer",value=f"{max(0,int((a['deadline'] or time.time())-time.time()))} sec")
        else: embed.add_field(name="CURRENT PLAYER",value="No player on the block.",inline=False)
        queue=self.db.execute("SELECT name,base FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 8",(aid,)).fetchall()
        embed.add_field(name="UP NEXT",value="\n".join(f"• {r['name']} — {money(r['base'])}" for r in queue) or "Queue empty",inline=False)
        if note: embed.description=note
        try:
            if a["view_message"]: msg=await channel.fetch_message(a["view_message"]); await msg.edit(embed=embed)
            else:
                msg=await channel.send(embed=embed); self.db.execute("UPDATE auctions SET view_message=? WHERE id=?",(msg.id,aid)); self.db.commit()
        except discord.NotFound:
            msg=await channel.send(embed=embed); self.db.execute("UPDATE auctions SET view_message=? WHERE id=?",(msg.id,aid)); self.db.commit()
        except discord.HTTPException: pass

    async def _sell_current(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["current_player"] or not a["current_team"]: return False
        p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        t=self.db.execute("SELECT * FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone()
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(aid,t["id"])).fetchone()[0]
        if count>=a["max_squad"] or t["spent"]+a["current_bid"]>t["purse"]: await self._mark_unsold(aid); return False
        self.db.execute("UPDATE auction_teams SET spent=spent+? WHERE id=?",(a["current_bid"],t["id"]))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=? WHERE id=?",(t["id"],a["current_bid"],p["id"]))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?",(aid,))
        self.log(aid,"sold",f"{p['id']}:{t['id']}:{a['current_bid']}"); self.db.commit()
        await self._publish(aid,f"✅ SOLD: {p['name']} → {t['name']} for {money(a['current_bid'])}."); return True

    async def _mark_unsold(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["current_player"]: return
        p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        self.db.execute("UPDATE auction_players SET status='unsold' WHERE id=?",(a["current_player"],))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?",(aid,)); self.db.commit()
        await self._publish(aid,f"⏱️ No bids — {p['name']} marked unsold.")

    async def _auto_next(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or a["status"]!='live' or a["current_player"]: return
        p=self.db.execute("SELECT id FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 1",(aid,)).fetchone()
        if p: await self._nominate(aid,p["id"])
        else: await self._publish(aid,"Queue finished. Re-auction unsold players or end auction.")

    async def _nominate(self,aid,pid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone(); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(pid,)).fetchone()
        if not a or not p or a["status"]!='live' or a["current_player"]: return False
        deadline=time.time()+a["timer_seconds"]
        self.db.execute("UPDATE auction_players SET status='bidding' WHERE id=?",(pid,))
        self.db.execute("UPDATE auctions SET current_player=?,current_bid=?,current_team=NULL,deadline=? WHERE id=?",(pid,p["base"],deadline,aid))
        self.db.commit(); self._schedule(aid,a["timer_seconds"]); await self._publish(aid,f"🔔 Now auctioning **{p['name']}** — base {money(p['base'])}."); return True

    def live(self, gid):
        return self.db.execute("SELECT * FROM auctions WHERE guild_id=? AND status IN ('setup','live','paused') ORDER BY id DESC LIMIT 1",(gid,)).fetchone()

    async def staff(self, ctx):
        return is_bot_owner_id(self.bot,ctx.author.id) or await owner_or_whitelisted(ctx,"auction")

    async def require_staff(self,ctx):
        if await self.staff(ctx): return True
        await ctx.send("Auction staff permission required.")
        return False

    def team(self, aid, q):
        rows=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=?",(aid,)).fetchall()
        key=norm(q)
        exact=[r for r in rows if norm(r["name"])==key or str(r["id"])==key]
        matches=exact or [r for r in rows if norm(r["name"]).startswith(key)]
        return (matches[0],None) if len(matches)==1 else (None,"Team not found or name is ambiguous.")

    def player(self, aid, q, states=("available",)):
        rows=self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status IN (%s) ORDER BY seq"%(",".join("?"*len(states))),(aid,*states)).fetchall()
        key=norm(q)
        exact=[r for r in rows if norm(r["name"])==key or str(r["id"])==key]
        matches=exact or [r for r in rows if norm(r["name"]).startswith(key)]
        return (matches[0],None) if len(matches)==1 else (None,"Player not found or name is ambiguous.")

    def log(self, aid, kind, payload):
        self.db.execute("INSERT INTO auction_events(auction_id,kind,payload,at) VALUES(?,?,?,?)",(aid,kind,payload,time.time()))

    @commands.group(name="auction",invoke_without_command=True)
    async def auction(self,ctx):
        await ctx.send("Auction: create <name> [purse] [base] [increment] [squad cap]; team add <name> <captain ID>; team import; player add <name> [base] [category]; start; nominate <player>; bid <amount>; sold [team]; unsold; next; reauction; pause; resume; end; status; teams; players; purse [team]; squad [team]; undo.")

    @auction.command(name="create")
    async def create(self,ctx,*,args:str):
        if not await self.require_staff(ctx): return
        if not ctx.guild: return
        parts=args.rsplit(maxsplit=4)
        name=args.strip(); purse,base,inc,cap=100_000_000,100_000,100_000,15
        if len(parts)==5 and all(amount(x) for x in parts[1:4]) and parts[4].isdigit():
            name=parts[0]; purse,base,inc=map(amount,parts[1:4]); cap=int(parts[4])
        if not name or not 2<=cap<=50 or min(purse,base,inc)<=0: return await ctx.send("Invalid auction settings.")
        if self.live(ctx.guild.id): return await ctx.send("There is already an active auction.")
        cur=self.db.execute("INSERT INTO auctions(guild_id,name,status,purse,base,increment,max_squad,created_by,created_at) VALUES(?,?, 'setup',?,?,?,?,?,?)",(ctx.guild.id,name,purse,base,inc,cap,ctx.author.id,time.time()))
        self.db.commit()
        await ctx.send(f"Created auction {name} (ID {cur.lastrowid}). Purse {money(purse)}, base {money(base)}, increment {money(inc)}, squad cap {cap}. Add teams and players.")

    @auction.group(name="team",invoke_without_command=True)
    async def team_group(self,ctx): await ctx.send("team add <team name> <captain ID> or team import")

    @team_group.command(name="create")
    async def team_create(self,ctx,*,name:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        try:
            self.db.execute("INSERT INTO auction_teams(auction_id,guild_id,name,name_key,captain,purse) VALUES(?,?,?,?,?,?)",(a["id"],ctx.guild.id,name.strip(),norm(name),ctx.author.id,a["purse"]))
            self.db.commit()
        except sqlite3.IntegrityError: return await ctx.send("Team name already exists, or you already created a team.")
        await ctx.send(f"Created auction team **{name.strip()}**. Captain: {ctx.author.mention}.")

    @team_group.command(name="import")
    async def team_import(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        if not TEAMS_DB.exists(): return await ctx.send("team_registration.db is missing.")
        con=sqlite3.connect(f"file:{TEAMS_DB.as_posix()}?mode=ro",uri=True); con.row_factory=sqlite3.Row
        try: rows=con.execute("SELECT name,captain_id FROM registered_teams WHERE guild_id=? AND status='approved'",(ctx.guild.id,)).fetchall()
        except sqlite3.Error: con.close(); return await ctx.send("Could not read registered teams.")
        con.close(); added=0
        for r in rows:
            try:
                self.db.execute("INSERT INTO auction_teams(auction_id,guild_id,name,name_key,captain,purse) VALUES(?,?,?,?,?,?)",(a["id"],ctx.guild.id,r["name"],norm(r["name"]),r["captain_id"],a["purse"])); added+=1
            except sqlite3.IntegrityError: pass
        self.db.commit(); await ctx.send(f"Imported {added} approved team(s).")

    @auction.group(name="player",invoke_without_command=True)
    async def player_group(self,ctx): await ctx.send("player add <name> [base] [category]; player user <member>; player role <role>")

    @player_group.command(name="add")
    async def player_add(self,ctx,*,args:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        p=args.rsplit(maxsplit=2); name=args.strip(); base=a["base"]; cat="Uncategorized"
        if len(p)==3 and amount(p[1]): name,base,cat=p[0],amount(p[1]),p[2]
        elif len(p)>=2 and amount(p[-1]): name,base=" ".join(p[:-1]),amount(p[-1])
        if not name or not base: return await ctx.send("Invalid player or base price.")
        seq=self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM auction_players WHERE auction_id=?",(a["id"],)).fetchone()[0]
        try: cur=self.db.execute("INSERT INTO auction_players(auction_id,name,name_key,category,base,seq) VALUES(?,?,?,?,?,?)",(a["id"],name,norm(name),cat,base,seq)); self.db.commit()
        except sqlite3.IntegrityError: return await ctx.send("Player already exists in this auction.")
        await ctx.send(f"Added {name} (ID {cur.lastrowid}), base {money(base)}.")

    @player_group.command(name="user")
    async def player_user(self,ctx,member:discord.Member):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        await self._add_player(ctx,a,f"{member.display_name} ({member.id})",a["base"],"Discord member")

    @player_group.command(name="role")
    async def player_role(self,ctx,role:discord.Role):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        added=0
        for member in role.members:
            added+=int(await self._add_player(ctx,a,f"{member.display_name} ({member.id})",a["base"],f"Role: {role.name}",silent=True))
        await ctx.send(f"Added {added} player(s) from {role.mention}; duplicate players skipped.")

    async def _add_player(self,ctx,a,name,base,category,silent=False):
        seq=self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM auction_players WHERE auction_id=?",(a["id"],)).fetchone()[0]
        try:
            self.db.execute("INSERT INTO auction_players(auction_id,name,name_key,category,base,seq) VALUES(?,?,?,?,?,?)",(a["id"],name,norm(name),category,int(base),seq)); self.db.commit()
        except sqlite3.IntegrityError:
            if not silent: await ctx.send("Player already exists.")
            return False
        if not silent: await ctx.send(f"Added **{name}**, base {money(base)}.")
        return True

    @auction.command(name="start")
    async def start(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="setup": return await ctx.send("Auction is not in setup.")
        t=self.db.execute("SELECT COUNT(*) FROM auction_teams WHERE auction_id=?",(a["id"],)).fetchone()[0]
        p=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=?",(a["id"],)).fetchone()[0]
        if t<2 or p<1: return await ctx.send("Need at least two teams and one player.")
        self.db.execute("UPDATE auctions SET status='live',view_channel=? WHERE id=?",(ctx.channel.id,a["id"])); self.db.commit()
        await ctx.send(f"🔨 {a['name']} is LIVE! Staff: +auction nominate <player>."); await self._publish(a["id"],"Auction is live.")

    @auction.command(name="nominate")
    async def nominate(self,ctx,*,query:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        if a["current_player"]: return await ctx.send("Finish the current player first.")
        p,e=self.player(a["id"],query)
        if e: return await ctx.send(e)
        await self._nominate(a["id"],p["id"])
        await ctx.send(f"🔨 **{p['name']}** on the block! Base: **{money(p['base'])}**. Captains: +auction bid <amount>.")

    @auction.command(name="bid")
    async def bid(self,ctx,amount_text:str):
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live" or not a["current_player"]: return await ctx.send("No player is currently bidding.")
        t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone()
        if not t: return await ctx.send("Only registered team captains can bid.")
        v=amount(amount_text); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        minimum=p["base"] if not a["current_team"] else a["current_bid"]+a["increment"]
        if v is None or v<minimum: return await ctx.send(f"Bid must be at least {money(minimum)}.")
        if a["current_team"]==t["id"]: return await ctx.send("Your team already has the highest bid.")
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(a["id"],t["id"])).fetchone()[0]
        remaining=t["purse"]-t["spent"]
        if count>=a["max_squad"]: return await ctx.send("Your squad is full.")
        if v>remaining: return await ctx.send(f"Only {money(remaining)} remains.")
        if remaining-v<(a["max_squad"]-count-1)*a["base"]: return await ctx.send("That bid leaves too little purse to fill the remaining slots at base price.")
        deadline=time.time()+a["timer_seconds"]
        self.db.execute("UPDATE auctions SET current_bid=?,current_team=?,deadline=? WHERE id=?",(v,t["id"],deadline,a["id"]))
        self.log(a["id"],"bid",f"{p['id']}:{t['id']}:{v}"); self.db.commit(); self._schedule(a["id"],a["timer_seconds"])
        await self._publish(a["id"],f"🔨 **{t['name']}** bids **{money(v)}** for **{p['name']}**!")
        await ctx.send(f"🔨 **{t['name']}** bids **{money(v)}** for **{p['name']}**!")

    @auction.command(name="sold")
    async def sold(self,ctx,*,team_name:str=""):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or not a["current_player"]: return await ctx.send("No player on the block.")
        tid=a["current_team"]; price=a["current_bid"]
        if team_name:
            t,e=self.team(a["id"],team_name)
            if e: return await ctx.send(e)
            tid=t["id"]
            if not a["current_team"]: price=self.db.execute("SELECT base FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()[0]
        if not tid: return await ctx.send("No bids. Use +auction unsold or +auction sold <team> to award at base.")
        t=self.db.execute("SELECT * FROM auction_teams WHERE id=?",(tid,)).fetchone(); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(a["id"],tid)).fetchone()[0]
        if count>=a["max_squad"] or t["spent"]+price>t["purse"]: return await ctx.send("Team squad cap or purse exceeded.")
        self.db.execute("UPDATE auction_teams SET spent=spent+? WHERE id=?",(price,tid))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=? WHERE id=?",(tid,price,p["id"]))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?",(a["id"],))
        self.log(a["id"],"sold",f"{p['id']}:{tid}:{price}"); self.db.commit()
        task=self.timer_tasks.get(a["id"])
        if task: task.cancel()
        await self._publish(a["id"],f"✅ SOLD: **{p['name']}** → **{t['name']}** for **{money(price)}**.")
        await ctx.send(f"✅ SOLD: **{p['name']}** → **{t['name']}** for **{money(price)}**.")
        if a["auto_next"]: await asyncio.sleep(a["next_delay"] or 0); await self._auto_next(a["id"])

    @auction.command(name="unsold")
    async def unsold(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or not a["current_player"]: return await ctx.send("No player on the block.")
        p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        await self._mark_unsold(a["id"]); await ctx.send(f"Unsold: {p['name']}.")
        if a["auto_next"]: await asyncio.sleep(a["next_delay"] or 0); await self._auto_next(a["id"])

    @auction.command(name="next")
    async def next(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        if a["current_player"]: return await ctx.send("Complete current player first.")
        await self._auto_next(a["id"])

    @auction.command(name="reauction")
    async def reauction(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        n=self.db.execute("UPDATE auction_players SET status='available' WHERE auction_id=? AND status='unsold'",(a["id"],)).rowcount
        self.db.commit(); await ctx.send(f"Returned {n} unsold players to the pool.")

    @auction.command(name="pause")
    async def pause(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        self.db.execute("UPDATE auctions SET status='paused',deadline=NULL WHERE id=?",(a["id"],)); self.db.commit()
        task=self.timer_tasks.get(a["id"])
        if task: task.cancel()
        await self._publish(a["id"],"Auction paused."); await ctx.send("Auction paused.")

    @auction.command(name="resume")
    async def resume(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="paused": return await ctx.send("Auction is not paused.")
        deadline=time.time()+a["timer_seconds"] if a["current_player"] else None
        self.db.execute("UPDATE auctions SET status='live',deadline=? WHERE id=?",(deadline,a["id"])); self.db.commit()
        if deadline: self._schedule(a["id"],a["timer_seconds"])
        await self._publish(a["id"],"Auction resumed."); await ctx.send("Auction resumed.")

    @auction.command(name="end")
    async def end(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        if a["current_player"]: return await ctx.send("Finish the current player first.")
        self.db.execute("UPDATE auctions SET status='ended' WHERE id=?",(a["id"],)); self.db.commit(); await ctx.send("Auction ended. Use +auction squad <team> for results.")

    @auction.command(name="status")
    async def status(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        counts=self.db.execute("SELECT status,COUNT(*) n FROM auction_players WHERE auction_id=? GROUP BY status",(a["id"],)).fetchall()
        text="\n".join(f"{r['status']}: {r['n']}" for r in counts) or "No players added"
        embed=discord.Embed(title=f"🏆 {a['name']} — {a['status'].upper()}",description=text,color=discord.Color.gold())
        if a["current_player"]:
            p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
            t=self.db.execute("SELECT name FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone() if a["current_team"] else None
            embed.add_field(name="On the block",value=f"{p['name']} • {money(a['current_bid'])} • {t['name'] if t else 'No bids'}")
        await ctx.send(embed=embed)

    @auction.command(name="teams")
    async def teams(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        rows=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? ORDER BY name",(a["id"],)).fetchall()
        await ctx.send("\n".join(f"**{r['name']}** — captain <@{r['captain']}> — {money(r['purse']-r['spent'])} remaining" for r in rows) or "No teams.")

    @auction.command(name="players")
    async def players(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        rows=self.db.execute("SELECT id,name,base,category,status FROM auction_players WHERE auction_id=? ORDER BY seq",(a["id"],)).fetchall()
        lines=[f"{r['id']}. **{r['name']}** — {r['category']} — {money(r['base'])} — {r['status']}" for r in rows]
        for i in range(0,len(lines),20): await ctx.send("\n".join(lines[i:i+20]))

    @auction.command(name="purse")
    async def purse(self,ctx,*,team_name:str=""):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        if team_name: t,e=self.team(a["id"],team_name)
        else:
            t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone(); e=None
        if e or not t: return await ctx.send(e or "Use +auction purse <team>.")
        await ctx.send(f"**{t['name']}**: {money(t['purse']-t['spent'])} remaining of {money(t['purse'])}.")

    @auction.command(name="squad")
    async def squad(self,ctx,*,team_name:str=""):
        a=self.live(ctx.guild.id) or self.db.execute("SELECT * FROM auctions WHERE guild_id=? ORDER BY id DESC LIMIT 1",(ctx.guild.id,)).fetchone()
        if not a: return await ctx.send("No auction results.")
        if team_name: t,e=self.team(a["id"],team_name)
        else:
            t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone(); e=None
        if e or not t: return await ctx.send(e or "Use +auction squad <team>.")
        rows=self.db.execute("SELECT name,price,category FROM auction_players WHERE auction_id=? AND team_id=? ORDER BY price DESC",(a["id"],t["id"])).fetchall()
        if not rows: return await ctx.send(f"{t['name']} has no purchased players.")
        embed=discord.Embed(title=f"{t['name']} — Auction Squad",description="\n".join(f"{i}. **{r['name']}** — {money(r['price'])} ({r['category']})" for i,r in enumerate(rows,1)),color=discord.Color.green())
        embed.set_footer(text=f"Spent {money(t['spent'])} • Remaining {money(t['purse']-t['spent'])} • {len(rows)}/{a['max_squad']} players")
        await ctx.send(embed=embed)

    @auction.command(name="view")
    async def view(self,ctx):
        a=self.live(ctx.guild.id) or self.db.execute("SELECT * FROM auctions WHERE guild_id=? ORDER BY id DESC LIMIT 1",(ctx.guild.id,)).fetchone()
        if not a: return await ctx.send("No auction has been created.")
        self.db.execute("UPDATE auctions SET view_channel=? WHERE id=?",(ctx.channel.id,a["id"])); self.db.commit()
        await self._publish(a["id"]); await ctx.send("Public auction board posted/updated here.")

    @auction.command(name="timer")
    async def timer(self,ctx,seconds:int):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        if not 5<=seconds<=600: return await ctx.send("Timer must be 5–600 seconds.")
        self.db.execute("UPDATE auctions SET timer_seconds=? WHERE id=?",(seconds,a["id"]))
        if a["current_player"]:
            deadline=time.time()+seconds; self.db.execute("UPDATE auctions SET deadline=? WHERE id=?",(deadline,a["id"])); self._schedule(a["id"],seconds)
        self.db.commit(); await self._publish(a["id"],f"No-bid timer: {seconds} seconds."); await ctx.send(f"Timer set to {seconds} seconds.")

    @auction.command(name="autonext")
    async def autonext(self,ctx,mode:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        value={"on":1,"off":0}.get(mode.lower())
        if value is None: return await ctx.send("Use on or off.")
        self.db.execute("UPDATE auctions SET auto_next=? WHERE id=?",(value,a["id"])); self.db.commit()
        await ctx.send(f"Auto-next {'enabled' if value else 'disabled'}.")

    @auction.command(name="nextdelay")
    async def nextdelay(self,ctx,seconds:int):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        if not 0<=seconds<=60: return await ctx.send("Delay must be 0–60 seconds.")
        self.db.execute("UPDATE auctions SET next_delay=? WHERE id=?",(seconds,a["id"])); self.db.commit(); await ctx.send(f"Auto-next delay set to {seconds} seconds.")

    @auction.command(name="undo")
    async def undo(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        ev=self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind='sold' ORDER BY id DESC LIMIT 1",(a["id"],)).fetchone()
        if not ev: return await ctx.send("No sale to undo.")
        try: pid,tid,price=map(int,ev["payload"].split(":"))
        except ValueError: return await ctx.send("Could not safely undo this sale.")
        self.db.execute("UPDATE auction_teams SET spent=MAX(0,spent-?) WHERE id=?",(price,tid))
        self.db.execute("UPDATE auction_players SET status='available',team_id=NULL,price=NULL WHERE id=?",(pid,))
        self.db.execute("DELETE FROM auction_events WHERE id=?",(ev["id"],)); self.db.commit()
        await ctx.send("Undid the latest sale and refunded the team's purse.")

    def cog_unload(self):
        for task in self.timer_tasks.values(): task.cancel()
        self.db.close()

async def setup(bot):
    await bot.add_cog(Auction(bot))
"""Persistent Googli Manager player auction."""
import sqlite3
import time
from pathlib import Path
import asyncio
import discord
from discord.ext import commands
from cogs.utility import owner_or_whitelisted, is_bot_owner_id

DB = Path(__file__).resolve().parent.parent / "auction.db"

def norm(s):
    return " ".join(str(s or "").casefold().split())

def money(n):
    return f"{int(n):,} HCG"

def amount(s):
    s = str(s or "").strip().lower().replace(",", "").replace("_", "")
    mult = 1
    if s.endswith("k"): mult, s = 1000, s[:-1]
    elif s.endswith("m"): mult, s = 1000000, s[:-1]
    elif s.endswith("b"): mult, s = 1000000000, s[:-1]
    try: n = float(s) * mult
    except (ValueError, TypeError): return None
    if n <= 0 or n > 10**15 or n != n or abs(n-round(n)) > 1e-7: return None
    return int(round(n))

class Auction(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(DB, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS auctions(id INTEGER PRIMARY KEY,guild_id INTEGER,name TEXT,status TEXT,purse INTEGER,base INTEGER,increment INTEGER,max_squad INTEGER,current_player INTEGER,current_bid INTEGER,current_team INTEGER,created_by INTEGER,created_at REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS auction_one_live ON auctions(guild_id) WHERE status IN ('setup','live','paused');
        CREATE TABLE IF NOT EXISTS auction_teams(id INTEGER PRIMARY KEY,auction_id INTEGER,guild_id INTEGER,name TEXT,name_key TEXT,captain INTEGER,purse INTEGER,spent INTEGER DEFAULT 0,UNIQUE(auction_id,name_key),UNIQUE(auction_id,captain));
        CREATE TABLE IF NOT EXISTS auction_players(id INTEGER PRIMARY KEY,auction_id INTEGER,name TEXT,name_key TEXT,category TEXT,base INTEGER,status TEXT DEFAULT 'available',team_id INTEGER,price INTEGER,seq INTEGER,UNIQUE(auction_id,name_key));
        CREATE TABLE IF NOT EXISTS auction_events(id INTEGER PRIMARY KEY,auction_id INTEGER,kind TEXT,payload TEXT,at REAL);
        """)
        cols={r[1] for r in self.db.execute("PRAGMA table_info(auctions)")}
        for col,definition in {"timer_seconds":"INTEGER DEFAULT 20","deadline":"REAL","auto_next":"INTEGER DEFAULT 1","view_channel":"INTEGER","view_message":"INTEGER","next_delay":"INTEGER DEFAULT 3"}.items():
            if col not in cols: self.db.execute(f"ALTER TABLE auctions ADD COLUMN {col} {definition}")
        self.db.commit(); self.timer_tasks={}

    async def cog_load(self):
        await self.bot.wait_until_ready()
        for r in self.db.execute("SELECT id,deadline FROM auctions WHERE status='live' AND current_player IS NOT NULL").fetchall():
            if r["deadline"]: self._schedule(r["id"],max(0,r["deadline"]-time.time()))

    def _schedule(self,aid,delay):
        old=self.timer_tasks.get(aid)
        if old and not old.done(): old.cancel()
        self.timer_tasks[aid]=self.bot.loop.create_task(self._timer(aid,delay))

    async def _timer(self,aid,delay):
        try:
            await asyncio.sleep(max(0,delay)); a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
            if not a or a["status"]!='live' or not a["current_player"] or not a["deadline"]: return
            if a["deadline"]>time.time(): self._schedule(aid,a["deadline"]-time.time()); return
            if a["current_team"]: await self._sell_current(aid)
            else: await self._mark_unsold(aid)
            if a["auto_next"]: await asyncio.sleep(max(0,a["next_delay"] or 0)); await self._auto_next(aid)
        except asyncio.CancelledError: pass
        finally:
            if self.timer_tasks.get(aid) is asyncio.current_task(): self.timer_tasks.pop(aid,None)

    async def _publish(self,aid,note=None):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["view_channel"]: return
        channel=self.bot.get_channel(a["view_channel"])
        if channel is None:
            try: channel=await self.bot.fetch_channel(a["view_channel"])
            except discord.HTTPException: return
        embed=discord.Embed(title=f"🔨 {a['name']} — {a['status'].upper()}",color=discord.Color.gold())
        if a["current_player"]:
            p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
            t=self.db.execute("SELECT name FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone() if a["current_team"] else None
            embed.add_field(name="CURRENT PLAYER",value=f"**{p['name']}**\nBase: {money(p['base'])}\nBid: **{money(a['current_bid'])}**\nHigh team: **{t['name'] if t else 'No bids'}**",inline=False)
            embed.add_field(name="Timer",value=f"{max(0,int((a['deadline'] or time.time())-time.time()))} sec")
        else: embed.add_field(name="CURRENT PLAYER",value="No player on the block.",inline=False)
        queue=self.db.execute("SELECT name,base FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 8",(aid,)).fetchall()
        embed.add_field(name="UP NEXT",value="\n".join(f"• {r['name']} — {money(r['base'])}" for r in queue) or "Queue empty",inline=False)
        if note: embed.description=note
        try:
            if a["view_message"]: msg=await channel.fetch_message(a["view_message"]); await msg.edit(embed=embed)
            else:
                msg=await channel.send(embed=embed); self.db.execute("UPDATE auctions SET view_message=? WHERE id=?",(msg.id,aid)); self.db.commit()
        except discord.NotFound:
            msg=await channel.send(embed=embed); self.db.execute("UPDATE auctions SET view_message=? WHERE id=?",(msg.id,aid)); self.db.commit()
        except discord.HTTPException: pass

    async def _sell_current(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["current_player"] or not a["current_team"]: return False
        p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        t=self.db.execute("SELECT * FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone()
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(aid,t["id"])).fetchone()[0]
        if count>=a["max_squad"] or t["spent"]+a["current_bid"]>t["purse"]: await self._mark_unsold(aid); return False
        self.db.execute("UPDATE auction_teams SET spent=spent+? WHERE id=?",(a["current_bid"],t["id"]))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=? WHERE id=?",(t["id"],a["current_bid"],p["id"]))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?",(aid,))
        self.log(aid,"sold",f"{p['id']}:{t['id']}:{a['current_bid']}"); self.db.commit()
        await self._publish(aid,f"✅ SOLD: {p['name']} → {t['name']} for {money(a['current_bid'])}."); return True

    async def _mark_unsold(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or not a["current_player"]: return
        p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        self.db.execute("UPDATE auction_players SET status='unsold' WHERE id=?",(a["current_player"],))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?",(aid,)); self.db.commit()
        await self._publish(aid,f"⏱️ No bids — {p['name']} marked unsold.")

    async def _auto_next(self,aid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone()
        if not a or a["status"]!='live' or a["current_player"]: return
        p=self.db.execute("SELECT id FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 1",(aid,)).fetchone()
        if p: await self._nominate(aid,p["id"])
        else: await self._publish(aid,"Queue finished. Re-auction unsold players or end auction.")

    async def _nominate(self,aid,pid):
        a=self.db.execute("SELECT * FROM auctions WHERE id=?",(aid,)).fetchone(); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(pid,)).fetchone()
        if not a or not p or a["status"]!='live' or a["current_player"]: return False
        deadline=time.time()+a["timer_seconds"]
        self.db.execute("UPDATE auction_players SET status='bidding' WHERE id=?",(pid,))
        self.db.execute("UPDATE auctions SET current_player=?,current_bid=?,current_team=NULL,deadline=? WHERE id=?",(pid,p["base"],deadline,aid))
        self.db.commit(); self._schedule(aid,a["timer_seconds"]); await self._publish(aid,f"🔔 Now auctioning **{p['name']}** — base {money(p['base'])}."); return True

    def live(self, gid):
        return self.db.execute("SELECT * FROM auctions WHERE guild_id=? AND status IN ('setup','live','paused') ORDER BY id DESC LIMIT 1",(gid,)).fetchone()

    async def staff(self, ctx):
        return is_bot_owner_id(self.bot,ctx.author.id) or await owner_or_whitelisted(ctx,"auction")

    async def require_staff(self,ctx):
        if await self.staff(ctx): return True
        await ctx.send("Auction staff permission required.")
        return False

    def team(self, aid, q):
        rows=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=?",(aid,)).fetchall()
        key=norm(q)
        exact=[r for r in rows if norm(r["name"])==key or str(r["id"])==key]
        matches=exact or [r for r in rows if norm(r["name"]).startswith(key)]
        return (matches[0],None) if len(matches)==1 else (None,"Team not found or name is ambiguous.")

    def player(self, aid, q, states=("available",)):
        rows=self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status IN (%s) ORDER BY seq"%(",".join("?"*len(states))),(aid,*states)).fetchall()
        key=norm(q)
        exact=[r for r in rows if norm(r["name"])==key or str(r["id"])==key]
        matches=exact or [r for r in rows if norm(r["name"]).startswith(key)]
        return (matches[0],None) if len(matches)==1 else (None,"Player not found or name is ambiguous.")

    def log(self, aid, kind, payload):
        self.db.execute("INSERT INTO auction_events(auction_id,kind,payload,at) VALUES(?,?,?,?)",(aid,kind,payload,time.time()))

    @commands.group(name="auction",invoke_without_command=True)
    async def auction(self,ctx):
        await ctx.send("Auction: create <name> [purse] [base] [increment] [squad cap]; team add <name> <captain ID>; team import; player add <name> [base] [category]; start; nominate <player>; bid <amount>; sold [team]; unsold; next; reauction; pause; resume; end; status; teams; players; purse [team]; squad [team]; undo.")

    @auction.command(name="create")
    async def create(self,ctx,*,args:str):
        if not await self.require_staff(ctx): return
        if not ctx.guild: return
        parts=args.rsplit(maxsplit=4)
        name=args.strip(); purse,base,inc,cap=100_000_000,100_000,100_000,15
        if len(parts)==5 and all(amount(x) for x in parts[1:4]) and parts[4].isdigit():
            name=parts[0]; purse,base,inc=map(amount,parts[1:4]); cap=int(parts[4])
        if not name or not 2<=cap<=50 or min(purse,base,inc)<=0: return await ctx.send("Invalid auction settings.")
        if self.live(ctx.guild.id): return await ctx.send("There is already an active auction.")
        cur=self.db.execute("INSERT INTO auctions(guild_id,name,status,purse,base,increment,max_squad,created_by,created_at) VALUES(?,?, 'setup',?,?,?,?,?,?)",(ctx.guild.id,name,purse,base,inc,cap,ctx.author.id,time.time()))
        self.db.commit()
        await ctx.send(f"Created auction {name} (ID {cur.lastrowid}). Purse {money(purse)}, base {money(base)}, increment {money(inc)}, squad cap {cap}. Add teams and players.")

    @auction.group(name="team",invoke_without_command=True)
    async def team_group(self,ctx): await ctx.send("team add <team name> <captain ID> or team import")

    @team_group.command(name="create")
    async def team_create(self,ctx,*,name:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        try:
            self.db.execute("INSERT INTO auction_teams(auction_id,guild_id,name,name_key,captain,purse) VALUES(?,?,?,?,?,?)",(a["id"],ctx.guild.id,name.strip(),norm(name),ctx.author.id,a["purse"]))
            self.db.commit()
        except sqlite3.IntegrityError: return await ctx.send("Team name already exists, or you already created a team.")
        await ctx.send(f"Created auction team **{name.strip()}**. Captain: {ctx.author.mention}.")

    @team_group.command(name="import")
    async def team_import(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        if not TEAMS_DB.exists(): return await ctx.send("team_registration.db is missing.")
        con=sqlite3.connect(f"file:{TEAMS_DB.as_posix()}?mode=ro",uri=True); con.row_factory=sqlite3.Row
        try: rows=con.execute("SELECT name,captain_id FROM registered_teams WHERE guild_id=? AND status='approved'",(ctx.guild.id,)).fetchall()
        except sqlite3.Error: con.close(); return await ctx.send("Could not read registered teams.")
        con.close(); added=0
        for r in rows:
            try:
                self.db.execute("INSERT INTO auction_teams(auction_id,guild_id,name,name_key,captain,purse) VALUES(?,?,?,?,?,?)",(a["id"],ctx.guild.id,r["name"],norm(r["name"]),r["captain_id"],a["purse"])); added+=1
            except sqlite3.IntegrityError: pass
        self.db.commit(); await ctx.send(f"Imported {added} approved team(s).")

    @auction.group(name="player",invoke_without_command=True)
    async def player_group(self,ctx): await ctx.send("player add <name> [base price] [category]")

    @player_group.command(name="add")
    async def player_add(self,ctx,*,args:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("Create an auction first.")
        p=args.rsplit(maxsplit=2); name=args.strip(); base=a["base"]; cat="Uncategorized"
        if len(p)==3 and amount(p[1]): name,base,cat=p[0],amount(p[1]),p[2]
        elif len(p)>=2 and amount(p[-1]): name,base=" ".join(p[:-1]),amount(p[-1])
        if not name or not base: return await ctx.send("Invalid player or base price.")
        seq=self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM auction_players WHERE auction_id=?",(a["id"],)).fetchone()[0]
        try: cur=self.db.execute("INSERT INTO auction_players(auction_id,name,name_key,category,base,seq) VALUES(?,?,?,?,?,?)",(a["id"],name,norm(name),cat,base,seq)); self.db.commit()
        except sqlite3.IntegrityError: return await ctx.send("Player already exists in this auction.")
        await ctx.send(f"Added {name} (ID {cur.lastrowid}), base {money(base)}.")

    @auction.command(name="start")
    async def start(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="setup": return await ctx.send("Auction is not in setup.")
        t=self.db.execute("SELECT COUNT(*) FROM auction_teams WHERE auction_id=?",(a["id"],)).fetchone()[0]
        p=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=?",(a["id"],)).fetchone()[0]
        if t<2 or p<1: return await ctx.send("Need at least two teams and one player.")
        self.db.execute("UPDATE auctions SET status='live' WHERE id=?",(a["id"],)); self.db.commit()
        await ctx.send(f"🔨 {a['name']} is LIVE! Staff: +auction nominate <player>.")

    @auction.command(name="nominate")
    async def nominate(self,ctx,*,query:str):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        if a["current_player"]: return await ctx.send("Finish the current player first.")
        p,e=self.player(a["id"],query)
        if e: return await ctx.send(e)
        self.db.execute("UPDATE auction_players SET status='bidding' WHERE id=?",(p["id"],))
        self.db.execute("UPDATE auctions SET current_player=?,current_bid=?,current_team=NULL WHERE id=?",(p["id"],p["base"],a["id"]))
        self.db.commit()
        await ctx.send(f"🔨 **{p['name']}** on the block! Base/current price: **{money(p['base'])}**. Captains: +auction bid <amount>.")

    @auction.command(name="bid")
    async def bid(self,ctx,amount_text:str):
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live" or not a["current_player"]: return await ctx.send("No player is currently bidding.")
        t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone()
        if not t: return await ctx.send("Only registered team captains can bid.")
        v=amount(amount_text); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        minimum=p["base"] if not a["current_team"] else a["current_bid"]+a["increment"]
        if v is None or v<minimum: return await ctx.send(f"Bid must be at least {money(minimum)}.")
        if a["current_team"]==t["id"]: return await ctx.send("Your team already has the highest bid.")
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(a["id"],t["id"])).fetchone()[0]
        remaining=t["purse"]-t["spent"]
        if count>=a["max_squad"]: return await ctx.send("Your squad is full.")
        if v>remaining: return await ctx.send(f"Only {money(remaining)} remains.")
        if remaining-v<(a["max_squad"]-count-1)*a["base"]: return await ctx.send("That bid leaves too little purse to fill the remaining slots at base price.")
        self.db.execute("UPDATE auctions SET current_bid=?,current_team=? WHERE id=?",(v,t["id"],a["id"]))
        self.log(a["id"],"bid",f"{p['id']}:{t['id']}:{v}"); self.db.commit()
        await ctx.send(f"🔨 **{t['name']}** bids **{money(v)}** for **{p['name']}**!")

    @auction.command(name="sold")
    async def sold(self,ctx,*,team_name:str=""):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or not a["current_player"]: return await ctx.send("No player on the block.")
        tid=a["current_team"]; price=a["current_bid"]
        if team_name:
            t,e=self.team(a["id"],team_name)
            if e: return await ctx.send(e)
            tid=t["id"]
            if not a["current_team"]: price=self.db.execute("SELECT base FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()[0]
        if not tid: return await ctx.send("No bids. Use +auction unsold or +auction sold <team> to award at base.")
        t=self.db.execute("SELECT * FROM auction_teams WHERE id=?",(tid,)).fetchone(); p=self.db.execute("SELECT * FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        count=self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=?",(a["id"],tid)).fetchone()[0]
        if count>=a["max_squad"] or t["spent"]+price>t["purse"]: return await ctx.send("Team squad cap or purse exceeded.")
        self.db.execute("UPDATE auction_teams SET spent=spent+? WHERE id=?",(price,tid))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=? WHERE id=?",(tid,price,p["id"]))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL WHERE id=?",(a["id"],))
        self.log(a["id"],"sold",f"{p['id']}:{tid}:{price}"); self.db.commit()
        await ctx.send(f"✅ SOLD: **{p['name']}** → **{t['name']}** for **{money(price)}**.")

    @auction.command(name="unsold")
    async def unsold(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or not a["current_player"]: return await ctx.send("No player on the block.")
        p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
        self.db.execute("UPDATE auction_players SET status='unsold' WHERE id=?",(a["current_player"],))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL WHERE id=?",(a["id"],)); self.db.commit()
        await ctx.send(f"Unsold: {p['name']}.")

    @auction.command(name="next")
    async def next(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        if a["current_player"]: return await ctx.send("Complete current player first.")
        p=self.db.execute("SELECT id FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 1",(a["id"],)).fetchone()
        if not p: return await ctx.send("No available players. Use +auction reauction for unsold players.")
        await ctx.invoke(self.nominate,query=str(p["id"]))

    @auction.command(name="reauction")
    async def reauction(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        n=self.db.execute("UPDATE auction_players SET status='available' WHERE auction_id=? AND status='unsold'",(a["id"],)).rowcount
        self.db.commit(); await ctx.send(f"Returned {n} unsold players to the pool.")

    @auction.command(name="pause")
    async def pause(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="live": return await ctx.send("Auction is not live.")
        self.db.execute("UPDATE auctions SET status='paused' WHERE id=?",(a["id"],)); self.db.commit(); await ctx.send("Auction paused.")

    @auction.command(name="resume")
    async def resume(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a or a["status"]!="paused": return await ctx.send("Auction is not paused.")
        self.db.execute("UPDATE auctions SET status='live' WHERE id=?",(a["id"],)); self.db.commit(); await ctx.send("Auction resumed.")

    @auction.command(name="end")
    async def end(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        if a["current_player"]: return await ctx.send("Finish the current player first.")
        self.db.execute("UPDATE auctions SET status='ended' WHERE id=?",(a["id"],)); self.db.commit(); await ctx.send("Auction ended. Use +auction squad <team> for results.")

    @auction.command(name="status")
    async def status(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        counts=self.db.execute("SELECT status,COUNT(*) n FROM auction_players WHERE auction_id=? GROUP BY status",(a["id"],)).fetchall()
        text="\n".join(f"{r['status']}: {r['n']}" for r in counts) or "No players added"
        embed=discord.Embed(title=f"🏆 {a['name']} — {a['status'].upper()}",description=text,color=discord.Color.gold())
        if a["current_player"]:
            p=self.db.execute("SELECT name FROM auction_players WHERE id=?",(a["current_player"],)).fetchone()
            t=self.db.execute("SELECT name FROM auction_teams WHERE id=?",(a["current_team"],)).fetchone() if a["current_team"] else None
            embed.add_field(name="On the block",value=f"{p['name']} • {money(a['current_bid'])} • {t['name'] if t else 'No bids'}")
        await ctx.send(embed=embed)

    @auction.command(name="teams")
    async def teams(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        rows=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? ORDER BY name",(a["id"],)).fetchall()
        await ctx.send("\n".join(f"**{r['name']}** — captain <@{r['captain']}> — {money(r['purse']-r['spent'])} remaining" for r in rows) or "No teams.")

    @auction.command(name="players")
    async def players(self,ctx):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        rows=self.db.execute("SELECT id,name,base,category,status FROM auction_players WHERE auction_id=? ORDER BY seq",(a["id"],)).fetchall()
        lines=[f"{r['id']}. **{r['name']}** — {r['category']} — {money(r['base'])} — {r['status']}" for r in rows]
        for i in range(0,len(lines),20): await ctx.send("\n".join(lines[i:i+20]))

    @auction.command(name="purse")
    async def purse(self,ctx,*,team_name:str=""):
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        if team_name: t,e=self.team(a["id"],team_name)
        else:
            t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone(); e=None
        if e or not t: return await ctx.send(e or "Use +auction purse <team>.")
        await ctx.send(f"**{t['name']}**: {money(t['purse']-t['spent'])} remaining of {money(t['purse'])}.")

    @auction.command(name="squad")
    async def squad(self,ctx,*,team_name:str=""):
        a=self.live(ctx.guild.id) or self.db.execute("SELECT * FROM auctions WHERE guild_id=? ORDER BY id DESC LIMIT 1",(ctx.guild.id,)).fetchone()
        if not a: return await ctx.send("No auction results.")
        if team_name: t,e=self.team(a["id"],team_name)
        else:
            t=self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?",(a["id"],ctx.author.id)).fetchone(); e=None
        if e or not t: return await ctx.send(e or "Use +auction squad <team>.")
        rows=self.db.execute("SELECT name,price,category FROM auction_players WHERE auction_id=? AND team_id=? ORDER BY price DESC",(a["id"],t["id"])).fetchall()
        if not rows: return await ctx.send(f"{t['name']} has no purchased players.")
        embed=discord.Embed(title=f"{t['name']} — Auction Squad",description="\n".join(f"{i}. **{r['name']}** — {money(r['price'])} ({r['category']})" for i,r in enumerate(rows,1)),color=discord.Color.green())
        embed.set_footer(text=f"Spent {money(t['spent'])} • Remaining {money(t['purse']-t['spent'])} • {len(rows)}/{a['max_squad']} players")
        await ctx.send(embed=embed)

    @auction.command(name="undo")
    async def undo(self,ctx):
        if not await self.require_staff(ctx): return
        a=self.live(ctx.guild.id)
        if not a: return await ctx.send("No active auction.")
        ev=self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind='sold' ORDER BY id DESC LIMIT 1",(a["id"],)).fetchone()
        if not ev: return await ctx.send("No sale to undo.")
        try: pid,tid,price=map(int,ev["payload"].split(":"))
        except ValueError: return await ctx.send("Could not safely undo this sale.")
        self.db.execute("UPDATE auction_teams SET spent=MAX(0,spent-?) WHERE id=?",(price,tid))
        self.db.execute("UPDATE auction_players SET status='available',team_id=NULL,price=NULL WHERE id=?",(pid,))
        self.db.execute("DELETE FROM auction_events WHERE id=?",(ev["id"],)); self.db.commit()
        await ctx.send("Undid the latest sale and refunded the team's purse.")

async def setup(bot):
    await bot.add_cog(Auction(bot))
