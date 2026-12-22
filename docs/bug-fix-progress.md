# Bug-fix progress

## Competition settings, team profiles and statistics imports

- Reproduced `+teaminfo` rejecting settings saved in the bot database when the team-registration database is separate. Profile scope, labels, tournament history and validation now use the bot database. Team membership and role queries still use the registration database.
- Confirmed that a successful catches-off `+as` import raised `UnboundLocalError` while composing its reply. The reply now follows the completed catch scan. The audit header keeps the importer, source link and player count in either mode.
- Settings and ranking reads now propagate SQLite errors. The settings save action reports database failures and keeps the draft available for retry.
- Team profiles check the live settings and invalidate rendered data when the standing, competition label or import revision changes. History reads each mapped competition's settings, including archived competitions with retained settings.
- Regression coverage exercises a real settings save, separate databases, per-guild settings, cache refresh, both catches modes, audit reporting, and a released fixture imported and retried through `+as`.

## Phase 2 competition identity

- Planner plans store their statistics competition keys. Changing a Channels mapping updates only the selected season and is blocked once that competition has linked raw statistics. Replacing a live pre-upgrade plan snapshots its live links in the same planner transaction.
- New legacy stages keep the active competition chosen at creation. Existing stages recover a link only from consistent, stage-scoped score evidence. Stage renames retain the original scorecard scope. Legacy automated imports use the stage link, and their reports use the recorded import key. Admins can explicitly link a known legacy stage using `+competition linkstage <stage> | <competition>`.
- Older completed planner seasons without stored links recover their competition from recorded raw-stat source IDs when those imports agree. If evidence is missing or conflicts, the competition association is unavailable. Historical data stays in storage, and the team profile keeps the statistics setup gate.

## Phase 2 image foundation

- Shared reports use role-coloured lighting, satin panels, soft shadows and a single antialiased portrait frame. Compared the Runs leaderboard, H2H and Design 6 at native resolution and 414 px wide, with dark, bright, matching and missing role colours.
- Premium player leaderboard entries, Design 6 and fielding profiles skip crest requests and attached badges. Standalone crests still render for team identity.

## Verification

- All 163 focused tests passed locally, covering competition setup, imports, reports, team profiles, ranking and tournament integration. Run `python tests/smoke_startup.py --registry <path>` after changes to these command paths.
- The offline registry matched the previous release with 50 extensions and 328 prefix commands.
- Phase 2 competition identity passed 151 focused tests covering season rollover, remapping, archived score evidence, unknown and conflicting legacy stages, rename safety and automated import scoping.
- Phase 2 graphics passed 49 focused tests. Startup and the command registry still match Phase 1.

## Background and premium leaderboard refinement

- Restored the premium leaderboard's approved category lighting and the split role-colour canvas for head-to-head and match comparisons. The Googli Manager header follows the active palette while retaining the approved lockup.
- Refined the podium and standings presentation. Fixed a reproduced overlap between three-digit podium scores and long team names. The Fantasy board retains all supporting values and recent run and wicket figures.
- Inspected Runs, Fantasy Points and H2H at full size and 414 px wide. All 35 focused tests passed. Startup loaded 50 extensions and 328 commands, and the registry matched Phase 2.

## Fielding reports

- My Fielding shows catch efficiency and the latest imported results. Individual matches show recorded opportunities when available. Opponents come from match snapshots with two identifiable sides, and dates are labelled as import dates.
- Team Comparison retains the active roster benchmark when a player has too few recorded chances to rank. Server Overview counts players with recorded catch outcomes and gives equal results the same rank.
- Both test designs show unavailable catch rates as a dash. The first design no longer reports a zero drop cost when nothing was tracked, and the preview buttons highlight the selected design.
- Inspected all three live reports at 1600 × 900 and 414 px wide. Regression coverage includes competition selection, access, catches changes, sparse data, missing avatars and tied ranks.
