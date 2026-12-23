"""A small synthetic league (four teams of twelve) shaped like CompareTeams._guild_rows()."""
import random

TEAMS = ["Delhi Capitals", "Royal Challengers Bengaluru", "Chennai Kings", "Mumbai"]


def league(fielding=True, matches=8, size=12, seed=7):
    rnd = random.Random(seed)
    stats, field, players, field_players = {}, {}, {}, {}
    for t, team in enumerate(TEAMS):
        key = team.casefold()
        for i in range(size):
            uid = 1000 + t * 100 + i
            role = "bat" if i < 5 else "all" if i < 8 else "bowl"
            rows = []
            for mid in range(1, matches + 1 - (i % 4)):
                faced = rnd.randint(8, 30) if role != "bowl" else rnd.randint(0, 6)
                balls = 0 if role == "bat" else rnd.choice((6, 12, 18))
                rows.append({"mid": 5000 + mid, "runs": int(faced * rnd.uniform(.7, 2.0)), "balls_faced": faced,
                             "runs_conceded": int(balls * rnd.uniform(.8, 1.9)), "balls_bowled": balls,
                             "wickets": rnd.choice((0, 0, 1, 2, 3)) if balls else 0, "not_out": rnd.choice((0, 0, 1))})
            caught, dropped = rnd.randint(0, 7), rnd.randint(0, 3)
            stats.setdefault(key, {})[uid] = rows
            players[uid] = rows
            field.setdefault(key, {})[uid] = (caught, dropped)
            field_players[uid] = (caught, dropped)
    return {"stats": stats, "fielding": field, "players": players, "fielding_players": field_players,
            "typical": 11, "fielding_enabled": fielding}
