"""Ball-by-ball parser for Hand Cricket "Match Status" embeds (pure functions, no Discord needed).

A Match Status message is edited live, so the saved versions of one message are a film of the innings. The parser turns
every version into a snapshot (innings, overs, team scores, batters, bowler, timeline) and then compares neighbours:

  * the FIRST batter listed is on strike; strike swaps after 1, 3 or 5 runs and at the end of every over
  * one new ball between two snapshots becomes a ball event (striker, bowler, runs, wicket)
  * more than one new ball is a GAP: nothing is guessed, it is reported
  * a bonus ball (3+3) gives the batter 3 but the team 6: the ball keeps both numbers (bat_runs, runs, bonus)
  * every snapshot is cross-checked: timeline runs == team runs, timeline wickets == wickets, balls == overs
Anything that fails a check is listed by `analyse`, so a wrong number can never slip in silently.
"""
import re
import time

BALLS_PER_OVER = 6
HEADERS = ("innings", "overs", "host", "timeline", "batters", "bowler", "partnership")
TEAM_LINE = re.compile(r"(\d+)\s*/\s*(\d+)\s*\(\s*(\d+)\.(\d+)\s*overs?\s*\)(?:\s*\(\s*RR:\s*([\d.]+)\s*\))?", re.I)
BATTER_LINE = re.compile(r"^(.{1,64}?)\s*:\s*(\d+)\s*\(\s*(\d+)\s*\)\s*runs?\s*$", re.I)
BOWLER_LINE = re.compile(r"^(.{1,64}?)\s*:\s*(\d+)\s*-\s*(\d+)\s*\(\s*(\d+)\.(\d+)\s*overs?\s*\)\s*$", re.I)
OVERS_LINE = re.compile(r"^(\d+)\.(\d+)\s*/\s*(\d+)\.(\d+)$")
EMOJI = re.compile(r"<a?:([A-Za-z0-9_]+):(\d+)>")
WORDS = {"zero": 0, "dot": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


BOT_PLAYER = re.compile(r"^Bot\s*\d+$", re.I)


def is_bot_player(name):
    """Hand Cricket fills short teams with 'Bot1', 'Bot2' ...: they have no Discord account."""
    return bool(BOT_PLAYER.match((name or "").strip()))


def who(name, resolver):
    """(user id or None, kind) for a name from the status embed: 'bot' | 'user' | 'unknown'."""
    if name is None:
        return None, None
    if is_bot_player(name):
        return None, "bot"
    uid = resolver(name) if resolver else None
    return (uid, "user") if uid else (None, "unknown")


def clean(text):
    return re.sub(r"[*`~]", "", text or "").strip()          # markdown only: '_' stays, it is part of names like snorlax_2902


def balls_of(overs, extra):
    return int(overs) * BALLS_PER_OVER + int(extra)


def lines_of(embed):
    """Every visible line of an embed dict, in order (works for field layouts and description layouts alike)."""
    out = []
    if embed.get("description"):
        out.extend(str(embed["description"]).splitlines())
    for field in embed.get("fields") or []:
        out.append(str(field.get("name") or ""))
        out.extend(str(field.get("value") or "").splitlines())
    footer = (embed.get("footer") or {}).get("text")
    if footer:
        out.append(str(footer))                                  # "Match has ended." lives in the footer
    return [ln for ln in (x.strip() for x in out) if ln]


AFK_TEXT = re.compile(r"did not respond in time", re.I)
AFK_LIMIT = 3                                     # AFKs before a batter retires out / a bowler is replaced (twice that: final)


def parse_afk(embeds, content=""):
    """An AFK notice ("**name** did not respond in time. The ball will be replayed again."): its bold names, or None."""
    texts = [(content or "", "")]
    for e in embeds or []:
        text = (e.get("description") or "") + " " + " ".join(str(f.get("value") or "") for f in e.get("fields") or [])
        texts.append((text, (e.get("footer") or {}).get("text") or ""))
    for text, footer in texts:
        if AFK_TEXT.search(text):
            names = [n.strip() for n in re.findall(r"\*\*(.+?)\*\*", text) if n.strip()]
            return {"names": names or [clean(text)[:60]], "footer": footer}
    return None


AFK_FOOTER = re.compile(r"Over\s+(\d+)\.(\d+)")


def afk_balls(footer):
    """Balls already bowled when an AFK notice was posted ("Over 0.1" = 1 ball done, so ball 2 is replayed), or None."""
    m = AFK_FOOTER.search(footer or "")
    return int(m.group(1)) * BALLS_PER_OVER + int(m.group(2)) if m else None


def _afk_innings(latest, done):
    """(innings, is_new_innings) of an AFK notice. On the first ball of innings TWO the last status the tracker saw is
    still innings ONE or the "INNINGS BREAK" one, so the notice belongs to the next innings and its role is filled in
    when the first status of that innings arrives."""
    if latest is None:
        return "ONE", True
    if latest["innings"] not in ("ONE", "TWO"):                  # the "INNINGS BREAK" status: the next ball is in innings TWO
        return "TWO", True
    if latest["innings"] == "ONE" and done is not None and done < latest["overs"]:
        return "TWO", True
    return latest["innings"], False


def _role_of(snap, name):
    if snap["bowler"] and snap["bowler"]["name"] == name:
        return "bowler"
    if any(b["name"] == name for b in snap["batters"]):
        return "batter"
    return None


def rule_events(balls, events):
    """Check the game's AFK / spell rules against the ball log. Returns "rule_violation" events (never `expected`):
    - a bowler who retired (3 AFK) must not bowl the very next ball; after the 6th AFK he must not bowl again that innings
    - a batter declared out (6 AFK) must not face again that innings (a 3-AFK retiree may return at once if the team has no one else)
    - a bowler must not bowl on after completing an over (6, 12... balls): the next over is someone else's
    """
    out = []

    def add(b, detail):
        out.append({"kind": "rule_violation", "innings": b["innings"], "ball": b["ball"], "ts": b.get("ts"), "expected": False,
                    "detail": f"{over_ball(b['ball'])} ({b['innings']}): {detail}"})

    by_inn = {}
    for b in balls:
        by_inn.setdefault(b["innings"], []).append(b)
    for e in events:
        if e["kind"] not in ("retire", "declared_out") or e["ball"] is None:
            continue
        for b in by_inn.get(e["innings"], []):
            if b["ball"] <= e["ball"]:
                continue
            if e["role"] == "bowler" and b["bowler"] == e["name"]:
                if e["afk"] >= 2 * AFK_LIMIT:
                    add(b, f"{e['name']} bowled after his 6th AFK (cannot bowl again)")
                    break
                if b["ball"] == e["ball"] + 1:
                    add(b, f"{e['name']} bowled right after retiring on 3 AFK (should be replaced)")
                break
            if e["role"] == "batter" and b["striker"] == e["name"]:
                if e["kind"] == "declared_out":
                    add(b, f"{e['name']} faced a ball after being declared out")
                    break
                break                        # a retired batter may bat at once when nobody else is left, so only "declared out" is a rule
    for inn, rows in by_inn.items():
        count, last = {}, None
        for b in rows:
            name = b["bowler"]
            if name and last == name and count.get(name, 0) % BALLS_PER_OVER == 0 and count.get(name, 0) > 0:
                add(b, f"{name} bowled on after completing an over")
            if name:
                count[name] = count.get(name, 0) + 1
            last = name
    return out


def _spell_over(balls, innings, bowler, extra):
    """True when `bowler` has just completed a whole number of overs in this innings (his balls, counting `extra` ball not yet
    in the log, divide by 6). A replacement bowler only finishes his own part of an over, so when the retired bowler comes back
    he bowls the rest of HIS over and the next bowler takes over mid-over: that is normal, not an anomaly."""
    n = sum(1 for b in balls if b["innings"] == innings and b["bowler"] == bowler) + extra
    return n > 0 and n % BALLS_PER_OVER == 0


RETIRE_TEXT = re.compile(r"(.+?)\s+(?:was\s+)?afk for \**(\d+)\**\s+balls", re.I)


def parse_retire(embeds):
    """The game's "Batter retired!" / "Bowler retired!" / "Batter out!" (declared out after 6 AFKs) embeds.
    Returns a list (a batter and a bowler can retire in the same message) of
    {"name", "role", "afk": N, "kind": "retire" | "declared_out"}."""
    found = []
    for e in embeds or []:
        title = (e.get("title") or "").lower()
        if not (title.startswith("batter") or title.startswith("bowler")):
            continue
        m = RETIRE_TEXT.search(clean(e.get("description") or ""))
        if not m:
            continue
        declared = "declared out" in (e.get("description") or "").lower()
        found.append({"name": clean(m.group(1)), "role": "batter" if title.startswith("batter") else "bowler",
                      "afk": int(m.group(2)), "kind": "declared_out" if declared else "retire"})
    return found


def afk_status(role, count):
    """What the game's AFK rules say about a player after `count` AFKs in an innings (rules as the host described them)."""
    final = 2 * AFK_LIMIT
    if role == "batter":
        if count >= final:
            return "6th AFK: declared out"
        if count == AFK_LIMIT:
            return "3rd AFK: retires out, bats again at the end"
        if count > AFK_LIMIT:
            return f"{count}/{final} AFK (retired once, back at the end)"
        return f"{count}/{AFK_LIMIT} AFK"
    if role == "bowler":
        if count >= final:
            return "6th AFK: cannot bowl again this match"
        if count == AFK_LIMIT:
            return "3rd AFK: replaced by a new bowler"
        if count > AFK_LIMIT:
            return f"{count}/{final} AFK (replaced once)"
        return f"{count}/{AFK_LIMIT} AFK"
    return f"{count} AFK"


# What each Hand Cricket timeline emoji means, by Discord emoji id (the same in every server). Verified against real
# matches: timeline runs added up to the team score on every ball. More can be added with +balltrack emoji set.
FIXED_EMOJI = {
    "964873483333042256": ("runs", 0),
    "964873524906971236": ("runs", 2),
    "964873576874381353": ("runs", 3),
    "964873629349343262": ("runs", 4),
    "964873674844946452": ("runs", 5),
    "964873753144221716": ("runs", 6),
    "964873804864159744": ("wicket", 0),
    "964972200903995502": ("runs", 8),            # PP4_emoji_33: the 4+4 ball, the team gets 8
}
# How a bonus ball is written ("4+4": the batter gets 4, the team gets 8), by emoji id. Shown by +balltrack emoji.
EMOJI_LABELS = {"964972200903995502": "4+4"}
TIMELINE_WINDOW = 12                              # the timeline only shows the last 12 balls


def emoji_id(token):
    m = EMOJI.fullmatch(token.strip())
    return m.group(2) if m else None


def decode_token(token, learned=None, fixed=None):
    """One timeline entry -> ('runs', n) | ('wicket', 0) | ('unknown', raw).
    Order: the fixed emoji table, then what the game itself taught us, then name guesses."""
    raw = token.strip()
    eid = emoji_id(raw)
    if eid is not None:
        table = FIXED_EMOJI if fixed is None else fixed
        if eid in table:
            return table[eid]
    if learned and raw in learned:
        return learned[raw]
    m = EMOJI.fullmatch(raw)
    word = (m.group(1) if m else raw).strip().lower()
    word = re.sub(r"^(ball|run|runs|score|tl|timeline)_?", "", word)
    if word in ("w", "wk", "wkt", "wicket", "out"):
        return ("wicket", 0)
    if word.isdigit():
        return ("runs", int(word))
    if word in WORDS:
        return ("runs", WORDS[word])
    if "+" in word:
        parts = [p for p in word.split("+") if p.isdigit()]
        if parts and len(parts) == len(word.split("+")):
            return ("runs", sum(int(p) for p in parts))
    return ("unknown", raw)


def parse_status(embeds):
    """Snapshot dict from the raw embeds of one Match Status version, or None when it is not one."""
    for embed in embeds or []:
        lines = lines_of(embed)
        low = [clean(x).lower() for x in lines]
        title = clean(embed.get("title")).lower()
        if title != "match status" and "match status" not in low:
            continue
        snap = {"innings": None, "overs": None, "max_overs": None, "timeline": [], "teams": [], "batters": [],
                "lone_batter": False, "bowler": None, "partnership": None, "ended": False}
        section = None
        for idx, (line, key) in enumerate(zip(lines, low)):
            following = clean(lines[idx + 1]) if idx + 1 < len(lines) else ""
            if TEAM_LINE.search(clean(line)) and not BATTER_LINE.match(clean(line)) and not BOWLER_LINE.match(clean(line)):
                section = None                                   # a team's score line
                continue
            if TEAM_LINE.search(following) and key not in HEADERS:
                section = None                                   # a team's name line
                continue
            if key in HEADERS:
                section = key
                continue
            if key.startswith("match has ended"):
                snap["ended"] = True
                continue
            if section == "innings" and snap["innings"] is None:
                snap["innings"] = clean(line).upper()
            elif section == "overs":
                m = OVERS_LINE.match(clean(line))
                if m:
                    snap["overs"] = balls_of(m.group(1), m.group(2))
                    snap["max_overs"] = balls_of(m.group(3), m.group(4))
            elif section == "timeline":
                snap["timeline_raw"] = line
                snap["timeline"] = [t for t in (x.strip() for x in line.split("|")) if t.replace("\u200b", "").strip()]
            elif section == "batters":
                if "no batsman" in key:
                    snap["lone_batter"] = True
                    continue
                m = BATTER_LINE.match(clean(line))
                if m:
                    snap["batters"].append({"name": m.group(1).strip(), "runs": int(m.group(2)), "balls": int(m.group(3)),
                                            "bold": line.lstrip().startswith("**")})
            elif section == "bowler":
                m = BOWLER_LINE.match(clean(line))
                if m:
                    snap["bowler"] = {"name": m.group(1).strip(), "runs": int(m.group(2)), "wickets": int(m.group(3)),
                                      "balls": balls_of(m.group(4), m.group(5))}
            elif section == "partnership":
                m = re.match(r"^(\d+)\s*\(\s*(\d+)\s*\)$", clean(line))
                if m:
                    snap["partnership"] = (int(m.group(1)), int(m.group(2)))
        # team lines: a "TEAM X" header line followed by "runs/wkts (o.b overs) (RR: x)"
        for i, line in enumerate(lines):
            m = TEAM_LINE.search(clean(line))
            if m and i > 0 and low[i - 1] not in HEADERS and not BATTER_LINE.match(clean(line)):
                snap["teams"].append({"name": clean(lines[i - 1]), "runs": int(m.group(1)), "wickets": int(m.group(2)),
                                      "balls": balls_of(m.group(3), m.group(4))})
        if snap["overs"] is None:
            return None
        return snap
    return None


def batting_team(snap):
    """The team that is batting now: the one whose ball count equals the overs shown (the other is 0 or finished)."""
    live = [t for t in snap["teams"] if t["balls"] == snap["overs"]]
    if len(live) == 1 or (live and all((t["runs"], t["wickets"]) == (live[0]["runs"], live[0]["wickets"]) for t in live)):
        return live[0]                                           # both teams at 0 balls look identical: same numbers
    return None


def seen_value(seen):
    """Tokens that already have exactly one observed meaning."""
    return {t: next(iter(v)) for t, v in seen.items() if len(v) == 1}


def appended(prev_tl, new_tl):
    """True when new_tl is prev_tl plus exactly one ball (the timeline only keeps the last 12)."""
    if len(prev_tl) < TIMELINE_WINDOW:
        return len(new_tl) == len(prev_tl) + 1 and new_tl[:-1] == prev_tl
    return len(new_tl) == TIMELINE_WINDOW and new_tl[:-1] == prev_tl[1:]


def learn_tokens(versions, fixed=None):
    """Work out what each custom timeline emoji means from the games themselves: when exactly one ball is added, the
    new last timeline entry must be what the score just did. Returns ({token: decoded}, [conflicts])."""
    seen, prev_by_message = {}, {}
    for message_id, _ts, embeds in versions:
        snap = parse_status(embeds)
        if snap is None:
            continue
        prev = prev_by_message.get(0)                            # the latest snapshot of the match, whichever message it came from
        if prev is not None and prev["innings"] == snap["innings"] and snap["overs"] < prev["overs"]:
            continue                                             # an old, resent message being edited late: ignore it
        prev_by_message[0] = snap
        if prev is None or prev["innings"] != snap["innings"] or not snap["timeline"]:
            continue
        team, pteam = batting_team(snap), batting_team(prev)
        if team is None or pteam is None or snap["overs"] - prev["overs"] != 1:
            continue
        if not appended(prev["timeline"], snap["timeline"]):
            continue
        value = ("wicket", 0) if team["wickets"] > pteam["wickets"] else ("runs", team["runs"] - pteam["runs"])
        seen.setdefault(snap["timeline"][-1], {}).setdefault(value, 0)
        seen[snap["timeline"][-1]][value] += 1
    # a token still unknown can be solved from the totals: when a timeline holds just that one unknown emoji (k times)
    # plus known ones, its value is (team runs - known runs) / k
    solved = {}
    for message_id, _ts, embeds in versions:
        snap = parse_status(embeds)
        team = batting_team(snap) if snap else None
        if not snap or team is None or not snap["timeline"] or len(snap["timeline"]) != snap["overs"]:
            continue                                             # (a full timeline only exists up to 12 balls)
        known = {t: decode_token(t, {t2: v2 for t2, v2 in seen_value(seen).items()}, fixed) for t in set(snap["timeline"])}
        unknown = [t for t, v in known.items() if v[0] == "unknown"]
        if len(unknown) != 1:
            continue
        token = unknown[0]
        count = snap["timeline"].count(token)
        runs_known = sum(v[1] for t, v in ((t, known[t]) for t in snap["timeline"]) if v[0] == "runs")
        wk_known = sum(1 for t in snap["timeline"] if known[t][0] == "wicket")
        if team["wickets"] != wk_known:
            continue                                             # the unknown one would have to be a wicket: not solvable here
        left = team["runs"] - runs_known
        if left >= 0 and left % count == 0:
            solved.setdefault(token, set()).add(left // count)
    learned, conflicts = {}, []
    for token, values in solved.items():
        if len(values) == 1 and token not in seen:
            learned[token] = ("runs", next(iter(values)))
        elif len(values) > 1:
            conflicts.append(f"timeline token {token} could be several values: {sorted(values)}")
    table = FIXED_EMOJI if fixed is None else fixed
    for token, values in seen.items():
        if emoji_id(token) in table and any(v != table[emoji_id(token)] for v in values):
            conflicts.append(f"timeline emoji {token} is fixed as {table[emoji_id(token)]} but the game showed {sorted(values)}")
        if len(values) == 1:
            learned[token] = next(iter(values))
        else:
            conflicts.append(f"timeline token {token} meant different things: {dict(values)}")
    return learned, conflicts


def _fill(balls, stats, snap, decoded, first, last, ts):
    """Balls nobody saw one by one: the runs come from the timeline (its last 12 balls), who faced them is unknown."""
    offset = snap["overs"] - len(decoded)                        # balls that scrolled out of the 12-ball window
    if snap["innings"] not in ("ONE", "TWO") or offset < 0 or len(decoded) != min(snap["overs"], TIMELINE_WINDOW) \
            or first - 1 < offset or any(k == "unknown" for k, _ in decoded[first - 1 - offset:last - offset]):
        return
    have = {(b["innings"], b["ball"]) for b in balls}
    for n in range(first, last + 1):
        if (snap["innings"], n) in have:
            continue                                             # this ball was already seen one by one
        kind, value = decoded[n - 1 - offset]
        balls.append({"innings": snap["innings"], "ball": n, "over": (n - 1) // BALLS_PER_OVER + 1, "striker": None,
                      "non_striker": None, "bowler": None, "runs": value if kind == "runs" else 0,
                      "bat_runs": None, "bonus": None, "bowler_runs": None, "wicket": kind == "wicket", "ts": ts,
                      "source": "timeline", "striker_id": None, "non_striker_id": None, "bowler_id": None,
                      "striker_kind": None, "non_striker_kind": None, "bowler_kind": None})
    stats["timeline_balls"] = sum(1 for b in balls if b.get("source") == "timeline")


def analyse(versions, learned=None, resolver=None, fixed=None):
    """versions: [(message_id, ts, embeds)] oldest first. Returns {"balls": [...], "problems": [...], "stats": {...}}."""
    balls, problems, unknown, unresolved = [], [], {}, {}
    afks, events, seen_afk = [], [], set()
    declared, explained = {}, set()                       # declared-out wickets per innings; (innings, balls) where a retire explains a change
    declared_ids, pos_hint = set(), None                  # users declared out; (innings, balls) the latest AFK notice points at
    if learned is None:
        learned, conflicts = learn_tokens(versions, fixed)
        problems.extend(conflicts)
    stats = {"snapshots": 0, "balls": 0, "gaps": 0, "timeline_ok": 0, "timeline_bad": 0, "strike_ok": 0, "strike_bad": 0, "bonus_balls": 0, "timeline_balls": 0, "bonus_strike_bat": 0, "bonus_strike_team": 0}
    prev_by_message = {}
    for message_id, ts, embeds in versions:
        rets = parse_retire(embeds)
        if rets:
            latest = prev_by_message.get(0)
            inn = pos_hint[0] if pos_hint else (latest["innings"] if latest else None)
            balls_now = pos_hint[1] if pos_hint else (latest["overs"] if latest else None)
            fresh = []
            for ret in rets:                                       # one message may hold several, and gets edited: count each once
                key = (message_id, "retire", ret["name"], ret["role"], ret["kind"])
                if key not in seen_afk:
                    seen_afk.add(key)
                    fresh.append(ret)
            for ret in fresh:
                events.append({"kind": ret["kind"], "role": ret["role"], "name": ret["name"], "afk": ret["afk"], "innings": inn,
                               "ball": balls_now, "expected": True, "ts": ts,
                               "detail": f"{ret['name']} ({ret['role']}) {'declared out' if ret['kind'] == 'declared_out' else 'retired'} "
                                         f"after {ret['afk']} AFK"})
                explained.add((inn, balls_now))
                if ret["kind"] == "declared_out" and ret["role"] == "batter":
                    declared[inn] = declared.get(inn, 0) + 1
                    uid, _kind = who(ret["name"], resolver)
                    if uid:
                        declared_ids.add(uid)
            continue
        afk = parse_afk(embeds)
        if afk:
            if message_id not in seen_afk:                       # the notice is created and then edited: count it once
                seen_afk.add(message_id)
                latest = prev_by_message.get(0)
                done = afk_balls(afk["footer"])
                inn, new_innings = _afk_innings(latest, done)
                pos_hint = (inn, done) if done is not None else None
                for name in afk["names"]:
                    role = _role_of(latest, name) if latest and not new_innings else None
                    afks.append({"name": name, "role": role, "footer": afk["footer"], "ts": ts, "message_id": message_id,
                                 "innings": inn, "balls": done, "pending": new_innings})   # pending: role known at the next status
            continue
        snap = parse_status(embeds)
        if snap is None:
            continue
        stats["snapshots"] += 1
        decoded = [decode_token(t, learned, fixed) for t in snap["timeline"]]
        for kind, raw in decoded:
            if kind == "unknown":
                unknown[raw] = unknown.get(raw, 0) + 1
        team = batting_team(snap)
        bold = [b for b in snap["batters"] if b.get("bold")]
        if len(snap["batters"]) == 2 and len(bold) == 1:           # the game also writes the striker in bold
            if snap["batters"][0].get("bold"):
                stats["bold_first_ok"] = stats.get("bold_first_ok", 0) + 1
            else:
                problems.append(f"msg {message_id} @ {snap['overs']} balls: the bold batter {bold[0]['name']} is not listed first")
        if snap["timeline"] and team and all(k != "unknown" for k, _ in decoded):
            runs = sum(v for k, v in decoded if k == "runs")
            wk = sum(1 for k, _ in decoded if k == "wicket")
            if snap["overs"] > TIMELINE_WINDOW:
                pass                                             # only the last 12 balls are shown: checked ball by ball below
            elif len(decoded) == snap["overs"] and runs == team["runs"] \
                    and team["wickets"] in (wk, wk + declared.get(snap["innings"], 0)):
                stats["timeline_ok"] += 1
            else:
                stats["timeline_bad"] += 1
                problems.append(f"msg {message_id} @ {snap['overs']} balls: timeline says {runs}/{wk} in {len(decoded)} "
                                f"balls, status says {team['runs']}/{team['wickets']} in {snap['overs']}")
        prev = prev_by_message.get(0)                            # the latest snapshot of the match, whichever message it came from
        if prev is not None and prev["innings"] == snap["innings"] and snap["overs"] < prev["overs"]:
            continue                                             # an old, resent message being edited late: ignore it
        prev_by_message[0] = snap
        pos_hint = None
        for a in afks:
            if a["pending"] and a["innings"] == snap["innings"]:
                a["role"] = _role_of(snap, a["name"])            # first status of a new innings: now we can tell batter from bowler
                a["pending"] = False
        if (prev is None or prev["innings"] != snap["innings"]) and team is not None and snap["overs"] > 0:
            _fill(balls, stats, snap, decoded, 1, snap["overs"], ts)         # the first saved version is already mid-over
        if prev is None or prev["innings"] != snap["innings"] or not prev["batters"] or team is None:
            continue
        step = snap["overs"] - prev["overs"]
        pteam = batting_team(prev)
        if step == 0:
            # no ball was bowled between these two versions: a lineup change here is not a normal ball
            retire_here = (snap["innings"], snap["overs"]) in explained
            if pteam is not None and team["wickets"] > pteam["wickets"] and not retire_here:
                events.append({"kind": "wicket_without_ball", "innings": snap["innings"], "ball": snap["overs"],
                               "detail": f"wickets {pteam['wickets']} -> {team['wickets']} with no new ball", "ts": ts})
            now, before = [b["name"] for b in snap["batters"]], [b["name"] for b in prev["batters"]]
            if snap["innings"] == prev["innings"] and set(now) != set(before):
                after_wicket = (bool(balls) and balls[-1]["wicket"] and balls[-1]["ball"] == snap["overs"]) or retire_here
                events.append({"kind": "lineup_change", "innings": snap["innings"], "ball": snap["overs"], "ts": ts,
                               "expected": after_wicket,
                               "detail": f"batters {', '.join(before) or '-'} -> {', '.join(now) or '-'}"
                                         + ("" if after_wicket else " (no wicket just before)")})
            if snap["bowler"] and prev["bowler"] and snap["bowler"]["name"] != prev["bowler"]["name"] \
                    and snap["innings"] == prev["innings"] and snap["overs"] % BALLS_PER_OVER != 0 and not retire_here \
                    and not _spell_over(balls, snap["innings"], prev["bowler"]["name"], 0):
                events.append({"kind": "bowler_change_mid_over", "innings": snap["innings"], "ball": snap["overs"], "ts": ts,
                               "detail": f"bowler {prev['bowler']['name']} -> {snap['bowler']['name']} mid-over"})
            continue
        if step < 0 or pteam is None:
            problems.append(f"msg {message_id}: overs went from {prev['overs']} to {snap['overs']} (new innings or reset)")
            continue
        if step > 1:
            stats["gaps"] += 1
            _fill(balls, stats, snap, decoded, prev["overs"] + 1, snap["overs"], ts)
            problems.append(f"msg {message_id}: {step} balls between two saved versions ({prev['overs']} -> {snap['overs']}); "
                            "individual balls not proven")
            continue
        runs = team["runs"] - pteam["runs"]
        wicket = team["wickets"] - pteam["wickets"]
        if snap["bowler"] and prev["bowler"] and snap["bowler"]["name"] != prev["bowler"]["name"] \
                and snap["overs"] % BALLS_PER_OVER != 0 and (snap["innings"], prev["overs"]) not in explained \
                and not _spell_over(balls, snap["innings"], prev["bowler"]["name"], 1):
            events.append({"kind": "bowler_change_mid_over", "innings": snap["innings"], "ball": snap["overs"], "ts": ts,
                           "detail": f"bowler {prev['bowler']['name']} -> {snap['bowler']['name']} mid-over"})
        striker = prev["batters"][0]["name"]
        sb = next((b for b in snap["batters"] if b["name"] == striker), None)
        pb = prev["batters"][0]
        bat_runs = (sb["runs"] - pb["runs"]) if (sb is not None and not wicket) else None
        bowler_runs = None
        if snap["bowler"] and prev["bowler"] and snap["bowler"]["name"] == prev["bowler"]["name"]:
            bowler_runs = snap["bowler"]["runs"] - prev["bowler"]["runs"]
        if bat_runs is None:
            bat_runs = runs if not wicket else 0
        if bowler_runs is None and prev["bowler"]:
            bowler_runs = 0 if wicket else bat_runs        # the next over's bowler is already shown: the bowler is charged the bat runs
        bonus = runs - bat_runs if not wicket else 0
        ball = {"innings": snap["innings"], "ball": snap["overs"], "over": (snap["overs"] - 1) // BALLS_PER_OVER + 1,
                "striker": striker, "non_striker": prev["batters"][1]["name"] if len(prev["batters"]) > 1 else None,
                "bowler": prev["bowler"]["name"] if prev["bowler"] else None, "runs": runs, "bat_runs": bat_runs,
                "bonus": bonus, "bowler_runs": bowler_runs, "wicket": bool(wicket), "ts": ts}
        for role in ("striker", "non_striker", "bowler"):
            ball[role + "_id"], ball[role + "_kind"] = who(ball[role], resolver)
            if ball[role + "_kind"] == "unknown" and resolver is not None:
                unresolved[ball[role]] = unresolved.get(ball[role], 0) + 1
        if decoded and snap["overs"] > TIMELINE_WINDOW and all(k != "unknown" for k, _ in decoded[-1:]):
            last_kind, last_value = decoded[-1]
            if (last_kind == "wicket") == bool(wicket) and (last_kind == "wicket" or last_value == runs):
                stats["tail_ok"] = stats.get("tail_ok", 0) + 1
            else:
                problems.append(f"msg {message_id} ball {snap['overs']}: timeline's last ball is {decoded[-1]} "
                                f"but the score moved {runs} run(s){' + wicket' if wicket else ''}")
        stats["balls"] += 1
        balls.append(ball)
        if bonus < 0 or (bonus and bat_runs < 0):
            problems.append(f"msg {message_id} ball {snap['overs']}: team +{runs} but {striker} +{bat_runs}")
        if bonus > 0:
            stats["bonus_balls"] += 1
        if not wicket and len(prev["batters"]) > 1 and len(snap["batters"]) > 1:
            end_of_over = snap["overs"] % BALLS_PER_OVER == 0
            now_first = snap["batters"][0]["name"]
            swapped = now_first != striker
            by_bat = (bat_runs % 2 == 1) != end_of_over
            by_team = (runs % 2 == 1) != end_of_over
            if bonus > 0 and by_bat != by_team:
                # the two readings disagree: record which one the game follows, never a failure
                stats["bonus_strike_bat" if swapped == by_bat else "bonus_strike_team"] += 1
            elif swapped == by_bat:
                stats["strike_ok"] += 1
            else:
                stats["strike_bad"] += 1
                problems.append(f"msg {message_id} ball {snap['overs']}: {bat_runs} run(s) off the bat, strike should "
                                f"{'swap' if by_bat else 'stay'} but {now_first} is first")
    events.extend(rule_events(balls, events))
    for e in events:                      # a retire message can arrive just after the status it explains: match them up afterwards
        if e.get("expected") or e["kind"] not in ("bowler_change_mid_over", "lineup_change", "wicket_without_ball"):
            continue
        role = "bowler" if e["kind"] == "bowler_change_mid_over" else "batter"
        if any(r["kind"] in ("retire", "declared_out") and r["role"] == role and r["innings"] == e["innings"]
               and r["ball"] is not None and e["ball"] is not None and abs(r["ball"] - e["ball"]) <= 1 for r in events):
            e["expected"] = True
    return {"balls": balls, "problems": problems, "unknown_tokens": unknown, "stats": stats, "learned": learned, "unresolved_names": unresolved,
            "afks": afks, "events": events, "declared_ids": declared_ids,
            "retires": [e for e in events if e["kind"] in ("retire", "declared_out")]}


def sync_plan(snap, table, labels=None):
    """Read the timeline of one (old) Match Status in order and work out what each emoji must be.

    Returns {"rows": [(position, token, emoji id, meaning or None)], "solved": {emoji id: (kind, value, label)},
             "proof": text or None}. An emoji is solved only when the totals prove it: the timeline holds exactly one
    unknown emoji and the team score leaves one possible value for it."""
    labels = labels or {}
    tokens = snap["timeline"]
    rows = []
    for i, token in enumerate(tokens, 1):
        eid = emoji_id(token)
        rows.append((i, token, eid, table.get(eid) if eid else None))
    plan = {"rows": rows, "solved": {}, "proof": None}
    team = batting_team(snap)
    unknown = sorted({eid for _, _, eid, meaning in rows if eid and meaning is None})
    if team is None or len(tokens) != snap["overs"] or len(unknown) != 1:
        if len(tokens) != snap["overs"] and unknown:
            plan["proof"] = ("This status shows more than 12 balls, so only the last 12 are in the timeline: "
                             "its total can't prove an emoji.")
        elif len(unknown) > 1:
            plan["proof"] = "More than one emoji here is unknown, so the total alone can't tell them apart."
        return plan
    eid = unknown[0]
    count = sum(1 for _, _, e, _ in rows if e == eid)
    known_runs = sum(m[1] for _, _, _, m in rows if m and m[0] == "runs")
    known_wk = sum(1 for _, _, _, m in rows if m and m[0] == "wicket")
    wk_left, runs_left = team["wickets"] - known_wk, team["runs"] - known_runs
    if wk_left == count and runs_left == 0:
        plan["solved"][eid] = ("wicket", 0, None)
        plan["proof"] = (f"Known emoji add up to {known_runs} runs and {known_wk} wicket(s); the team is "
                         f"{team['runs']}/{team['wickets']}. The {count} unknown emoji must be exactly the {wk_left} missing wicket(s).")
        return plan
    if wk_left == 0 and runs_left >= 0 and runs_left % count == 0:
        value = runs_left // count
        plain = [e for e, m in table.items() if m == ("runs", value) and e not in labels]
        label = None
        note = ""
        if (plain or value > 6) and value >= 2 and value % 2 == 0:
            label = f"{value // 2}+{value // 2}"                 # no single ball scores this: it is the bonus ball
            note = (f" A normal {value}-run emoji already exists, so this one is the bonus ball {label}." if plain else
                    f" No single ball is worth more than 6, so this is the bonus ball {label}.")
        elif plain or value > 6:
            plan["proof"] = (f"It is worth {value} per ball, but a normal {value}-run emoji already exists and {value} can't "
                             "split into equal bonus halves: set it yourself with `+syncemojis <values in order>`.")
            return plan
        plan["solved"][eid] = ("runs", value, label)
        plan["proof"] = (f"Known emoji add up to {known_runs} runs; the team has {team['runs']}. The remaining {runs_left} "
                         f"runs over {count} ball(s) of the unknown emoji = {value} each.{note}")
        if not plain and value not in (0, 1, 2, 3, 4, 5, 6):
            plan["proof"] += " (Unusual value: check it, or set it with a label like `4+4`.)"
    else:
        plan["proof"] = (f"The totals don't fit one value: {runs_left} runs and {wk_left} wicket(s) are left for {count} ball(s).")
    return plan


def afk_totals(afks):
    """{(name, role, innings): count}: AFK counts are per innings."""
    out = {}
    for a in afks:
        key = (a["name"], a["role"] or "unknown", a.get("innings") or "?")
        out[key] = out.get(key, 0) + 1
    return out


BALLS_CSV_HEADER = ("innings,ball,over,striker,striker_id,non_striker,non_striker_id,bowler,bowler_id,team_runs,bat_runs,"
                    "bonus,bowler_runs,wicket,afk_batter,afk_bowler,afk_names,afk_event")


def _cell(value):
    return "" if value is None else str(value).replace(",", " ").replace("\n", " ")


def balls_csv(result):
    """The ball-by-ball CSV text. Missing values (no non-striker, timeline-only balls) are empty, never 'None'."""
    replays, notes = {}, {}                          # (innings, ball) -> AFK notices / retire events just before that ball
    for a in result["afks"]:
        if a.get("balls") is not None:
            replays.setdefault((a["innings"], a["balls"] + 1), []).append(a)
    for e in result["retires"]:
        if e["ball"] is not None:
            notes.setdefault((e["innings"], e["ball"] + 1), []).append(e["detail"])
    out = [BALLS_CSV_HEADER]
    for b in result["balls"]:
        got = replays.get((b["innings"], b["ball"]), [])
        out.append(",".join(_cell(x) for x in (
            b["innings"], b["ball"], b["over"], b["striker"], b.get("striker_id"), b["non_striker"], b.get("non_striker_id"),
            b["bowler"], b.get("bowler_id"), b["runs"], b["bat_runs"], b["bonus"], b["bowler_runs"], int(b["wicket"]),
            sum(1 for a in got if a["role"] == "batter"), sum(1 for a in got if a["role"] == "bowler"),
            "|".join(f"{a['name']}({a['role'] or '?'})" for a in got), " | ".join(notes.get((b["innings"], b["ball"]), [])))))
    return "\n".join(out)


def afk_log(result):
    """Every AFK notice and retire / declared-out event in the order it happened, with each player's running AFK count.
    Unlike the ball rows this also keeps notices for a ball that was never completed (end of the match, declared out)."""
    played = {(b["innings"], b["ball"]) for b in result["balls"]}
    items = [(a["ts"], 0, "afk", a) for a in result["afks"]] + [(e["ts"], 1, e["kind"], e) for e in result["retires"]]
    items.sort(key=lambda it: (it[0], it[1]))
    counts, rows = {}, []
    for ts, _order, kind, x in items:
        role = x.get("role") or "unknown"
        if kind == "afk":
            key = (x["name"], role, x.get("innings"))          # AFK counts restart each innings
            counts[key] = counts.get(key, 0) + 1
            count, done = counts[key], x.get("balls")
        else:
            count, done = x["afk"], x.get("ball")
        replay = done + 1 if done is not None else None
        rows.append({"ts": ts, "innings": x.get("innings") or "?", "balls_done": done, "replay_ball": replay, "name": x["name"],
                     "role": role, "event": kind, "count": count, "status": afk_status(role, count),
                     "ball_in_balls_csv": "yes" if (x.get("innings"), replay) in played else "no"})
    return rows


def afk_log_csv(rows):
    out = ["time_utc,innings,balls_done,replay_ball,player,role,event,afk_count,status,ball_in_balls_csv"]
    for r in rows:
        out.append(",".join(_cell(x) for x in (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["ts"])), r["innings"],
                                               r["balls_done"], r["replay_ball"], r["name"], r["role"], r["event"],
                                               r["count"], r["status"], r["ball_in_balls_csv"])))
    return "\n".join(out)


def verify_raw(balls, raw_rows, declared_ids=()):
    """Compare the ball log with the game's own raw statistics.
    raw_rows: (user_id, runs, balls_faced, runs_conceded, balls_bowled, wickets, not_out) as in the raw-stats message.
    declared_ids: users declared out after 6 AFKs (out, but no wicket ball in the log).
    Returns {"ok": [ids], "bad": [(id, field, raw, log)], "skipped": [ids], "unattributed": n}."""
    bat, bowl, dismissed = {}, {}, set(declared_ids)
    unattributed = sum(1 for b in balls if b.get("source") == "timeline")
    for b in balls:
        if b.get("striker_id"):
            row = bat.setdefault(b["striker_id"], [0, 0])
            row[0] += b["bat_runs"] or 0
            row[1] += 1
            if b["wicket"]:
                dismissed.add(b["striker_id"])
        if b.get("bowler_id"):
            row = bowl.setdefault(b["bowler_id"], [0, 0, 0])
            row[0] += b["bowler_runs"] or 0
            row[1] += 1
            row[2] += 1 if b["wicket"] else 0
    ok, bad, skipped = [], [], []
    for uid, runs, faced, conceded, bowled, wickets, not_out in raw_rows:
        if unattributed:
            skipped.append(uid)
            continue
        log_bat, log_bowl = bat.get(uid, [0, 0]), bowl.get(uid, [0, 0, 0])
        got = {"runs": log_bat[0], "balls faced": log_bat[1], "runs conceded": log_bowl[0], "balls bowled": log_bowl[1],
               "wickets": log_bowl[2], "not out": 0 if uid in dismissed else 1}
        want = {"runs": runs, "balls faced": faced, "runs conceded": conceded, "balls bowled": bowled, "wickets": wickets,
                "not out": not_out}
        if not_out is None:
            del want["not out"]
        wrong = [(uid, k, want[k], got[k]) for k in want if want[k] != got[k]]
        if wrong:
            bad.extend(wrong)
        else:
            ok.append(uid)
    return {"ok": ok, "bad": bad, "skipped": skipped, "unattributed": unattributed}


def match_info(messages):
    """Match facts from the non-ball messages. messages: [(content, embeds)] in order.
    Returns settings (lobby), rosters (lobby), result, mvp (user id), duration, raw_stats_text."""
    info = {"settings": {}, "rosters": [], "result": None, "mvp": None, "duration": None, "raw": None}
    for content, embeds in messages:
        content = content or ""
        m = re.search(r"\*\*(.+?) won the game by (.+?)\.?\*\*", content) or re.search(r"(.+?) won the game by (.+?)[. 🎊]*$", content)
        if m:
            info["result"] = f"{clean(m.group(1))} won by {clean(m.group(2)).strip(' .🎊')}"
        elif re.search(r"match (?:is a|ended in a) tie|\btied\b", content, re.I):
            info["result"] = clean(content)[:80]
        m = re.search(r"Most Valuable Player is <@!?(\d+)>", content)
        if m:
            info["mvp"] = int(m.group(1))
        m = re.search(r"lasted \*?([^*!\n]+)", content)
        if m:
            info["duration"] = m.group(1).strip()
        if re.search(r"Raw statistics of the match", content, re.I):
            info["raw"] = content
        for e in embeds or []:
            desc = e.get("description") or ""
            if "Confirm the match settings" in desc:
                info["settings"] = {}
                for name, val in re.findall(r"-\s*([A-Za-z ]+?):\s*(.+)", desc):
                    val = val.strip()
                    info["settings"][name.strip()] = ("off" if "❌" in val else "on" if "☑" in val and not re.search(r"\d", val)
                                                      else re.sub(r"[☑️❌\s]+$", "", val).strip() + (" (on)" if "☑" in val else ""))
            author = (e.get("author") or {}).get("name") or ""
            if "MATCH LOBBY" in author.upper():
                rosters = []
                for f in e.get("fields") or []:
                    value = str(f.get("value") or "")
                    block = re.search(r"```\n?(.*?)```", value, re.S)
                    players = []
                    if block:
                        for line in block.group(1).splitlines()[1:]:
                            nm = re.match(r"\s*(\S.*?)\s{2,}\d+\(", line + "  ")
                            if nm and not line.strip().startswith("Player"):
                                players.append(nm.group(1).strip())
                    cap = re.search(r"Captain:\s*<@!?(\d+)>", value)
                    rosters.append({"team": re.sub(r"\s+\d+\s*/\s*\d+.*$", "", str(f.get("name") or "")).strip(),
                                    "players": players, "captain": int(cap.group(1)) if cap else None})
                if rosters:
                    info["rosters"] = rosters
    return info


def parse_raw_rows(content):
    """Rows of the 'Raw statistics' message. Accepts 7 columns, or 6 (an abandoned match has no not-out flag: None)."""
    block = re.search(r"```(?:python)?\s*\n(.*?)```", content or "", re.S)
    rows = []
    for line in (block.group(1) if block else content or "").splitlines():
        parts = [x.strip() for x in line.strip().strip("`").split(",")]
        if len(parts) in (6, 7) and all(re.fullmatch(r"\d+", x) for x in parts):
            nums = [int(x) for x in parts]
            rows.append(tuple(nums) if len(nums) == 7 else tuple(nums) + (None,))
    return rows


def over_ball(ball):
    """Ball number (1-based) as over.ball: 2 -> "0.2" would be confusing, so it is the ball being bowled: 2 -> "1.2", 7 -> "2.1"."""
    if ball is None:
        return "?"
    return f"{(ball - 1) // BALLS_PER_OVER + 1}.{(ball - 1) % BALLS_PER_OVER + 1}"
