# Guided cricket tournament manager

Use `+auto` (or `+automation`) and click **Setup**. Staff with Manage Server permission, the server owner, bot owners, or authorized command-specific whitelists can use the dashboard; existing bot restrictions still apply.

The wizard asks for a name and registered teams, then adds stages one at a time. Give each stage a competition name; choose entrants from all selected teams, a subset, or a previous stage's qualifiers/eliminated teams. Choose round-robin groups (one or two meetings per pair, top N per group) or single elimination, with optional calendar dates. The preview includes the tournament structure PNG and a fixture/assignment text file. Nothing is persisted until CONFIRM. Groups are balanced in seed order; preliminary knockout byes go to the highest seeds. Dependent stages are only generated once their source entrants are known.

Dashboard buttons: Setup, Schedule, Standings, Structure, Record result, Correct result, Resolve tie, Refresh. Standings award 2 points per win and 0 per loss; tied qualifying seeds must be manually ranked using official tournament rules. Corrections are blocked once dependent rounds/stages have been generated, to avoid corrupting the schedule.

This sports-only planner replaces the loaded legacy Automation extension. The old automation code and databases remain on disk for historical recovery, but the old worker no longer loads. New tournament state uses tournament_planner.db, separate from existing groups, statistics, and points databases. This means historical schedules, stats, and old points are not migrated or synchronized into the new manager. The new dashboard handles only tournament scheduling, standings, qualification, and official results. Existing independent commands remain available for old records.

Limitations: 64 teams, 16 stages, 5,000 fixtures. Individual group assignment is seeded/balanced rather than arbitrary; optional dated rounds are not time-of-day bookings. Draws, walkovers, custom points rules and automatic scorecard imports are not handled by this planner. Live Discord interaction needs verification on a test server.

Targeted tests: `python -m unittest discover -s tests -p 'test_tournament_planner*.py' -v`.
