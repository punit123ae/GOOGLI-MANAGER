# Googli Manager bot images

Use the approved `+teaminfo` overview header on new bot images. Keep the official logo from `website/site/logo.png`, the **GOOGLI MANAGER** wordmark, the short view label after the vertical separator, and the thin rule across the content area. On a 1600 px canvas the lockup begins at x48 and its bottom rule is at y55. Use `premium_image.header()` to call the same team-profile header and scale its proportions for wider canvases.

Put the recorded competition label on the right. Include a season only when the data supplies one, and show the context once. Put the player, team, or selected statistic in the body title.

The header, background and card are shared across commands. Draw every image on `premium_image.backdrop(size, accent, secondary)`: the dark navy page with soft light in the accent colour, or one colour on each side for two teams. Build cards with `premium_image.surface()` (or `tile()` for a category card) and do not add a per-command gradient, grain or card style. Match the header rule and title accents to the background. For two-team reports, carry each side's colour through its end of the rule.

Use the registered Discord team role colour for a single-team background and place both role colours on their respective sides in comparisons. Lift very dark colours for text and portrait rims. Keep bright colours below the text contrast ceiling. When team colours match, use the same hue on both sides and vary the accent brightness. Use slate for missing team identity and keep the established batting, bowling, fielding and fantasy colours for competition-wide graphics and statistical values.

Use broad lighting, fine borders, soft shadows and open groups of supporting values. Use recorded ranks for watermarks and keep them subdued beneath the primary statistic. The shared header remains the approved `+teaminfo` lockup.

Use `premium_image.avatar()` for player portraits. It handles circular cropping, antialiasing, one role-coloured rim, a soft shadow and an initial fallback. Keep team names below usernames. Fetch crests only for graphics that display a standalone team identity, such as team profiles and team leaderboards.

Use `cogs.rendering.report_frame` for new informational reports. Its header takes the recorded context and leaves the body at native resolution. Reuse its surfaces when they fit the report, group supporting values in open rows, and reserve a colour accent for the values readers compare. Give charts clear units and a readable empty state when recordings are missing.

Inspect new images at full size and Discord mobile width. Include long names, missing assets or stats, and partial pages when applicable. The `+lb` portrait keeps its own layout and lockup on the shared background and cards. The premium landscape leaderboard is available through `+lbh`, `+premiumlb` and `+testlb`.

## Report conventions

- Put the shared header on informational cards with `report_frame.framed`; do not repeat the server name inside the body footer. Points tables keep their supplied lines and lettering over the shared background (`points_table_designs.on_shared_background`).
- Form marks: W green, L red, T gold, NR muted. Never treat "not W" as a loss.
- Team record figures come from `cogs.standings.record.team_record`.
- With catches off, remove fielding cells, rows, legends, captions and menu text, then reflow; do not show zeros. Fantasy points on those reports leave out catches and drops.
