# Googli Manager bot images

Use the approved `+teaminfo` overview header on new bot images. Keep the official logo from `website/site/logo.png`, the **GOOGLI MANAGER** wordmark, the short view label after the vertical separator, and the thin rule across the content area. On a 1600 px canvas the lockup begins at x48 and its bottom rule is at y55. Use `premium_image.header()` to call the same team-profile header and scale its proportions for wider canvases.

Put the recorded competition label on the right. Include a season only when the data supplies one, and show the context once. Put the player, team, or selected statistic in the body title.

The header is shared across commands. Each report keeps the background that suits its content. The premium leaderboard uses its dark category-lit gradient, head-to-head and match comparisons use their split role-colour canvas, and player profiles can use single-team lighting. Match the header rule and title accents to the background. For two-team reports, carry each side's colour through its end of the rule.

Use the registered Discord team role colour for a single-team background and place both role colours on their respective sides in comparisons. Lift very dark colours for text and portrait rims. Keep bright colours below the text contrast ceiling. When team colours match, use the same hue on both sides and vary the accent brightness. Use slate for missing team identity and keep the established batting, bowling, fielding and fantasy colours for competition-wide graphics and statistical values.

Use broad lighting, fine borders, soft shadows and open groups of supporting values. Use recorded ranks for watermarks and keep them subdued beneath the primary statistic. The shared header remains the approved `+teaminfo` lockup.

Use `premium_image.avatar()` for player portraits. It handles circular cropping, antialiasing, one role-coloured rim, a soft shadow and an initial fallback. Keep team names below usernames. Fetch crests only for graphics that display a standalone team identity, such as team profiles and team leaderboards.

Use `cogs.rendering.report_frame` for new informational reports. Its header takes the recorded context and leaves the body at native resolution. Reuse its surfaces when they fit the report, group supporting values in open rows, and reserve a colour accent for the values readers compare. Give charts clear units and a readable empty state when recordings are missing.

Inspect new images at full size and Discord mobile width. Include long names, missing assets or stats, and partial pages when applicable. The legacy `+lb` portrait uses its original lockup. The premium landscape leaderboard is available through `+lbh`, `+premiumlb` and `+testlb`.

## Report conventions

- Put the shared header on informational cards with `report_frame.framed`; do not repeat the server name inside the body footer. Points tables keep their supplied template art.
- Form marks: W green, L red, T gold, NR muted. Never treat "not W" as a loss.
- Team record figures come from `cogs.standings.record.team_record`.
- With catches off, remove fielding cells and reflow; do not show zeros.
