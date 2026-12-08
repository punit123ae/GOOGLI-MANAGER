# Guild branding and competitions

Before updating, stop the bot and take a complete off-host backup of the existing SQLite databases and brand_names.json. The new catalog and default tables are additive in bot.db (the existing shared bot database). No existing stats_imports.competition value is rewritten. Historical Main Tournament and THE LAST GATE remain the original data keys. Existing competition keys are discovered only from records with the current guild ID, including explicitly configured catch channels. No historical ownership is inferred from the brand name.

Set +brandname Premier Cricket League; reset with +brandname reset. The default is the Discord guild name. Classic templates are copied and their fixed branding regions are replaced for other brands. Original artwork is retained for the Kashmir Titans display name. The legacy artwork selection is only a visual choice, not a guild ownership test. Previously sent images are not edited. Points caches regenerate with the current brand and exact stage key.

Commands:
- +competition create Summer Cup
- +competition list
- +competition info Summer Cup
- +competition rename Summer Cup | Winter Cup
- +competition default Winter Cup
- +competition archive Winter Cup | confirm (also delete; never erases statistics)
- +competition restore Winter Cup
- Reply to raw stats with +as Winter Cup or +as and select a category.
- +stats @player | Winter Cup
- +lb Winter Cup, +testlb Winter Cup
- +fantasylb Winter Cup 2, +fantasynew @player | Winter Cup
- +setcatchcompetition #channel Winter Cup
- +setnoteamrole @Participants

Menus show at most 25 options, including the selected category. For additional competitions use the typed command forms above. Custom competitions use the existing main metric thresholds and the match-scoped catch totals, as Last Gate does; existing Main and Last Gate scoring is unchanged. Main-only team analytics remain main-only; the competition registry does not merge or reassign their data. Archive protects stored data, rather than deleting it; already sent Discord messages cannot be revoked automatically. Older commands cannot interpret new custom keys after a code rollback, so back up before and after deploying and do not roll back by deleting the new tables or their stats rows.

Production testing: check actual import reports, per-guild permissions, old interactions, long labels, rendered images and role configuration in a test guild first. The offline suite does not prove all live paths.
