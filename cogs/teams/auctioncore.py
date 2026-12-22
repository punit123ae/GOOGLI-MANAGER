"""Rules, storage and maths for the player auction. No Discord in here, so it can be tested on its own.

cogs/teams/auction.py is the thin Discord layer (commands, buttons, the automatic loop);
cogs/rendering/auction_image.py draws the cards.
"""
import csv
import io
import random
import re
import sqlite3
import time

# ============================================================================================ small helpers

def norm(s):
    return " ".join(str(s or "").casefold().split())


def money(n, currency="HCG"):
    value = f"{int(n or 0):,}"
    currency = str(currency or "HCG").strip()
    if currency and not currency.isalnum():
        return f"{currency}{value}"
    return f"{value} {currency or 'HCG'}"


def short(n):
    """1500000 -> 1.5M, 250000 -> 250K."""
    n = int(n or 0)
    for size, tag in ((10**9, "B"), (10**6, "M"), (10**3, "K")):
        if abs(n) >= size:
            v = n / size
            text = f"{v:.2f}".rstrip("0").rstrip(".")
            return f"{text}{tag}"
    return str(n)


def amount(s):
    """'1.5m' -> 1500000. None when it is not a clean positive whole number."""
    s = str(s or "").strip().lower().replace(",", "").replace("_", "")
    mult = 1
    if s.endswith("k"):
        mult, s = 1000, s[:-1]
    elif s.endswith("m"):
        mult, s = 1000000, s[:-1]
    elif s.endswith("b"):
        mult, s = 1000000000, s[:-1]
    try:
        n = float(s) * mult
    except (ValueError, TypeError):
        return None
    if n <= 0 or n > 10**15 or n != n or abs(n - round(n)) > 1e-7:
        return None
    return int(round(n))


BID_TEXT = re.compile(r"(?:b|bid)?\s*(\d[\d,_]*(?:\.\d+)?)\s*([kmb]?)", re.I)


def looks_like_bid(text):
    """True for messages like '100', '2.5m', 'b 300', 'bid 1.2m'. Nothing else counts as a bid."""
    text = str(text or "").strip()
    return 0 < len(text) <= 20 and bool(BID_TEXT.fullmatch(text))


def parse_bid(raw, unit, minimum, cap):
    """Turn what a captain typed into an amount. None means 'the next minimum bid'.

    * '2.5m' / '300k' are read as written.
    * A bare number like '100' is counted in the auction's unit (1000 -> 100 means 100K).
    * A bare number that is already a full amount (bigger than the team could ever pay in units) is kept as is.
    Returns (value, error)."""
    text = str(raw or "").strip().lower()
    if not text:
        return minimum, None
    m = BID_TEXT.fullmatch(text)
    if not m:
        return None, "That is not a valid amount. Try `100`, `2.5m` or just `+b`."
    number, suffix = m.group(1), m.group(2)
    if suffix:
        value = amount(number + suffix)
    else:
        raw_value = amount(number)
        if raw_value is None:
            return None, "That is not a valid amount."
        value = raw_value * max(1, unit)
        if cap and value > cap and raw_value <= cap:
            value = raw_value
    if value is None:
        return None, "That is not a valid amount."
    return value, None


def parse_tiers(text):
    """'0:100k,5m:250k' -> [(0, 100000), (5000000, 250000)] sorted by the 'from' amount."""
    out = []
    for part in re.split(r"[,\s]+", str(text or "").strip()):
        if ":" not in part:
            continue
        a, b = part.split(":", 1)
        frm = 0 if a.strip() in ("0", "") else amount(a)
        step = amount(b)
        if frm is None or step is None:
            continue
        out.append((frm, step))
    return sorted(out)


def tiers_text(tiers):
    return ",".join(f"{f}:{s}" for f, s in tiers)


HEADER_WORDS = {"name", "player", "players", "player name"}


def parse_players(text):
    """Lines of  name | category | base | role | previous team   (| , or tab separated, extra fields optional).
    Returns (rows, bad_lines). A row has name, cat, base, pos, prev and mention_id (when the name is a mention / user id)."""
    rows, bad = [], []
    for line in str(text or "").splitlines():
        line = line.strip().strip("`")
        if not line or line.startswith("#"):
            continue
        sep = "|" if "|" in line else ("\t" if "\t" in line else ",")
        parts = [p.strip() for p in line.split(sep)]
        if parts and parts[0].lower() in HEADER_WORDS:
            continue
        name = parts[0]
        if not name:
            bad.append(line)
            continue
        row = {"name": name, "cat": None, "base": None, "pos": None, "prev": None, "mention_id": None}
        m = re.fullmatch(r"<@!?(\d{15,22})>|(\d{15,22})", name)
        if m:
            row["mention_id"] = int(m.group(1) or m.group(2))
        for field in parts[1:]:
            if not field:
                continue
            if row["base"] is None and amount(field) is not None and re.fullmatch(r"[\d.,_]+\s*[kmb]?", field.lower()):
                row["base"] = amount(field)
            elif row["cat"] is None and row["base"] is None:
                row["cat"] = field
            elif row["pos"] is None:
                row["pos"] = field
            elif row["prev"] is None:
                row["prev"] = field
        rows.append(row)
    return rows, bad


# ============================================================================================ storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS auctions(id INTEGER PRIMARY KEY,guild_id INTEGER,name TEXT,status TEXT,purse INTEGER,base INTEGER,increment INTEGER,max_squad INTEGER,current_player INTEGER,current_bid INTEGER,current_team INTEGER,created_by INTEGER,created_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS auction_one_live ON auctions(guild_id) WHERE status IN ('setup','live','paused');
CREATE TABLE IF NOT EXISTS auction_teams(id INTEGER PRIMARY KEY,auction_id INTEGER,guild_id INTEGER,name TEXT,name_key TEXT,captain INTEGER,purse INTEGER,spent INTEGER DEFAULT 0,UNIQUE(auction_id,name_key),UNIQUE(auction_id,captain));
CREATE TABLE IF NOT EXISTS auction_players(id INTEGER PRIMARY KEY,auction_id INTEGER,name TEXT,name_key TEXT,category TEXT,base INTEGER,status TEXT DEFAULT 'available',team_id INTEGER,price INTEGER,seq INTEGER,UNIQUE(auction_id,name_key));
CREATE TABLE IF NOT EXISTS auction_events(id INTEGER PRIMARY KEY,auction_id INTEGER,kind TEXT,payload TEXT,at REAL);
CREATE TABLE IF NOT EXISTS auction_bids(id INTEGER PRIMARY KEY,auction_id INTEGER,player_id INTEGER,team_id INTEGER,amount INTEGER,user_id INTEGER,at REAL,voided INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS auction_logch(auction_id INTEGER,kind TEXT,channel_id INTEGER,PRIMARY KEY(auction_id,kind));
CREATE TABLE IF NOT EXISTS auction_logmsg(auction_id INTEGER,kind TEXT,key TEXT,channel_id INTEGER,message_id INTEGER,PRIMARY KEY(auction_id,kind,key));
CREATE TABLE IF NOT EXISTS auction_cats(auction_id INTEGER,ckey TEXT,label TEXT,base INTEGER,max_per_squad INTEGER,PRIMARY KEY(auction_id,ckey));
CREATE TABLE IF NOT EXISTS auction_sessions(id INTEGER PRIMARY KEY,auction_id INTEGER NOT NULL,session_no INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'setup',started_at REAL,ended_at REAL,UNIQUE(auction_id,session_no));
"""

NEW_COLUMNS = {
    "auctions": {"currency_name": "TEXT DEFAULT 'HCG'", "currency_symbol": "TEXT DEFAULT ''", "current_session_id": "INTEGER", "timer_seconds": "INTEGER DEFAULT 30", "deadline": "REAL", "auto_next": "INTEGER DEFAULT 1", "view_channel": "INTEGER",
                 "view_message": "INTEGER", "next_delay": "INTEGER DEFAULT 4", "bid_timer": "INTEGER DEFAULT 15", "min_squad": "INTEGER DEFAULT 0",
                 "unit": "INTEGER DEFAULT 1", "tiers": "TEXT DEFAULT ''", "rounds": "INTEGER DEFAULT 2", "round": "INTEGER DEFAULT 1",
                 "rtm_default": "INTEGER DEFAULT 0", "paused_left": "REAL", "reserve": "INTEGER DEFAULT 1", "ended_at": "REAL",
                 "display": "TEXT DEFAULT 'image'", "allow_btn": "INTEGER DEFAULT 1", "allow_cmd": "INTEGER DEFAULT 1", "allow_num": "INTEGER DEFAULT 1", "theme": "INTEGER DEFAULT 1", "max_trades": "INTEGER DEFAULT 0", "trade_enabled": "INTEGER DEFAULT 1"},
    "auction_teams": {"rtm": "INTEGER DEFAULT 0", "color": "TEXT", "logo": "BLOB"},
    "auction_players": {"session_id": "INTEGER", "user_id": "INTEGER", "pos": "TEXT", "prev_team": "TEXT", "bids": "INTEGER DEFAULT 0", "retained": "INTEGER DEFAULT 0", "photo": "BLOB"},
}


def ensure_schema(db):
    db.executescript(SCHEMA)
    for table, cols in NEW_COLUMNS.items():
        have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        for col, definition in cols.items():
            if col not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
    # Backfill a persistent session for every existing auction.
    for row in db.execute("SELECT id,status,ended_at FROM auctions WHERE current_session_id IS NULL").fetchall():
        aid = row["id"]
        status = "ended" if row["status"] == "ended" else "paused" if row["status"] == "paused" else "live" if row["status"] == "live" else "setup"
        cur = db.execute("INSERT INTO auction_sessions(auction_id,session_no,status,ended_at) VALUES(?,1,?,?)", (aid, status, row["ended_at"]))
        sid = cur.lastrowid
        db.execute("UPDATE auctions SET current_session_id=? WHERE id=?", (sid, aid))
        db.execute("UPDATE auction_players SET session_id=? WHERE auction_id=? AND session_id IS NULL", (sid, aid))
    db.commit()


OPTIONS = {
    # key: (column, minimum, maximum, description)
    "timer": ("timer_seconds", 5, 600, "seconds a player waits for a first bid"),
    "bidtimer": ("bid_timer", 3, 300, "seconds left after each bid (a late bid never shortens the clock)"),
    "delay": ("next_delay", 0, 60, "pause between players"),
    "squad": ("max_squad", 1, 60, "maximum squad size"),
    "minsquad": ("min_squad", 0, 60, "squad size a team must be able to reach (0 = same as squad)"),
    "increment": ("increment", 1, 10**12, "default bid step"),
    "base": ("base", 1, 10**12, "default base price"),
    "purse": ("purse", 1, 10**15, "starting purse of every team"),
    "maxtrades": ("max_trades", 0, 50, "most trades a team may make (0 = no limit); a request waiting for an answer counts"),
    "unit": ("unit", 1, 10**9, "what a bare number means: with 1000, typing 100 bids 100K"),
    "reserve": ("reserve", 0, 1, "1 = teams must keep enough purse to fill their squad at base price"),
    "auto": ("auto_next", 0, 1, "1 = fully automatic, 0 = staff run +auction next after every player"),
}
MONEY_OPTIONS = {"increment", "base", "purse"}


def _now():
    return time.time()


class Engine:
    """All auction rules. Every method is synchronous and works on the sqlite connection it is given."""

    def __init__(self, db):
        self.db = db
        db.row_factory = sqlite3.Row
        ensure_schema(db)

    # ------------------------------------------------------------------------------------------ lookups
    def get(self, aid):
        return self.db.execute("SELECT * FROM auctions WHERE id=?", (aid,)).fetchone()

    def live(self, gid):
        return self.db.execute("SELECT * FROM auctions WHERE guild_id=? AND status IN ('setup','live','paused') ORDER BY id DESC LIMIT 1", (gid,)).fetchone()

    def latest(self, gid):
        return self.live(gid) or self.db.execute("SELECT * FROM auctions WHERE guild_id=? ORDER BY id DESC LIMIT 1", (gid,)).fetchone()

    def teams(self, aid):
        return self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? ORDER BY name", (aid,)).fetchall()

    def team_by_id(self, tid):
        return self.db.execute("SELECT * FROM auction_teams WHERE id=?", (tid,)).fetchone()

    def team_of(self, aid, uid):
        return self.db.execute("SELECT * FROM auction_teams WHERE auction_id=? AND captain=?", (aid, uid)).fetchone()

    def player_by_id(self, pid):
        return self.db.execute("SELECT * FROM auction_players WHERE id=?", (pid,)).fetchone()

    def current(self, a):
        return self.player_by_id(a["current_player"]) if a["current_player"] else None

    def find_team(self, aid, query):
        key = norm(query)
        rows = self.teams(aid)
        exact = [r for r in rows if r["name_key"] == key or str(r["id"]) == key]
        matches = exact or [r for r in rows if r["name_key"].startswith(key)] or [r for r in rows if key and key in r["name_key"]]
        return (matches[0], None) if len(matches) == 1 else (None, "Team not found or the name is ambiguous.")

    def find_player(self, aid, query, states=("available",)):
        marks = ",".join("?" * len(states))
        rows = self.db.execute(f"SELECT * FROM auction_players WHERE auction_id=? AND status IN ({marks}) ORDER BY seq", (aid, *states)).fetchall()
        key = norm(query)
        exact = [r for r in rows if norm(r["name"]) == key or str(r["id"]) == key]
        matches = exact or [r for r in rows if norm(r["name"]).startswith(key)] or [r for r in rows if key and key in norm(r["name"])]
        return (matches[0], None) if len(matches) == 1 else (None, "Player not found or the name is ambiguous.")

    def count(self, aid, tid):
        return self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=? AND status='sold'", (aid, tid)).fetchone()[0]

    def squad(self, aid, tid):
        return self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND team_id=? AND status='sold' ORDER BY price DESC, name", (aid, tid)).fetchall()

    def remaining(self, t):
        return t["purse"] - t["spent"]

    def log(self, aid, kind, payload):
        self.db.execute("INSERT INTO auction_events(auction_id,kind,payload,at) VALUES(?,?,?,?)", (aid, kind, payload, _now()))

    def next_seq(self, aid):
        return self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM auction_players WHERE auction_id=?", (aid,)).fetchone()[0]

    def cat_info(self, aid, category):
        return self.db.execute("SELECT * FROM auction_cats WHERE auction_id=? AND ckey=?", (aid, norm(category))).fetchone()

    def cats(self, aid):
        return self.db.execute("SELECT * FROM auction_cats WHERE auction_id=? ORDER BY label", (aid,)).fetchall()

    # ------------------------------------------------------------------------------------------ setup
    def create(self, gid, name, uid, purse=100_000_000, base=100_000, inc=100_000, cap=15):
        """Return this server's persistent auction, creating it only once."""
        existing = self.latest(gid)
        if existing:
            return existing["id"]
        if not name or not 2 <= cap <= 60 or min(purse, base, inc) <= 0:
            raise ValueError("Invalid auction settings.")
        unit = 1000 if base >= 10_000 else 1
        cur = self.db.execute("INSERT INTO auctions(guild_id,name,status,purse,base,increment,max_squad,created_by,created_at,unit) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (gid, name, "setup", purse, base, inc, cap, uid, _now(), unit))
        aid = cur.lastrowid
        session = self.db.execute("INSERT INTO auction_sessions(auction_id,session_no,status) VALUES(?,1,'setup')", (aid,))
        self.db.execute("UPDATE auctions SET current_session_id=? WHERE id=?", (session.lastrowid, aid))
        self.db.commit()
        return aid

    def set_option(self, aid, key, raw):
        a = self.get(aid)
        key = key.lower()
        if key not in OPTIONS:
            return False, "Unknown setting. Options: " + ", ".join(OPTIONS)
        col, lo, hi, _ = OPTIONS[key]
        if key in MONEY_OPTIONS:
            value = amount(raw)
        else:
            try:
                value = int(str(raw).strip())
            except ValueError:
                value = None
        if value is None or not lo <= value <= hi:
            return False, f"`{key}` needs a value between {lo:,} and {hi:,}."
        if key == "purse" and a["status"] != "setup":
            return False, f"`{key}` can only be changed before the auction starts."
        self.db.execute(f"UPDATE auctions SET {col}=? WHERE id=?", (value, aid))
        if key == "base":
            self.db.execute("UPDATE auction_players SET base=? WHERE auction_id=? AND status IN ('available','unsold')", (value, aid))
        if key == "purse":
            self.db.execute("UPDATE auction_teams SET purse=? WHERE auction_id=?", (value, aid))
        if key in ("timer", "bidtimer") and a["current_player"] and a["deadline"] and a["status"] == "live":
            seconds = value if key == "timer" and not a["current_team"] else None
            if seconds:
                self.db.execute("UPDATE auctions SET deadline=? WHERE id=?", (_now() + seconds, aid))
        self.db.commit()
        return True, value

    def add_team(self, aid, gid, name):
        a = self.get(aid)
        name = " ".join(name.split())
        if not name:
            return False, "Give the team a name."
        try:
            cur = self.db.execute("INSERT INTO auction_teams(auction_id,guild_id,name,name_key,captain,purse,rtm) VALUES(?,?,?,?,?,?,?)",
                                  (aid, gid, name, norm(name), None, a["purse"], a["rtm_default"] or 0))
            self.db.commit()
        except sqlite3.IntegrityError:
            return False, "That team name already exists."
        return True, cur.lastrowid

    def set_captain(self, aid, tid, uid):
        try:
            self.db.execute("UPDATE auction_teams SET captain=? WHERE id=?", (uid, tid))
            self.db.commit()
        except sqlite3.IntegrityError:
            return False
        return True

    def remove_team(self, aid, tid):
        if self.count(aid, tid):
            return False, "That team already owns players."
        self.db.execute("DELETE FROM auction_teams WHERE id=?", (tid,))
        self.db.commit()
        return True, None

    def ensure_session(self, aid):
        a = self.get(aid)
        sid = a["current_session_id"] if a else None
        current = self.db.execute("SELECT * FROM auction_sessions WHERE id=?", (sid,)).fetchone() if sid else None
        if current and current["status"] in ("setup", "live", "paused"):
            return current["id"]
        next_no = self.db.execute("SELECT COALESCE(MAX(session_no),0)+1 FROM auction_sessions WHERE auction_id=?", (aid,)).fetchone()[0]
        cur = self.db.execute("INSERT INTO auction_sessions(auction_id,session_no,status) VALUES(?,?,'setup')", (aid, next_no))
        sid = cur.lastrowid
        self.db.execute("UPDATE auctions SET current_session_id=?,status='setup',current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?", (sid, aid))
        self.db.commit()
        return sid

    def start_session(self, aid):
        sid = self.ensure_session(aid)
        self.db.execute("UPDATE auction_sessions SET status='live',started_at=?,ended_at=NULL WHERE id=?", (_now(), sid))
        self.db.execute("UPDATE auctions SET status='live' WHERE id=?", (aid,))
        self.db.commit()
        return sid

    def add_player(self, aid, name, user_id=None, prev=None):
        """Add one player to the current persistent-auction session."""
        a = self.get(aid)
        sid = self.ensure_session(aid)
        a = self.get(aid)
        name = " ".join(str(name).split())
        if not name:
            return "bad", None
        key = norm(name) + (f"#{user_id}" if user_id else "")
        try:
            cur = self.db.execute("INSERT INTO auction_players(auction_id,name,name_key,category,base,seq,user_id,prev_team,session_id) VALUES(?,?,?,?,?,?,?,?,?)",
                                  (aid, name, key, "Player", a["base"], self.next_seq(aid), user_id, prev, sid))
            self.db.commit()
        except sqlite3.IntegrityError:
            return "dup", None
        return "ok", cur.lastrowid

    def set_prev_team(self, aid, pid, team_name):
        self.db.execute("UPDATE auction_players SET prev_team=? WHERE id=? AND auction_id=?", (team_name, pid, aid))
        self.db.commit()

    # ------------------------------------------------------------------------------------------ live log boards
    LOG_KINDS = ("sold", "unsold", "purse", "squad", "queue", "bids", "summary", "hot", "trade")

    DEFAULT_ON = ("sold", "unsold", "purse", "squad", "summary")

    def effective_logs(self, a):
        """kind -> channel id. Unset kinds in DEFAULT_ON use the main auction channel; 0 means switched off."""
        out = {}
        saved = self.log_channels(a["id"])
        for k in self.LOG_KINDS:
            cid = saved.get(k)
            if cid is None and k in self.DEFAULT_ON:
                cid = a["view_channel"]
            if cid:
                out[k] = cid
        return out

    def set_log_channel(self, aid, kind, channel_id):
        """channel_id: a channel, 0 = off, None = back to the default."""
        if channel_id:
            self.db.execute("INSERT INTO auction_logch(auction_id,kind,channel_id) VALUES(?,?,?) ON CONFLICT(auction_id,kind) DO UPDATE SET channel_id=excluded.channel_id", (aid, kind, channel_id))
        else:
            self.db.execute("DELETE FROM auction_logch WHERE auction_id=? AND kind=?", (aid, kind))
            self.db.execute("DELETE FROM auction_logmsg WHERE auction_id=? AND kind=?", (aid, kind))
            if channel_id == 0:
                self.db.execute("INSERT INTO auction_logch(auction_id,kind,channel_id) VALUES(?,?,0)", (aid, kind))
        self.db.commit()

    def log_channels(self, aid):
        return {r["kind"]: r["channel_id"] for r in self.db.execute("SELECT kind,channel_id FROM auction_logch WHERE auction_id=?", (aid,))}

    def log_message(self, aid, kind, key=""):
        return self.db.execute("SELECT * FROM auction_logmsg WHERE auction_id=? AND kind=? AND key=?", (aid, kind, str(key))).fetchone()

    def save_log_message(self, aid, kind, key, channel_id, message_id):
        self.db.execute("INSERT INTO auction_logmsg(auction_id,kind,key,channel_id,message_id) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(auction_id,kind,key) DO UPDATE SET channel_id=excluded.channel_id,message_id=excluded.message_id", (aid, kind, str(key), channel_id, message_id))
        self.db.commit()

    def forget_log_messages(self, aid, kind):
        self.db.execute("DELETE FROM auction_logmsg WHERE auction_id=? AND kind=?", (aid, kind))
        self.db.commit()

    def sales(self, aid):
        """Every sale and retention in the order it happened."""
        out = []
        for ev in self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind IN ('sold','retain') ORDER BY id", (aid,)):
            try:
                parts = ev["payload"].split(":")
                pid, tid, price = int(parts[0]), int(parts[1]), int(parts[2])
            except (ValueError, IndexError):
                continue
            p, t = self.player_by_id(pid), self.team_by_id(tid)
            if p and t and p["status"] == "sold":
                out.append({"name": p["name"], "team": t["name"], "price": price, "retained": ev["kind"] == "retain", "rtm": len(parts) > 3 and parts[3] == "1"})
        return out

    def unsold_players(self, aid):
        return self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status='unsold' ORDER BY seq", (aid,)).fetchall()

    THEMES = {1: "Floodlight", 2: "Pitch", 3: "Royal night"}

    def set_theme(self, aid, n):
        if n not in self.THEMES:
            return False
        self.db.execute("UPDATE auctions SET theme=? WHERE id=?", (n, aid))
        self.db.commit()
        return True

    def set_display(self, aid, mode):
        if mode not in ("image", "embed"):
            return False
        self.db.execute("UPDATE auctions SET display=? WHERE id=?", (mode, aid))
        self.db.commit()
        return True

    def set_method(self, aid, source, on):
        col = self.METHODS[source][0]
        self.db.execute(f"UPDATE auctions SET {col}=? WHERE id=?", (1 if on else 0, aid))
        self.db.commit()

    def queue(self, aid):
        return self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq", (aid,)).fetchall()

    def move_to_front(self, aid, pid):
        low = self.db.execute("SELECT COALESCE(MIN(seq),1) FROM auction_players WHERE auction_id=?", (aid,)).fetchone()[0]
        self.db.execute("UPDATE auction_players SET seq=?,status='available' WHERE id=? AND status IN ('available','unsold')", (low - 1, pid))
        self.db.commit()

    def remove_player(self, aid, pid):
        p = self.player_by_id(pid)
        if not p or p["status"] not in ("available", "unsold"):
            return False
        self.db.execute("DELETE FROM auction_players WHERE id=?", (pid,))
        self.db.commit()
        return True

    def set_rtm(self, aid, tid, n):
        self.db.execute("UPDATE auction_teams SET rtm=? WHERE id=?", (n, tid))
        self.db.commit()

    def shuffle(self, aid):
        order = [r["id"] for r in self.queue(aid)]
        seqs = sorted(self.db.execute("SELECT seq FROM auction_players WHERE id=?", (i,)).fetchone()[0] for i in order)
        random.shuffle(order)
        for i, sq in zip(order, seqs):
            self.db.execute("UPDATE auction_players SET seq=? WHERE id=?", (sq, i))
        self.db.commit()
        return len(order)

    def retain(self, aid, tid, player_name, price):
        a = self.get(aid)
        if a["status"] != "setup":
            return False, "Retentions can only be added before the auction starts."
        t = self.team_by_id(tid)
        p, _ = self.find_player(aid, player_name)
        if not p:
            status, pid = self.add_player(aid, player_name)
            if status != "ok":
                return False, "Could not add that player."
            p = self.player_by_id(pid)
        if self.count(aid, tid) >= a["max_squad"]:
            return False, "That squad is full."
        if price > self.remaining(t):
            return False, f"{t['name']} only has {money(self.remaining(t), a["currency_symbol"] or a["currency_name"])} left."
        self.db.execute("UPDATE auction_teams SET spent=spent+? WHERE id=?", (price, tid))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=?,retained=1 WHERE id=?", (tid, price, p["id"]))
        self.log(aid, "retain", f"{p['id']}:{tid}:{price}")
        self.db.commit()
        return True, p

    def readiness(self, aid):
        """What is still missing before the auction can start. Empty list = ready."""
        return self.checklist(aid)[0]

    def checklist(self, aid):
        """(problems that block the start, warnings worth a look, tips)."""
        a = self.get(aid)
        problems, warnings, tips = [], [], []
        teams = self.teams(aid)
        pool = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status IN ('available','unsold')", (aid,)).fetchone()[0]
        if len(teams) < 2:
            problems.append("Add at least two teams (`+auction team create <name>` or `+auction team bulk`).")
        for t in teams:
            if not t["captain"]:
                problems.append(f"**{t['name']}** has no captain (`+auction team captain {t['name']} @member`).")
        if pool < 1:
            problems.append("The queue is empty. Add players with `+add @member`, `+add @role` or `+add Name`.")
        if not (a["allow_btn"] or a["allow_cmd"] or a["allow_num"]):
            problems.append("Every way of bidding is switched off (`+auction bidding buttons`, `cmd`, `numbers` or `all`).")
        if a["base"] > a["purse"]:
            problems.append("The base price is higher than a team's purse.")
        need = (a["min_squad"] or 0) * a["base"]
        if need > a["purse"]:
            problems.append(f"A team's purse cannot even cover the minimum squad at base price ({need:,} needed).")
        slots = len(teams) * a["max_squad"]
        if teams and 0 < pool < len(teams) * (a["min_squad"] or 0):
            warnings.append(f"Only {pool} player(s) in the queue for {len(teams)} teams that each need {a['min_squad']}.")
        elif teams and pool and pool < slots:
            warnings.append(f"{pool} player(s) for {slots} squad slots, so not every squad can be filled.")
        logs = self.effective_logs(a)
        if not a["view_channel"]:
            tips.append("Run `+auction start` in the channel where the auction should happen; logs default to that channel.")
        else:
            tips.append("Logs: " + (", ".join(k for k in self.LOG_KINDS if k in logs) or "none") + " (change with the `+set...logs` commands).")
        plain = sum(1 for t in teams if not t["color"])
        if plain:
            tips.append(f"{plain} team(s) have no colour/logo yet (`+auction team color <team> #hex`, `+auction team logo <team>`).")
        nophoto = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status='available' AND user_id IS NULL AND photo IS NULL", (aid,)).fetchone()[0]
        if nophoto:
            tips.append(f"{nophoto} name-only player(s) show a letter; add a picture with `+auction photo <player>`.")
        return problems, warnings, tips

    def set_team_style(self, tid, color=None, logo=None, clear_logo=False):
        if color is not None:
            self.db.execute("UPDATE auction_teams SET color=? WHERE id=?", (color or None, tid))
        if logo is not None or clear_logo:
            self.db.execute("UPDATE auction_teams SET logo=? WHERE id=?", (logo, tid))
        self.db.commit()

    def set_photo(self, pid, data):
        self.db.execute("UPDATE auction_players SET photo=? WHERE id=?", (data, pid))
        self.db.commit()

    def rename(self, aid, name):
        self.db.execute("UPDATE auctions SET name=? WHERE id=?", (name, aid))
        self.db.commit()

    def reset_all(self, aid):
        """Wipe teams, players, bids, history and sessions; keep the auction and its settings. Back to a fresh setup."""
        for table in ("auction_bids", "auction_events", "auction_players", "auction_teams", "auction_logmsg", "auction_sessions"):
            self.db.execute(f"DELETE FROM {table} WHERE auction_id=?", (aid,))
        session = self.db.execute("INSERT INTO auction_sessions(auction_id,session_no,status) VALUES(?,1,'setup')", (aid,))
        self.db.execute("UPDATE auctions SET status='setup',current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL,paused_left=NULL,round=1,view_message=NULL,"
                        "ended_at=NULL,current_session_id=? WHERE id=?", (session.lastrowid, aid))
        self.db.commit()

    # ------------------------------------------------------------------------------------------ trades
    def trade_check(self, aid, ta, tb, give, get, cash):
        """give: player ids ta hands to tb; get: player ids tb hands to ta; cash > 0 means ta pays tb. Returns (ok, message)."""
        a = self.get(aid)
        if not a or not a["trade_enabled"]:
            return False, "Trades are currently disabled by auction staff."
        if ta == tb:
            return False, "A team cannot trade with itself."
        if not give and not get and not cash:
            return False, "Nothing to trade."
        A, B = self.team_by_id(ta), self.team_by_id(tb)
        if not A or not B:
            return False, "Team not found."
        gp, rp = [self.player_by_id(i) for i in give], [self.player_by_id(i) for i in get]
        for p, owner in [(p, A) for p in gp] + [(p, B) for p in rp]:
            if not p or p["status"] != "sold" or p["team_id"] != owner["id"]:
                return False, f"{p['name'] if p else 'A player'} is not in {owner['name']}'s squad."
        if len(set(give)) != len(give) or len(set(get)) != len(get):
            return False, "A player is listed twice."
        if self.count(aid, ta) - len(give) + len(get) > a["max_squad"]:
            return False, f"{A['name']} would have more than {a['max_squad']} players."
        if self.count(aid, tb) - len(get) + len(give) > a["max_squad"]:
            return False, f"{B['name']} would have more than {a['max_squad']} players."
        out_a, in_a = sum(p["price"] or 0 for p in gp), sum(p["price"] or 0 for p in rp)
        spent_a = A["spent"] - out_a + in_a + cash
        spent_b = B["spent"] + out_a - in_a - cash
        if spent_a > A["purse"]:
            return False, f"{A['name']} cannot afford this trade."
        if spent_b > B["purse"]:
            return False, f"{B['name']} cannot afford this trade."
        return True, ""

    def execute_trade(self, aid, ta, tb, give, get, cash):
        ok, why = self.trade_check(aid, ta, tb, give, get, cash)
        if not ok:
            return False, why
        gp, rp = [self.player_by_id(i) for i in give], [self.player_by_id(i) for i in get]
        out_a, in_a = sum(p["price"] or 0 for p in gp), sum(p["price"] or 0 for p in rp)
        self.db.execute("UPDATE auction_teams SET spent=spent-?+?+? WHERE id=?", (out_a, in_a, cash, ta))
        self.db.execute("UPDATE auction_teams SET spent=spent+?-?-? WHERE id=?", (out_a, in_a, cash, tb))
        for pid in give:
            self.db.execute("UPDATE auction_players SET team_id=? WHERE id=?", (tb, pid))
        for pid in get:
            self.db.execute("UPDATE auction_players SET team_id=? WHERE id=?", (ta, pid))
        self.log(aid, "trade", f"{ta}:{tb}:{','.join(map(str, give))}:{','.join(map(str, get))}:{cash}")
        self.db.commit()
        return True, ""

    def trades_done(self, aid, tid):
        n = 0
        for ev in self.db.execute("SELECT payload FROM auction_events WHERE auction_id=? AND kind='trade'", (aid,)).fetchall():
            try:
                ta, tb = ev["payload"].split(":")[:2]
                n += tid in (int(ta), int(tb))
            except ValueError:
                pass
        return n

    def trades(self, aid, limit=10):
        out = []
        for ev in self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind='trade' ORDER BY id DESC LIMIT ?", (aid, limit)).fetchall():
            try:
                ta, tb, give, get, cash = ev["payload"].split(":")
                names = lambda ids: [(self.player_by_id(int(i)) or {"name": "?"})["name"] for i in ids.split(",") if i]
                A, B = self.team_by_id(int(ta)), self.team_by_id(int(tb))
                out.append({"at": ev["at"], "a": A["name"] if A else "?", "b": B["name"] if B else "?", "give": names(give), "get": names(get), "cash": int(cash)})
            except (ValueError, TypeError):
                continue
        return out

    def wipe_guild(self, gid):
        """Delete every auction of this server (settings, teams, players, bids, logs, sessions). Returns the removed auction ids."""
        ids = [r["id"] for r in self.db.execute("SELECT id FROM auctions WHERE guild_id=?", (gid,)).fetchall()]
        for aid in ids:
            for table in ("auction_bids", "auction_events", "auction_players", "auction_teams", "auction_logmsg", "auction_logch", "auction_cats", "auction_sessions"):
                self.db.execute(f"DELETE FROM {table} WHERE auction_id=?", (aid,))
            self.db.execute("DELETE FROM auctions WHERE id=?", (aid,))
        self.db.commit()
        return ids

    def reset_keep_settings(self, gid, aid):
        """Fresh start: remove every other (archived) auction of the server and empty this one. Its settings stay; the name goes back to 'Auction'."""
        others = [r["id"] for r in self.db.execute("SELECT id FROM auctions WHERE guild_id=? AND id<>?", (gid, aid)).fetchall()]
        for oid in others:
            for table in ("auction_bids", "auction_events", "auction_players", "auction_teams", "auction_logmsg", "auction_logch", "auction_cats", "auction_sessions"):
                self.db.execute(f"DELETE FROM {table} WHERE auction_id=?", (oid,))
            self.db.execute("DELETE FROM auctions WHERE id=?", (oid,))
        self.reset_all(aid)
        self.db.execute("UPDATE auctions SET name='Auction' WHERE id=?", (aid,))
        self.db.commit()

    def clear_queue(self, aid, include_unsold=False):
        """Delete every player still waiting in the queue (never the one on the block or anyone sold). Returns how many."""
        statuses = ("available", "unsold") if include_unsold else ("available",)
        marks = ",".join("?" * len(statuses))
        n = self.db.execute(f"DELETE FROM auction_players WHERE auction_id=? AND status IN ({marks})", (aid, *statuses)).rowcount
        self.db.commit()
        return n

    def hot_players(self, aid, limit=5):
        return self.db.execute("SELECT p.name,p.bids,p.price,p.base,p.status,t.name team FROM auction_players p LEFT JOIN auction_teams t ON t.id=p.team_id "
                               "WHERE p.auction_id=? AND p.bids>0 ORDER BY p.bids DESC, p.price DESC LIMIT ?", (aid, limit)).fetchall()

    def top_prices(self, aid, limit=3):
        return self.db.execute("SELECT p.name,p.price,p.base,t.name team FROM auction_players p JOIN auction_teams t ON t.id=p.team_id "
                               "WHERE p.auction_id=? AND p.status='sold' AND p.retained=0 ORDER BY p.price DESC LIMIT ?", (aid, limit)).fetchall()

    # ------------------------------------------------------------------------------------------ bidding rules
    def inc_for(self, a, current):
        return a["increment"]

    def min_bid(self, a, p=None):
        p = p or self.current(a)
        if not a["current_team"]:
            return p["base"]
        return a["current_bid"] + self.inc_for(a, a["current_bid"])

    def category_room(self, a, t, p):
        info = self.cat_info(a["id"], p["category"])
        if not info or not info["max_per_squad"]:
            return True
        n = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND team_id=? AND status='sold' AND LOWER(category)=?", (a["id"], t["id"], norm(p["category"]))).fetchone()[0]
        return n < info["max_per_squad"]

    def reserve_needed(self, a, t, exclude_pid=None):
        """Purse a team has to keep so it can still reach its minimum squad at the cheapest base prices left."""
        if not a["reserve"]:
            return 0
        goal = a["min_squad"] or a["max_squad"]
        slots = max(0, goal - self.count(a["id"], t["id"]) - 1)
        prices = [r[0] for r in self.db.execute("SELECT base FROM auction_players WHERE auction_id=? AND status='available' AND id IS NOT ? ORDER BY base", (a["id"], exclude_pid)).fetchall()]
        slots = min(slots, len(prices))
        return sum(prices[:slots])

    def bid_problem(self, a, t, p, value):
        """Why this team cannot bid `value` on this player (None = fine)."""
        if self.count(a["id"], t["id"]) >= a["max_squad"]:
            return "Your squad is full."
        if not self.category_room(a, t, p):
            return f"Your squad already has the maximum number of **{p['category']}** players."
        left = self.remaining(t)
        if value > left:
            return f"Only {money(left, a["currency_symbol"] or a["currency_name"])} left in your purse."
        keep = self.reserve_needed(a, t, p["id"])
        if left - value < keep:
            return f"That bid leaves too little purse to fill the rest of your squad (you must keep {money(keep, a["currency_symbol"] or a["currency_name"])} at base prices)."
        return None

    def can_open(self, a, t, p):
        return self.bid_problem(a, t, p, p["base"]) is None

    def eligible_teams(self, a, p):
        return [t for t in self.teams(a["id"]) if self.can_open(a, t, p)]

    def max_bid(self, a, t, p):
        """Highest amount this team can bid on the player right now."""
        keep = self.reserve_needed(a, t, p["id"])
        return max(0, self.remaining(t) - keep)

    METHODS = {"btn": ("allow_btn", "the buttons"), "cmd": ("allow_cmd", "`+b`"), "num": ("allow_num", "typing a number")}

    def methods_on(self, a):
        return [label for col, label in self.METHODS.values() if a[col]]

    def place_bid(self, gid, uid, raw=None, source="cmd"):
        """Atomically validate and record one captain bid."""
        # SQLite's write lock serializes bids even if more than one bot process
        # is connected to the same auction database. This prevents two captains
        # from both validating against a stale highest-bidder/current-bid row.
        self.db.execute("BEGIN IMMEDIATE")

        def reject(message, aid=None):
            self.db.rollback()
            return False, message, aid

        try:
            # Re-read the auction only after acquiring the write lock.
            a = self.live(gid)
            if not a or a["status"] != "live" or not a["current_player"]:
                return reject("No player is up for bidding right now.", None)

            col, label = self.METHODS.get(source, self.METHODS["cmd"])
            if not a[col]:
                return reject(
                    f"Bidding with {label} is switched off in this auction. "
                    f"Use: {', '.join(self.methods_on(a)) or 'nothing (bidding is closed)'}.",
                    a["id"],
                )

            t = self.team_of(a["id"], uid)
            if not t:
                return reject("Only team captains can bid.", a["id"])

            # Reject the current leader before parsing or changing any bid data.
            if a["current_team"] == t["id"]:
                return reject("Your team already has the highest bid.", a["id"])

            p = self.current(a)
            minimum = self.min_bid(a, p)
            value, error = parse_bid(raw, a["unit"] or 1, minimum, self.remaining(t))
            if error:
                return reject(error, a["id"])
            if value < minimum:
                return reject(
                    f"Bid must be at least {money(minimum, a['currency_symbol'] or a['currency_name'])}.",
                    a["id"],
                )

            problem = self.bid_problem(a, t, p, value)
            if problem:
                return reject(problem, a["id"])

            # The first accepted bid switches from the opening timer to the
            # auto-sell timer. Later bids restart that timer without shortening
            # a longer active bid window (e.g. after a staff settings change).
            now = _now()
            remaining_time = (a["deadline"] or 0) - now if a["current_team"] else 0
            deadline = now + max(remaining_time, a["bid_timer"] or 15)

            # Conditional update is a second guard: only update the same active
            # player, and never let the current team bid against itself.
            updated = self.db.execute(
                "UPDATE auctions SET current_bid=?,current_team=?,deadline=? "
                "WHERE id=? AND current_player=? "
                "AND (current_team IS NULL OR current_team != ?)",
                (value, t["id"], deadline, a["id"], p["id"], t["id"]),
            )
            if updated.rowcount != 1:
                return reject("Your team already has the highest bid. Please try again.", a["id"])

            now = _now()
            self.db.execute(
                "INSERT INTO auction_bids(auction_id,player_id,team_id,amount,user_id,at) "
                "VALUES(?,?,?,?,?,?)",
                (a["id"], p["id"], t["id"], value, uid, now),
            )
            self.db.execute(
                "UPDATE auction_players SET bids=bids+1 WHERE id=?",
                (p["id"],),
            )
            self.log(a["id"], "bid", f"{p['id']}:{t['id']}:{value}")
            self.db.commit()
            return True, (
                f"**{t['name']}** bids "
                f"**{money(value, a['currency_symbol'] or a['currency_name'])}** "
                f"for **{p['name']}**."
            ), a["id"]
        except Exception:
            self.db.rollback()
            raise

    def bids_for(self, aid, pid, limit=5):
        return self.db.execute("SELECT b.*,t.name team FROM auction_bids b JOIN auction_teams t ON t.id=b.team_id WHERE b.auction_id=? AND b.player_id=? AND b.voided=0 ORDER BY b.id DESC LIMIT ?", (aid, pid, limit)).fetchall()

    def undo_bid(self, aid):
        a = self.get(aid)
        if not a["current_player"]:
            return False, "No player is on the block."
        last = self.db.execute("SELECT * FROM auction_bids WHERE auction_id=? AND player_id=? AND voided=0 ORDER BY id DESC LIMIT 1", (aid, a["current_player"])).fetchone()
        if not last:
            return False, "There is no bid to undo."
        self.db.execute("UPDATE auction_bids SET voided=1 WHERE id=?", (last["id"],))
        self.db.execute("UPDATE auction_players SET bids=MAX(0,bids-1) WHERE id=?", (a["current_player"],))
        prev = self.db.execute("SELECT * FROM auction_bids WHERE auction_id=? AND player_id=? AND voided=0 ORDER BY id DESC LIMIT 1", (aid, a["current_player"])).fetchone()
        p = self.current(a)
        bid, team = (prev["amount"], prev["team_id"]) if prev else (p["base"], None)
        self.db.execute("UPDATE auctions SET current_bid=?,current_team=?,deadline=? WHERE id=?", (bid, team, _now() + (a["bid_timer"] or 15), aid))
        self.db.commit()
        return True, f"Removed the last bid ({money(last['amount'], a["currency_symbol"] or a["currency_name"])})."

    # ------------------------------------------------------------------------------------------ the flow of a lot
    def start_lot(self, aid, pid):
        a = self.get(aid)
        p = self.player_by_id(pid)
        if not a or not p or a["status"] != "live" or a["current_player"]:
            return False
        self.db.execute("UPDATE auction_players SET status='bidding' WHERE id=?", (pid,))
        self.db.execute("UPDATE auctions SET current_player=?,current_bid=?,current_team=NULL,deadline=?,view_message=NULL WHERE id=?",
                        (pid, p["base"], _now() + a["timer_seconds"], aid))
        self.db.commit()
        return True

    def pick_next(self, aid):
        """Next player somebody can actually afford. Players nobody can take are marked unsold on the spot."""
        a = self.get(aid)
        skipped = []
        while True:
            p = self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT 1", (aid,)).fetchone()
            if not p:
                return None, skipped
            if self.eligible_teams(a, p):
                return p, skipped
            self.db.execute("UPDATE auction_players SET status='unsold' WHERE id=?", (p["id"],))
            self.log(aid, "unsold", f"{p['id']}:auto")
            self.db.commit()
            skipped.append(p)

    def lot_number(self, aid, p):
        total = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=?", (aid,)).fetchone()[0]
        done = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status IN ('sold','unsold') AND retained=0", (aid,)).fetchone()[0]
        return done + 1, total

    def upcoming(self, aid, limit=6):
        return self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND status='available' ORDER BY seq LIMIT ?", (aid, limit)).fetchall()

    def rtm_candidate(self, a, p, winner_tid, price):
        """The team that could Right-to-Match this sale, if any."""
        prev = norm(p["prev_team"])
        if not prev or not a["current_team"]:
            return None
        t = next((x for x in self.teams(a["id"]) if x["name_key"] == prev), None)
        if not t or t["id"] == winner_tid or (t["rtm"] or 0) <= 0 or not t["captain"]:
            return None
        if self.bid_problem(a, t, p, price):
            return None
        return t

    def sell(self, aid, tid, price, rtm=False):
        a = self.get(aid)
        if not a or not a["current_player"]:
            return None
        p = self.current(a)
        t = self.team_by_id(tid)
        if not t or self.count(aid, tid) >= a["max_squad"] or price > self.remaining(t):
            return None
        self.db.execute("UPDATE auction_teams SET spent=spent+?,rtm=rtm-? WHERE id=?", (price, 1 if rtm else 0, tid))
        self.db.execute("UPDATE auction_players SET status='sold',team_id=?,price=? WHERE id=?", (tid, price, p["id"]))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?", (aid,))
        self.log(aid, "sold", f"{p['id']}:{tid}:{price}:{1 if rtm else 0}")
        self.db.commit()
        return self.player_by_id(p["id"])

    def mark_unsold(self, aid):
        a = self.get(aid)
        if not a or not a["current_player"]:
            return None
        pid = a["current_player"]
        self.db.execute("UPDATE auction_players SET status='unsold' WHERE id=?", (pid,))
        self.db.execute("UPDATE auction_bids SET voided=1 WHERE auction_id=? AND player_id=?", (aid, pid))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?", (aid,))
        self.log(aid, "unsold", f"{pid}")
        self.db.commit()
        return self.player_by_id(pid)

    def skip_lot(self, aid):
        """Send the player on the block to the back of the queue, bids cleared."""
        a = self.get(aid)
        if not a or not a["current_player"]:
            return None
        pid = a["current_player"]
        self.db.execute("UPDATE auction_players SET status='available',seq=? WHERE id=?", (self.next_seq(aid), pid))
        self.db.execute("UPDATE auction_bids SET voided=1 WHERE auction_id=? AND player_id=?", (aid, pid))
        self.db.execute("UPDATE auctions SET current_player=NULL,current_bid=0,current_team=NULL,deadline=NULL WHERE id=?", (aid,))
        self.db.commit()
        return self.player_by_id(pid)

    def reauction(self, aid):
        rows = self.db.execute("SELECT id FROM auction_players WHERE auction_id=? AND status='unsold' ORDER BY seq", (aid,)).fetchall()
        for r in rows:
            self.db.execute("UPDATE auction_players SET status='available',seq=? WHERE id=?", (self.next_seq(aid), r["id"]))
        self.db.commit()
        return len(rows)

    def unsold_count(self, aid):
        return self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status='unsold'", (aid,)).fetchone()[0]

    def next_round(self, aid):
        a = self.get(aid)
        n = self.reauction(aid)
        if n:
            self.db.execute("UPDATE auctions SET round=round+1 WHERE id=?", (aid,))
            self.db.commit()
        return n

    def all_full(self, a):
        teams = self.teams(a["id"])
        return bool(teams) and all(self.count(a["id"], t["id"]) >= a["max_squad"] for t in teams)

    def finish(self, aid):
        a = self.get(aid)
        if a["current_player"]:
            self.skip_lot(aid)
        self.db.execute("UPDATE auctions SET status='ended',ended_at=?,deadline=NULL WHERE id=?", (_now(), aid))
        if a["current_session_id"]:
            self.db.execute("UPDATE auction_sessions SET status='ended',ended_at=? WHERE id=?", (_now(), a["current_session_id"]))
        self.db.commit()

    def pause(self, aid):
        a = self.get(aid)
        left = max(1, (a["deadline"] or _now()) - _now()) if a["current_player"] else None
        self.db.execute("UPDATE auctions SET status='paused',paused_left=?,deadline=NULL WHERE id=?", (left, aid))
        self.db.commit()

    def resume(self, aid):
        a = self.get(aid)
        deadline = _now() + (a["paused_left"] or a["timer_seconds"]) if a["current_player"] else None
        self.db.execute("UPDATE auctions SET status='live',deadline=?,paused_left=NULL WHERE id=?", (deadline, aid))
        self.db.commit()

    def undo_player_sale(self, aid, pid):
        """Reverse a selected sale, refund its team and put the player first in queue."""
        a = self.get(aid)
        rows = self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind='sold' ORDER BY id DESC", (aid,)).fetchall()
        ev = None
        parts = None
        for row in rows:
            try:
                candidate = row["payload"].split(":")
                if int(candidate[0]) == int(pid):
                    ev, parts = row, candidate
                    break
            except (ValueError, IndexError):
                continue
        if not ev:
            return False, "No sale record was found for that player."
        try:
            sold_pid, tid, price = int(parts[0]), int(parts[1]), int(parts[2])
            rtm = len(parts) > 3 and parts[3] == "1"
        except (ValueError, IndexError):
            return False, "Could not safely reverse that sale."
        p = self.player_by_id(sold_pid)
        if not p or p["status"] != "sold":
            return False, "That player is no longer sold."
        if p["team_id"] != tid:
            return False, "That player has been traded since the sale. Reverse the trade first."
        if a["current_player"]:
            self.skip_lot(aid)
        low = self.db.execute("SELECT COALESCE(MIN(seq),1) FROM auction_players WHERE auction_id=?", (aid,)).fetchone()[0]
        self.db.execute("UPDATE auction_teams SET spent=MAX(0,spent-?),rtm=rtm+? WHERE id=?", (price, 1 if rtm else 0, tid))
        self.db.execute("UPDATE auction_players SET status='available',team_id=NULL,price=NULL,seq=? WHERE id=?", (low - 1, sold_pid))
        self.db.execute("UPDATE auction_bids SET voided=1 WHERE auction_id=? AND player_id=?", (aid, sold_pid))
        self.db.execute("UPDATE auction_players SET bids=0 WHERE id=?", (sold_pid,))
        self.db.execute("DELETE FROM auction_events WHERE id=?", (ev["id"],))
        self.db.commit()
        return True, self.player_by_id(sold_pid)

    def undo_sale(self, aid):
        """Reverse the latest sale. The player goes to the front of the queue so bidding can start over."""
        a = self.get(aid)
        ev = self.db.execute("SELECT * FROM auction_events WHERE auction_id=? AND kind='sold' ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
        if not ev:
            return False, "There is no sale to undo."
        try:
            parts = ev["payload"].split(":")
            pid, tid, price = int(parts[0]), int(parts[1]), int(parts[2])
            rtm = len(parts) > 3 and parts[3] == "1"
        except ValueError:
            return False, "Could not safely undo that sale."
        p = self.player_by_id(pid)
        if not p or p["status"] != "sold":
            return False, "That player is no longer sold."
        if p["team_id"] != tid:
            return False, "That player was traded after the sale, so it cannot be undone."
        low = self.db.execute("SELECT COALESCE(MIN(seq),1) FROM auction_players WHERE auction_id=?", (aid,)).fetchone()[0]
        if a["current_player"]:
            self.skip_lot(aid)
            self.db.execute("UPDATE auction_players SET seq=? WHERE id=?", (low - 2, a["current_player"]))
        self.db.execute("UPDATE auction_teams SET spent=MAX(0,spent-?),rtm=rtm+? WHERE id=?", (price, 1 if rtm else 0, tid))
        self.db.execute("UPDATE auction_players SET status='available',team_id=NULL,price=NULL,seq=? WHERE id=?", (low - 3, pid))
        self.db.execute("UPDATE auction_bids SET voided=1 WHERE auction_id=? AND player_id=?", (aid, pid))
        self.db.execute("UPDATE auction_players SET bids=0 WHERE id=?", (pid,))
        self.db.execute("DELETE FROM auction_events WHERE id=?", (ev["id"],))
        self.db.commit()
        return True, p

    # ------------------------------------------------------------------------------------------ results
    def summary(self, aid):
        a = self.get(aid)
        teams = []
        for t in self.teams(aid):
            squad = self.squad(aid, t["id"])
            teams.append({"team": t, "name": t["name"], "captain": t["captain"], "spent": t["spent"], "remaining": self.remaining(t),
                          "purse": t["purse"], "count": len(squad), "players": squad, "rtm": t["rtm"] or 0})
        sold = self.db.execute("SELECT p.*,t.name team FROM auction_players p JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? AND p.status='sold' AND p.retained=0 ORDER BY p.price DESC, p.name", (aid,)).fetchall()
        retained = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND retained=1", (aid,)).fetchone()[0]
        unsold = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status='unsold'", (aid,)).fetchone()[0]
        left = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=? AND status IN ('available','bidding')", (aid,)).fetchone()[0]
        total = sum(r["price"] for r in sold)
        war = self.db.execute("SELECT p.name,p.bids,t.name team FROM auction_players p LEFT JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? ORDER BY p.bids DESC LIMIT 1", (aid,)).fetchone()
        over = max((r for r in sold if r["base"]), key=lambda r: r["price"] / r["base"], default=None)
        return {"auction": a, "teams": sorted(teams, key=lambda x: -x["spent"]), "top": list(sold[:5]), "sold": len(sold), "retained": retained,
                "unsold": unsold, "left": left, "total": total, "avg": (total // len(sold)) if sold else 0,
                "war": dict(war) if war and war["bids"] else None, "multiple": dict(over) if over else None}

    def export_csv(self, aid):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["player", "category", "role", "base", "status", "team", "price", "bids", "retained"])
        for r in self.db.execute("SELECT p.*,t.name team FROM auction_players p LEFT JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? ORDER BY p.seq", (aid,)):
            w.writerow([r["name"], r["category"], r["pos"] or "", r["base"], r["status"], r["team"] or "", r["price"] or "", r["bids"], r["retained"]])
        out.write("\n")
        w.writerow(["bid_log: time", "player", "team", "amount", "voided"])
        for r in self.db.execute("SELECT b.*,p.name pname,t.name tname FROM auction_bids b JOIN auction_players p ON p.id=b.player_id JOIN auction_teams t ON t.id=b.team_id WHERE b.auction_id=? ORDER BY b.id", (aid,)):
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["at"])), r["pname"], r["tname"], r["amount"], r["voided"]])
        return out.getvalue()
