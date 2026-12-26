"""Protect roles used by another registered team or as the server base role."""


def role_is_protected(db, guild_id, role_id, removed_team_id):
    return bool(db.execute(
        "SELECT 1 FROM team_base_role_settings WHERE guild_id=? AND role_id=? "
        "UNION ALL SELECT 1 FROM team_role_settings s JOIN registered_teams t ON t.id=s.team_id "
        "WHERE t.guild_id=? AND t.id<>? AND s.role_id=? AND t.status IN ('approved', 'pending') LIMIT 1",
        (guild_id, role_id, guild_id, removed_team_id, role_id),
    ).fetchone())
