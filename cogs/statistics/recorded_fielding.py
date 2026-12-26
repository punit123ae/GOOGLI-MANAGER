"""Competition-scoped recorded catches and drops."""
import sqlite3


def fielding_totals(db, guild_id, competition, *, player=None):
    """Use saved live totals for Main and imported competition totals elsewhere."""
    if db is None:
        return {}
    try:
        if competition == "MAIN TOURNAMENT":
            where = " AND user_id=?" if player is not None else ""
            rows = db.execute(
                "SELECT user_id, catches_caught, catches_dropped FROM fielding_stats WHERE guild_id=?" + where,
                (guild_id,) if player is None else (guild_id, player),
            )
        else:
            where = " AND f.user_id=?" if player is not None else ""
            rows = db.execute(
                """SELECT f.user_id, SUM(f.catches_taken), SUM(f.catches_dropped)
                   FROM player_match_fielding f
                   JOIN stats_imports i ON i.source_message_id=f.source_message_id
                   WHERE i.guild_id=? AND i.competition=?""" + where + " GROUP BY f.user_id",
                (guild_id, competition) if player is None else (guild_id, competition, player),
            )
        return {int(uid): (int(caught or 0), int(dropped or 0)) for uid, caught, dropped in rows}
    except sqlite3.Error:
        return {}
