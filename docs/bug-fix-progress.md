# Bug-fix progress

## Competition settings, team profiles and statistics imports

- Reproduced `+teaminfo` rejecting settings saved in the bot database when the team-registration database is separate. Profile scope, labels, tournament history and validation now use the bot database. Team membership and role queries still use the registration database.
- Confirmed that a successful catches-off `+as` import raised `UnboundLocalError` while composing its reply. The reply now follows the completed catch scan. The audit header keeps the importer, source link and player count in either mode.
- Settings and ranking reads now propagate SQLite errors. The settings save action reports database failures and keeps the draft available for retry.
- Team profiles check the live settings and invalidate rendered data when the standing, competition label or import revision changes. History reads each mapped competition's settings, including archived competitions with retained settings.
- Regression coverage exercises a real settings save, separate databases, per-guild settings, cache refresh, both catches modes, audit reporting, and a released fixture imported and retried through `+as`.

## Deferred to Phase 6

- `cogs/tournaments/tournament_bridge.py` reads saved season plans, while `cogs/tournaments/tournament_admin.py` resolves competition labels using guild-level mappings. If an admin reuses a label and remaps it in a later season, a historical stage may be filtered against the new mapping. Verification against real remapped seasons and any migration design are deferred.
- Legacy points stages without a matching competition label still follow the guild's default. The legacy stage records inspected here do not provide a durable competition key to recover an earlier default after it changes.

## Verification

- All 163 focused tests passed locally, covering competition setup, imports, reports, team profiles, ranking and tournament integration. Run `python tests/smoke_startup.py --registry <path>` after changes to these command paths.
- The offline registry matched the previous release with 50 extensions and 328 prefix commands.
