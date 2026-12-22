# Bot architecture

The original layout placed the loaded extensions, scoring helpers, storage tools, renderers and most images directly under `cogs/`. The entry point remains `bot.py`. Its explicit list of Discord extensions preserves registration order and aborts startup when an extension fails.

```text
bot.py
cogs/
  admin/         Permissions, moderation, command help, DMs, prefix and chat
  assets/        Bundled artwork and fonts
  automation/    Match automation, locking and legacy automation steps
  integrations/ Website data export and synchronization
  matches/       Scheduling, scorecards, match identity and recorded results
  rendering/     Image layouts and shared visual components
  shared/        Cross-feature paths, branding, delivery and runtime helpers
  standings/     Points tables, ranking, score entry and result scoping
  statistics/    Player statistics, leaderboards, ball tracking and analysis
  storage/       Backup, restore and reserve migration
  teams/         Registration, membership, squads, XI and cricket drafts
  tournaments/   Tournament plans, groups, publication and competition settings
tests/
website/
```

The root compatibility imports expose the small set of names required by the existing stock and wagering extensions. Those extensions keep their original module paths. New code should import the owning package directly.

`standings/points_table.py` replaces the filename with a space. The former `teams1`, `teams2` and `teams3` modules are grouped as `teams/registration.py`, `teams/administration.py` and `teams/membership.py`. These moves preserve the registration class and its persistent component IDs.

`cogs.shared.paths` defines the stable project, cog and asset roots. Keep runtime SQLite filenames and root discovery compatible with existing installations. The results configuration retains the archive key `cogs/results_config.json`. Backgrounds and font licenses live with their assets under `cogs/assets/`.

Capture a registry snapshot against a temporary offline database before changing architecture. Compare prefix commands, aliases, owning cogs, argument names, slash signatures and persistent components. Run the full regression suite and startup smoke. For image changes, also render sample data through the production renderers and inspect the images at full resolution and 414 px wide.
