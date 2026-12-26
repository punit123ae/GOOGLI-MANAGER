"""Bounded read-only enrichments for the website mirror; never export raw Discord content."""
import json
import base64
import io
from datetime import datetime, timezone
import logging
import sqlite3
from collections import defaultdict, Counter
from contextlib import closing
from itertools import combinations
from types import SimpleNamespace

log = logging.getLogger(__name__)


def db_open(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    return db


def present(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def text(value, limit=120):
    return str(value or '')[:limit]


def score_rows(root, gid, keys, pid):
    """Use the actual bot's stats formulas, preserve aggregate vs per-match distinction."""
    from cogs.statistics.stats import totals, fantasy_raw_points
    from cogs.statistics.player_ratings import rate_player
    from cogs.statistics.recorded_fielding import fielding_totals
    scores, reports, names = [], [], defaultdict(list)
    with closing(db_open(root / 'matches.db')) as db:
        db.execute('BEGIN')
        team_join = 'LEFT JOIN match_teams t ON t.source_message_id=p.source_message_id AND t.user_id=p.user_id' if present(db, 'match_teams') else ''
        team_expr = 't.team_name' if team_join else 'NULL'
        field_join = 'LEFT JOIN player_match_fielding f ON f.source_message_id=p.source_message_id AND f.user_id=p.user_id' if present(db, 'player_match_fielding') else ''
        fields = 'COALESCE(f.catches_taken,0) AS catches,COALESCE(f.catches_dropped,0) AS dropped' if field_join else '0 AS catches,0 AS dropped'
        # Limit computation, not just output. Fail closed if the scope exceeds the budget.
        rows = db.execute(f'''SELECT i.competition,i.imported_at,p.source_message_id,p.user_id,
          p.runs,p.balls_faced,p.runs_conceded,p.balls_bowled,p.wickets,p.not_out,{fields},{team_expr} AS team
          FROM stats_imports i JOIN player_match_stats p ON p.source_message_id=i.source_message_id
          {team_join} {field_join} WHERE i.guild_id=? ORDER BY i.imported_at,p.source_message_id,p.user_id LIMIT 50001''', (gid,)).fetchall()
        if len(rows)>50000: raise ValueError('Detailed history exceeds scan budget')
        main_field={r[0]:(int(r[1] or 0),int(r[2] or 0)) for r in db.execute('SELECT user_id,catches_caught,catches_dropped FROM fielding_stats WHERE guild_id=?',(gid,))} if present(db,'fielding_stats') else {}
        settings = dict(db.execute(
            "SELECT competition,fielding_enabled FROM competition_settings WHERE guild_id=?", (gid,)
        )) if present(db, "competition_settings") else {}
        rating_catches = {}
        by_player, by_match = defaultdict(list), defaultdict(list)
        for row in rows:
            r=dict(row)
            if r['competition'] not in keys: continue
            by_player[(r['competition'],r['user_id'])].append(r)
            by_match[(r['competition'],r['source_message_id'])].append(r)
        for (comp,uid),rs in by_player.items():
            t=totals(rs); bat,bowl,total=fantasy_raw_points(rs,t)
            caught,dropped=main_field.get(uid,(0,0)) if comp=='MAIN TOURNAMENT' else (sum(r['catches'] for r in rs),sum(r['dropped'] for r in rs))
            field=caught*5-dropped*10
            if comp not in rating_catches:
                rating_catches[comp] = fielding_totals(db, gid, comp)
            official = rate_player(rs, *rating_catches[comp].get(uid, (0, 0)),
                                   fielding_enabled=settings.get(comp) != 0)
            scores.append(dict(competition=comp,player=pid(uid),bat=official.batting,bowl=official.bowling,field=official.fielding,overall=official.overall,role=official.role,fantasy=round(total+field,2),bat_fantasy=round(bat,2),bowl_fantasy=round(bowl,2),dropped=dropped,best_runs=max(r['runs'] for r in rs),best_wickets=max(r['wickets'] for r in rs),fifties=sum(50<=r['runs']<100 for r in rs),hundreds=sum(r['runs']>=100 for r in rs)))
        for (comp,mid),rs in reversed(list(by_match.items())):
            if len(rs)>100: raise ValueError('Imported scorecard exceeds 100 players')
            reports.append(dict(id=pid(mid),competition=comp,imported=float(rs[0]['imported_at']),rows=[[pid(r['user_id']),text(r['team']),r['runs'],r['balls_faced'],r['wickets'],r['balls_bowled'],r['runs_conceded'],r['catches'],r['not_out'],round(fantasy_raw_points([r])[2]+r['catches']*5-r['dropped']*10,2)] for r in rs]))
    return scores,reports


def standings(root,gid):
    group_path, points_path = root/'groups_schedule.db',root/'points_table.db'
    if not group_path.is_file() or not points_path.is_file(): return []
    out=[]
    with closing(db_open(group_path)) as g, closing(db_open(points_path)) as p, closing(db_open(root/'matches.db')) as m:
        g.execute('BEGIN');p.execute('BEGIN');m.execute('BEGIN')
        stages=dict(g.execute('SELECT stage_key,stage_name FROM tournament_stages WHERE guild_id=? ORDER BY created_at,rowid',(gid,)))
        groups=g.execute('SELECT group_key,group_name FROM group_styles WHERE guild_id=? ORDER BY position',(gid,)).fetchall()
        first=next(iter(stages),str(groups[0][0]).split('::',1)[0] if groups else '')
        pts={r[0]:(r[1],r[2]) for r in p.execute('SELECT team_name_key,matches_won,matches_lost FROM team_points WHERE guild_id=?',(gid,))}
        histories={r[0] for r in p.execute('SELECT DISTINCT team_name_key FROM team_match_history WHERE guild_id=?',(gid,))}
        spots=m.execute('SELECT spots FROM qualify_settings WHERE guild_id=?',(gid,)).fetchone() if present(m,'qualify_settings') else None
        for group,label in groups:
            stage=group.split('::',1)[0]; entries=[]; mapping={}
            for name,k in g.execute('SELECT team_name,team_name_key FROM team_groups WHERE guild_id=? AND group_key=? ORDER BY team_name COLLATE NOCASE',(gid,group)):
                legacy=k.split('::',1)[-1]; storage=legacy if stage==first and k not in pts and k not in histories and (legacy in pts or legacy in histories) else k
                w,l=pts.get(storage,(0,0)); entries.append([text(name),int(w),int(l),int(w)*2]);mapping[storage]=name
            if not entries: continue
            if len(entries)>100 or len({r[0].casefold() for r in entries})!=len(entries):raise ValueError('Invalid or oversized standings group')
            names={r[0].casefold():r[0] for r in entries}
            fixtures=[(a,b,day) for a,b,day in g.execute('SELECT team_one,team_two,day_no FROM generated_fixtures WHERE guild_id=? AND group_key=? ORDER BY day_no,id',(gid,group))]
            fmt=g.execute('SELECT matches_per_pair FROM stage_formats WHERE guild_id=? AND stage_key=?',(gid,stage)).fetchone() if present(g,'stage_formats') else None
            inferred=not bool(fixtures)
            if inferred:
                legs=max(1,min(10,int(fmt[0]) if fmt else 1));fixtures=[(a,b,None) for _ in range(legs) for a,b in combinations(names.values(),2)]
            # The bot's qualification engine only counts results within this exact stage/group.
            played=Counter();results=[]
            for w,l in p.execute("SELECT winner_team_key,loser_team_key FROM imported_match_results WHERE guild_id=? AND stage_scope IN ('',?)",(gid,stage)):
                if w in mapping and l in mapping and w!=l:
                    a,b=mapping[w],mapping[l];played[frozenset((a.casefold(),b.casefold()))]+=1;results.append([text(a),text(b)])
            seen=Counter();remaining=[]
            for a,b,day in fixtures:
                a,b=names.get(a.casefold()),names.get(b.casefold())
                if not a or not b or a==b:continue
                pair=frozenset((a.casefold(),b.casefold()));seen[pair]+=1
                if seen[pair]>played[pair]:remaining.append([text(a),text(b),day])
            if len(remaining)>1000 or len(results)>1000:raise ValueError('Oversized stage history')
            out.append(dict(key=text(group,160),stage=text(stages.get(stage,stage)),name=text(label),spots=max(1,min(len(entries),int(spots[0]) if spots else 2)),rows=sorted(entries,key=lambda r:(-r[3],-r[1],r[0].casefold())),remaining=remaining,results=results,inferred=inferred))
    return out


def parse_time(value):
    if isinstance(value,(int,float)):return float(value)
    value=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    return value.replace(tzinfo=timezone.utc).timestamp() if value.tzinfo is None else value.timestamp()


def team_logos(root,gid):
    from PIL import Image
    path=root/'team_registration.db'
    if not path.is_file():return []
    out=[]
    with closing(db_open(path)) as db:
        if 'logo_data' not in {r[1] for r in db.execute('PRAGMA table_info(registered_teams)')}:return []
        for tid,blob in db.execute("SELECT id,logo_data FROM registered_teams WHERE guild_id=? AND status='approved' AND logo_data IS NOT NULL AND length(logo_data)<=2000000 ORDER BY id LIMIT 100",(gid,)):
            try:
                with Image.open(io.BytesIO(blob)) as im:
                    if im.width*im.height>4000000:continue
                    im.thumbnail((96,96));im=im.convert('RGBA');buf=io.BytesIO();im.save(buf,'PNG',optimize=True)
                value=base64.b64encode(buf.getvalue()).decode('ascii')
                if len(value)<=25000:out.append([str(tid),value])
            except (OSError,ValueError,TypeError,Image.DecompressionBombError):continue
    return out


def transfers(root,gid,pid):
    path=root/'team_registration.db'
    if not path.is_file():return []
    with closing(db_open(path)) as db:
        if not present(db,'player_team_transfers'):return []
        return [[pid(r[0]),text(r[1]),text(r[2]),parse_time(r[3])] for r in db.execute('SELECT user_id,old_team_name,new_team_name,transferred_at FROM player_team_transfers WHERE guild_id=? ORDER BY id DESC LIMIT 1000',(gid,))]


def auction_archive(root,gid):
    path=root/'auction.db'
    if not path.is_file():return []
    with closing(db_open(path)) as db:
        db.execute('BEGIN')
        # Roster history only. Do not expose balances, bids, internal events, or user IDs.
        return [dict(auction=text(r[0]),team=text(r[1]),player=text(r[2]),status=text(r[3])) for r in db.execute('''SELECT a.name,t.name,p.name,p.status FROM auctions a JOIN auction_players p ON p.auction_id=a.id LEFT JOIN auction_teams t ON t.id=p.team_id AND t.auction_id=a.id AND t.guild_id=a.guild_id WHERE a.guild_id=? AND p.status IN ('sold','unsold') ORDER BY a.id DESC,p.id DESC LIMIT 1000''',(gid,))]


def tracked(root,gid,pid,channels,resolver):
    """Only configured channels that the bot has independently verified are member-visible."""
    if not channels:return []
    from cogs.statistics import ballparse
    from cogs.statistics.balltrack import BallTrack
    out=[]
    with closing(db_open(root/'matches.db')) as db:
        if not present(db,'ball_channels') or not present(db,'ball_raw'):return []
        db.execute('BEGIN')
        fixed=dict(ballparse.FIXED_EMOJI)
        if present(db,'ball_emoji'):
            fixed.update({r[0]:(r[1],int(r[2])) for r in db.execute('SELECT emoji_id,kind,value FROM ball_emoji')})
        for (channel,) in db.execute('SELECT channel_id FROM ball_channels WHERE guild_id=? ORDER BY started_at DESC',(gid,)):
            if channel not in channels:continue
            n=db.execute('SELECT COUNT(*) FROM ball_raw WHERE guild_id=? AND channel_id=?',(gid,channel)).fetchone()[0]
            if n>20000:continue
            # Channel snowflakes are globally unique. Reject any inconsistent row before using the bot's parser.
            if db.execute('SELECT 1 FROM ball_raw WHERE channel_id=? AND guild_id<>? LIMIT 1',(channel,gid)).fetchone():continue
            reader=SimpleNamespace(bot=SimpleNamespace(db=db))
            for m in BallTrack._matches(reader,channel)[-5:]:
                snap=m.get('snap')
                if not snap:continue
                captured=db.execute('SELECT message_id,ts,embeds FROM ball_raw WHERE guild_id=? AND channel_id=? AND ts>=? AND ts<? ORDER BY id LIMIT 12001',(gid,channel,m['start'],m['end'])).fetchall()
                if not captured or len(captured)>12000:continue
                result=ballparse.analyse([(r[0],r[1],json.loads(r[2] or '[]')) for r in captured],resolver=resolver,fixed=fixed)
                balls=[]
                for b in result['balls']:
                    if b.get('innings') not in ('ONE','TWO') or not isinstance(b.get('ball'),int) or b['ball']<1 or not isinstance(b.get('runs'),int) or b['runs']<0:continue
                    if b.get('bat_runs') is not None and (not isinstance(b['bat_runs'],int) or b['bat_runs']<0):continue
                    balls.append([b['innings'],b['ball'],b['runs'],int(bool(b['wicket'])),b.get('bat_runs'),pid(b['striker_id']) if b.get('striker_id') else '',pid(b['bowler_id']) if b.get('bowler_id') else '',b.get('source')=='timeline'])
                out.append(dict(id=pid(m['message_id']),start=float(m['first']),observed=float(captured[-1][1]),ended=bool(snap['ended']),innings=text(snap.get('innings'),20),teams=[[text(t['name']),int(t['runs']),int(t['wickets']),int(t['balls'])] for t in snap.get('teams',[])],balls=balls[:600],problems=len(result.get('problems',[])),truncated=len(balls)>600))
    return sorted(out,key=lambda x:x['observed'],reverse=True)[:20]


def enrich(root,gid,pid,base,channels=(),resolver=None,brand='',color=''):
    """Each independent dataset can fail without interrupting the established sync."""
    detail={'version':1,'brand':text(brand),'color':text(color,7),'available':{},'counts':{}}
    def collect(label,fn):
        try:
            values=fn();detail[label]=values;detail['available'][label]=True;detail['counts'][label]=len(values)
        except Exception:
            detail['available'][label]=False;log.warning('Website enrichment unavailable: %s',label)
    try:
        ratings,reports=score_rows(root,gid,{x['key'] for x in base['competitions']},pid)
        expected={(p['competition'],p['id']) for p in base['players']}
        if {(r['competition'],r['player']) for r in ratings}!=expected: raise ValueError('Concurrent import or deletion; retry on next sync')
        detail.update(ratings=ratings,reports=reports);detail['available'].update(ratings=True,reports=True);detail['counts'].update(ratings=len(ratings),reports=len(reports))
    except Exception:
        detail['available'].update(ratings=False,reports=False);log.warning('Website score enrichment unavailable')
    collect('standings',lambda:standings(root,gid));collect('transfers',lambda:transfers(root,gid,pid));collect('auctions',lambda:auction_archive(root,gid))
    collect('logos',lambda:[a for a in team_logos(root,gid) if a[0] in {t['id'] for t in base['teams']}])
    if channels:collect('tracked',lambda:tracked(root,gid,pid,set(channels),resolver))
    else:detail['available']['tracked']=False
    # Prioritize summary data, then recent records; no silent claim of full history.
    for k,maxlen in [('ratings',3000),('reports',500),('standings',100),('transfers',1000),('auctions',1000),('tracked',20),('logos',100)]:
        if k in detail:detail[k]=detail[k][:maxlen]
    base['details']=detail
    def size():return len(json.dumps(base,ensure_ascii=False,separators=(',',':')).encode())
    for k in ('reports','logos','tracked','auctions','transfers','standings','ratings'):
        while size()>770000 and detail.get(k):detail[k]=detail[k][:len(detail[k])//2]
    if size()>770000:base.pop('details',None)
    return base
