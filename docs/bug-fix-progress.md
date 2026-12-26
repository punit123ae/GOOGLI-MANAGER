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

## Phase 4: player profile, team profile and comparison graphics

- Kept the approved team profile overview, team stats and tournament history layouts, the header, role-colour backgrounds and portrait frames.
- Design 6: larger small labels for phones, stronger category tints with a top tab. The recent-form average now divides by innings batted, not matches, and the window is labelled in matches.
- Comparisons: long player and team names wrap onto two lines; losing bars are dimmed and information-only rows have an empty track. `+compareplayers` uses the split role-colour canvas, and a player without a team colour gets a distinct fallback (`+whatif` too).
- Fixed: tied and no-result form entries were drawn as losses; the right-hand team's form read newest to oldest; long names cut the second count from the `+h2h` match summary; page-header names were cut before they were shrunk; `+compareteams` "Played" omitted ties and no results; equal ratings in `+compareplayers` favoured one side.
- `+h2h`, `+h2h all`, `+compareplayers`, `+compareteams` and `+ctall` now follow the main tournament's catches setting: no fielding section, and fantasy points leave out catches and drops.
- Squad cards label the high score `HS` so the column no longer shrinks its caption.

Phase 5 resolved the three points Phase 4 left open (below).

### Verification

- 447 tests passed on Python 3.13 and 3.12. Startup loaded 50 extensions and 328 commands; the registry is identical to the previous release.
- Inspected production renderer output from synthetic data at full size and 414 px wide, including long names, missing colours, and catches off.

## Phase 5: report conventions and remaining image commands

### Conventions

- Team record (`cogs/standings/record.py`): played = W + L + T + NR; win rate = W / (played - NR). A tie is a completed match that was not won, so it stays in the denominator; a no-result has no outcome, so it does not. Stored points tables and history are unchanged.
- Win probability (`predict`, `+qualify`, predictions) keeps its own won/lost inputs. Only the record rows shown on the match preview follow the report convention.
- Batting strike rate: the higher value wins the row in `+compareplayers`, as in `+h2h` and `+compareteams`.
- Catches off (MAIN TOURNAMENT): `+scout`, `+playerform`, `+strengths`, `+similar`, `+awards`, `+xi`, `+cxi` and `+dream` ratings ignore catches and drops and rescale the remaining weights to 100%; fielding cells are hidden. Recorded history is kept.

### Fixed

- Ties and no-results were drawn as losses in points tables, `+streaks` and the match preview.
- The credit pill overlapped the league name in the shared header.
- `+playerform` chart labels ran under the chart caption.
- `+xi` printed rating weights that did not match the formula (40% / 8% instead of 43% / 5%).
- Long team names were cut off on points tables and ball-by-ball cards; the "more pairings" note overlapped a row.
- `+scout` board took one team's colour although it lists every team.

### Image command inventory

| Command | Status |
| --- | --- |
| `+stats`, `+h2h`, `+compareteams`/`+ct`, `+ctall` | Previously completed |
| `+teaminfo`, `+testteaminfo`, `+compareplayers` | Previously completed (Phase 5 changed only the conventions above) |
| `+lb`, `+lbh`, `+testlb`, `+fdstats`, `+testfdstats` | Previously completed |
| `+help`, `+streaks`, `+strengths`, `+similar` | Improved: shared header and the fixes above |
| `+scout`, `+playerform` | Improved |
| `+points` and automated standings images | Improved: tie/no-result colours, long names; supplied template art retained |
| `+winprobability`/`+wp` and automated match preview | Improved |
| `+balltrack` cards, including automated ones | Improved |
| `+awards`/`+topof`, `+xi`, `+cxi`, `+dream` | Improved for catches off; catches-on design retained |
| `+qualify`, `+auction` lot/result/squad/summary cards | Reviewed and retained |
| `+automation` tournament bracket | Reviewed and retained |
| `+testcompareteams`, `+testh2h` | Reviewed and retained |

`+pointsstage` only replies with text. There is no `+insights` command; `cogs/statistics/insights.py` provides `+compareplayers`, `+playerform` and `+scout`.

### Open notes

- `cogs/rendering/insights_image.py` still defines `render_awards`, `render_similar`, `render_strengths`, `render_whatif` and `render_streaks`, which nothing imports.
- Win probability (`cogs/teams/compareteams.py`, `predict`) still weighs recorded fielding when catches are off; left alone as prediction logic.
- `+qualify` pages have spare space when few fixtures remain.

### Verification

- 457 tests passed on Python 3.13 and 3.12. Startup loaded 50 extensions and 328 commands; the registry is identical to the previous release.
- Inspected renderer output from synthetic data at full size, and a sample at 414 px wide.

## Phase 6: functional audit, performance and cleanup

Scope: non-wager cricket management and statistics. Prediction, wagering and financial features were not changed.
The audit followed the command and data paths below; it was targeted, not a line-by-line read of every module.

### Fixed (regression tests in `tests/test_audit_*.py`)

- A points result the table rejected could be reported, and its post edited, as applied.
- Server stats reset left fielding rows behind, so re-importing the same match failed.
- Approving a team could put one captain in two teams; promoting the vice-captain to captain left them in both posts.
- One failing match stopped the match scheduler for good; an unexpected error did the same to website sync.
- `+result` could not select a team whose full name starts another team's name.
- `+autoresult` / `+rebuildresults` previews were cut off before the confirmation.
- The automation worker woke every second while a step was blocked by an unfinished dependency.
- A recorded score could not be corrected after `+rs` removed its linked import.
- `+qualify` simulated recorded ties and no-results as still unplayed.

### Performance and cleanup

- Report background cache reduced from 8 to 3: idle RSS after a 17-renderer pass plus 8 team colours went from about 145 MB to 118 MB; render time unchanged within noise (about 3 s for the pass).
- Blocked automation steps: from one wake-up per second to one per 5 minutes (staff actions still wake it at once).
- Removed: five unused renderers, other never-called helpers, and the unused `openpyxl` dependency (with `et-xmlfile`).
- `+qualify` uses taller cards and two-line results when few fixtures remain.

### Open notes

- `+setteamname`: addressed in the team identity follow-up below.
- `+disbandteam`: addressed in the team identity follow-up below.
- Win probability with catches off: resolved in Phase 7 for the comparison and match preview.
- Unreferenced helpers in the auction modules and `storage_safety._sync_file` were kept (money-adjacent and storage safety code).

### Verification

- Rebased on the reply-style commits (through 7772b2b). 472 tests passed on Python 3.13 and 3.12; startup loaded 50 extensions and 328 commands with an identical registry.
- Re-rendered the report image sets from synthetic data (long names, missing avatars, catches on/off) and inspected them at 414 px wide. Leaderboard and fielding renderers were not re-rendered; their drawing code did not change.

## Phase 7: one look for images, catches off

- Every report now uses one background (`premium_image.backdrop`) and one card style, including `+lb`, `+lbh`, stats designs, team profiles, comparisons, fielding, brackets and points tables.
- `+stats` Design 6: coloured category header bands and rims; rank watermarks drawn like `+lbh`.
- With catches off: removed fielding from `+stats` (graph, menu text, designs 3 and 6, deep stats), comparisons, match previews and import summaries. `+compareteams` and match previews use three cards, and their win chance leaves out fielding.
- `+setdesign 2` no longer needs `cogs/assets/stats_design2_bg.png`; the file is now unused.
- Prediction odds (`cogs/predictions.py`) still count fielding with catches off (wagering left unchanged), so they can differ from the win chance shown on images.

### Verification

- 474 tests passed on Python 3.13 and 3.12; startup loaded 50 extensions and 328 commands with an identical registry.
- Images were rendered from synthetic data and inspected, with catches on and off.


## Team identity follow-up

- `+setteamname` rekeys the registration, group assignments, standings, fixture labels, imported match team labels, recorded scorecards and saved tournament plans in one rollback-journal transaction. Scores, registration IDs, fixture IDs and source IDs are preserved; name-derived legacy score keys are updated. The rename log retains both names. Conflicting destination records or unsafe database modes abort the operation.
- Historical team labels are updated to the new name, but original score audit payloads and already-posted Discord messages are retained. Older name-keyed records cannot distinguish historical reuse of the same team name. Reserve records and draw configuration are outside this migration.
- `+disbandteam` removes the configured exclusive team role from former roster members when Discord permits it; shared, base, default and managed roles are protected. Unrelated roles are not removed. The reply reports failures instead of claiming success.
- Added regression coverage for cross-server isolation, collision rollback, score and fixture preservation, and exclusive/shared role handling. Local SQLite tests and isolated disband checks passed; live Discord verification remains outstanding.

## Phase 7A — report-specific graphics and catches layouts

- Compared the 11-file stash at `67ee81a` against `49760b7`. Recovered the owner-only whitelist guard, pending team approval views, application and join-request checks, and the automatic import failure when fixture ranking totals cannot be saved. Main already covered role cleanup, captain approval and the unused insights renderers. The removed “any whitelisted role” helper stayed removed.
- The stash's broad paused-job resume changes are deferred. Enabling a feature would resume previously stopped jobs across seasons without distinguishing work parked by a mode change. That behavior needs its own review with Phase 7C.
- Restored the original points-table artwork and the premium leaderboard's podium lighting. The compact leaderboard keeps its portrait treatment. Team profiles, comparisons, player stats and fielding reports use report-specific lighting under the approved header.
- TeamInfo's roster preview fits larger squads. The overview uses a centre crest and inset competition rank marks. Squad and history pages rebalance their partial pages.
- Dense comparison rows fit inside their panel. With catches off, the H2H fantasy card separates total fantasy points from batting and bowling points.
- Design 6 gives runs, wickets and catches the strongest typography and keeps rank watermarks clear of the data. Catches-off profiles, graphs, comparisons and match previews display the remaining categories and their totals. Deep Stats clears the previous image when switching views, counts batting innings from recorded participation and counts seven or more wickets in the five-wicket haul total.

## Phase 7A.1 and 7D — graphics and player ratings

- TeamInfo uses the approved role-lit backdrop, softened cards and central crest with the Phase 7A layout and rank marks. Design 6 uses the same internal hierarchy in catches-on and catches-off cards. Compact `+lb` restores the portrait gradient with separate category and requester accents. Premium `+lbh` retains its existing renderer.
- The official [player rating engine](player-ratings.md) uses recorded competition performance. XI and scouting now pull player-level ratings from the same evidence as `+stats`, including matches outside the player's current team. Ratings refresh after imports and fielding updates. Existing fantasy formulas and leaderboard sorting rules remain in place.
- `+playercard` (`+pc`) opens the caller's card or a selected member's card and automatically uses the competition when exactly one is active and configured. The portrait treatment uses the official ratings, registered team colour and crest. The layout has independent two- and three-skill compositions.
