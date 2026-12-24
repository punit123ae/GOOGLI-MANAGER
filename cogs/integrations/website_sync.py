"""Read-only website mirror. Explicit guild opt-in; no raw messages or private commands."""
import asyncio
import hashlib
import hmac
import time
import json
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse
from cogs.integrations.website_data import enrich

import aiohttp
from discord.ext import commands, tasks
from cogs.shared.paths import PROJECT_ROOT

log = logging.getLogger(__name__)
ROOT = PROJECT_ROOT

def read_db(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db

def has(db, table):
    return bool(db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', ('table', table)).fetchone())

def extract(root, gid, include_archived=False):
    """Repository schema: matches.db and team_registration.db. No writes."""
    with closing(read_db(root / 'matches.db')) as db:
        db.execute('BEGIN')
        archived_keys=set()
        comps = {r[0]: r[0] for r in db.execute('SELECT DISTINCT competition FROM stats_imports WHERE guild_id=?', (gid,))}
        if has(db, 'competition_catalog'):
            for key, label, archived in db.execute('SELECT storage_key,label,archived FROM competition_catalog WHERE guild_id=?', (gid,)):
                if archived and not include_archived: comps.pop(key, None)
                else:
                    comps[key] = label
                    if archived: archived_keys.add(key)
        field = has(db, 'player_match_fielding')
        join = 'LEFT JOIN player_match_fielding f ON f.source_message_id=p.source_message_id AND f.user_id=p.user_id' if field else ''
        catches = 'COALESCE(f.catches_taken,0)' if field else '0'
        sql = f'''SELECT i.competition,p.user_id,p.runs,p.balls_faced,p.wickets,p.balls_bowled,p.runs_conceded,p.not_out,{catches} AS catches FROM player_match_stats p JOIN stats_imports i ON i.source_message_id=p.source_message_id {join} WHERE i.guild_id=? ORDER BY i.imported_at,p.source_message_id'''
        grouped = {}
        for r in db.execute(sql,(gid,)):
            c, uid = r['competition'], str(r['user_id'])
            if c not in comps: continue
            key = (c,uid)
            if key not in grouped:
                grouped[key] = dict(id=uid,competition=c,runs=0,balls=0,wickets=0,bowled=0,catches=0,matches=0,conceded=0,dismissals=0,trend=[])
            p=grouped[key]
            for a,b in [('runs','runs'),('balls','balls_faced'),('wickets','wickets'),('bowled','balls_bowled'),('catches','catches'),('conceded','runs_conceded')]: p[a]+=int(r[b] or 0)
            p['matches']+=1
            p['dismissals']+=int(not r['not_out'])
            if r['balls_faced']>0 or r['runs']>0:
                p['trend'].append(int(r['runs'])); p['trend']=p['trend'][-20:]
        # +stats uses the server's aggregate fielding table for the main competition.
        # Side competitions use their per-import fielding rows.
        main_catches = {str(r[0]): int(r[1] or 0) for r in db.execute('SELECT user_id,catches_caught FROM fielding_stats WHERE guild_id=?',(gid,))} if has(db,'fielding_stats') else {}
        for (competition, uid), player in grouped.items():
            if competition == 'MAIN TOURNAMENT':
                player['catches'] = main_catches.get(uid,0)
        matches=[dict(r) for r in db.execute('SELECT id,team_a_id,team_b_id,status,start_time FROM matches WHERE guild_id=? ORDER BY start_time DESC LIMIT 1000',(gid,))]
    teams=[]
    if (root/'team_registration.db').exists():
        with closing(read_db(root/'team_registration.db')) as db:
            db.execute('BEGIN')
            for r in db.execute("SELECT id,name,captain_id,vice_captain_id FROM registered_teams WHERE guild_id=? AND status='approved' ORDER BY name",(gid,)):
                members={r['captain_id'],r['vice_captain_id']};members.update(x[0] for x in db.execute('SELECT user_id FROM team_players WHERE team_id=?',(r['id'],)))
                teams.append(dict(id=str(r['id']),name=r['name'],members=sorted(str(x) for x in members if x)))
    return {'competitions':[dict(key=k,label=v,**({'archived':True} if k in archived_keys else {})) for k,v in sorted(comps.items())],'players':list(grouped.values()),'teams':teams,'matches':matches}

def sync_keys(guilds, single, raw):
    """Single guild can keep its existing key; multiple guilds need distinct keys."""
    try:
        keys = json.loads(raw) if raw else {}
        if not isinstance(keys, dict):
            return {}
        result = {}
        for gid in guilds:
            key = keys.get(str(gid), single if len(guilds) == 1 else '')
            if not isinstance(key, str) or not 32 <= len(key) <= 256:
                return {}
            result[gid] = key
        if len(set(result.values())) != len(result):
            return {}
        return result
    except (ValueError, TypeError):
        return {}

def signing_headers(gid, key, payload, timestamp=None):
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    prefix = f'{gid}\n{ts}\n'.encode()
    signature = hmac.new(key.encode(), prefix + payload, hashlib.sha256).hexdigest()
    return {'X-GM-Guild': str(gid), 'X-GM-Time': ts, 'X-GM-Signature': signature,
            'Content-Type': 'application/json'}

def private_player_id(key, gid, uid):
    digest = hmac.new(key.encode(), f'player|{gid}|{uid}'.encode(), hashlib.sha256).digest()
    return str(int.from_bytes(digest[:8], 'big'))

class WebsiteSync(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.url=os.getenv('WEBSITE_SYNC_URL','').strip()
        self.secret=os.getenv('WEBSITE_SYNC_SECRET','')
        self.guilds={int(x) for x in os.getenv('WEBSITE_SYNC_GUILDS','').split(',') if x.strip().isdigit()}
        self.keys=sync_keys(self.guilds,self.secret,os.getenv('WEBSITE_SYNC_KEYS',''))
        self.archives={int(x.strip()) for x in os.getenv('WEBSITE_SYNC_ARCHIVE_GUILDS','').split(',') if x.strip().isdigit()}
        self.track_channels={int(x.strip()) for x in os.getenv('WEBSITE_SYNC_TRACK_CHANNELS','').split(',') if x.strip().isdigit()}
        try: interval=max(60,min(300,int(os.getenv('WEBSITE_SYNC_INTERVAL_SECONDS','300'))))
        except ValueError: interval=300
        self.sync.change_interval(seconds=interval)
        u=urlparse(self.url)
        if self.guilds and self.keys and u.scheme=='https' and u.netloc and not u.username and not u.password and u.path=='/api/sync' and not u.query and not u.fragment:
            self.sync.start()
        else: log.info('Website sync disabled: configure HTTPS endpoint, secret and explicit guild IDs')
    def cog_unload(self): self.sync.cancel()
    @tasks.loop(minutes=5)
    async def sync(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            for gid in sorted(self.guilds):
                guild=self.bot.get_guild(gid)
                if not guild: continue
                try:
                    d=await asyncio.to_thread(extract,ROOT,gid,gid in self.archives)
                    key=self.keys[gid]
                    def name(uid):
                        member=guild.get_member(int(uid)); return str(member.name)[:120] if member else 'Unknown player '+private_player_id(key,gid,uid)[-8:]
                    def role(rid):
                        r=guild.get_role(int(rid));return str(r.name)[:120] if r else 'Team unavailable'
                    for p in d['players']:
                        p['name']=name(p['id'])
                        p['id']=private_player_id(key,gid,p['id'])
                    for t in d['teams']: t['members']=[name(uid) for uid in t['members']]
                    d['matches']=[dict(id=str(m['id']),a=role(m['team_a_id']),b=role(m['team_b_id']),status=m['status'],start=m['start_time']) for m in d['matches']]
                    # Explicit read-only command list; no staff commands or command execution.
                    names=['stats','teaminfo','lb','h2h','compareteams','qualify','xi','awards','insights','similarplayer','points','scout']
                    d['commands']=[dict(name='+'+n,description=str(c.short_doc or 'Read-only reference')[:300]) for n in names if (c:=self.bot.get_command(n))]
                    d.update(guild=str(gid),name=guild.name[:120])
                    # Only explicitly approved channels readable by the default role can be mirrored.
                    channels=[]
                    for cid in sorted(self.track_channels)[:20]:
                        channel=guild.get_channel(cid)
                        if channel is None or not hasattr(channel,'permissions_for'): continue
                        perms=channel.permissions_for(guild.default_role)
                        if perms.view_channel and perms.read_message_history and not any(ow.view_channel is False or ow.read_message_history is False for ow in channel.overwrites.values()): channels.append(cid)
                    aliases={}
                    if channels:
                        for member in guild.members:
                            for label in {member.name,getattr(member,'global_name',None),member.display_name}:
                                if label:
                                    k=label.strip().casefold();aliases[k]=member.id if aliases.get(k,member.id)==member.id else 0
                    from cogs.shared.brand import display_brand
                    pid=lambda uid: private_player_id(key,gid,uid)
                    resolver=lambda label: aliases.get((label or '').strip().casefold()) or None
                    try:
                        d=await asyncio.to_thread(enrich,ROOT,gid,pid,d,channels,resolver,display_brand(guild),'')
                    except Exception:
                        d.pop('details',None)
                        log.warning('Detailed export unavailable; syncing established statistics only')
                    async def send_snapshot(snapshot):
                        payload=json.dumps(snapshot,ensure_ascii=False,separators=(',',':')).encode()
                        if len(payload)>800000: raise ValueError('Snapshot exceeds upload limit')
                        async with session.post(self.url,data=payload,headers=signing_headers(gid,key,payload),allow_redirects=False) as resp:
                            return resp.status
                    status=await send_snapshot(d)
                    # A schema/size rejection of the optional enrichment must not interrupt the original mirror.
                    # Never retry unauthorized, rate-limited, replayed or server-error requests.
                    if status in (400,413) and 'details' in d:
                        d.pop('details',None)
                        log.warning('Detailed website snapshot rejected; retrying established statistics only')
                        status=await send_snapshot(d)
                    if status!=200: log.warning('Website sync failed for enabled guild: HTTP %s',status)
                    else: log.info('Website sync complete for enabled guild')
                except (sqlite3.Error,OSError,ValueError,aiohttp.ClientError,asyncio.TimeoutError): log.exception('Website sync failed for enabled guild')
                except Exception: log.exception('Website sync failed unexpectedly for enabled guild')  # keep the loop alive
    @sync.before_loop
    async def before_sync(self): await self.bot.wait_until_ready()

async def setup(bot): await bot.add_cog(WebsiteSync(bot))
