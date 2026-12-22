# Googli Manager bot images

Use the approved `+teaminfo` overview header on new bot images. Keep the official logo from `website/site/logo.png`, the **GOOGLI MANAGER** wordmark, the short view label after the vertical separator, and the thin rule across the content area. On a 1600 px canvas the lockup begins at x48 and its bottom rule is at y55. Use `premium_image.header()` to call the same team-profile header and scale its proportions for wider canvases.

Put the recorded competition label on the right. Include a season only when the data supplies one, and show the context once. Put the player, team, or selected statistic in the body title.

Use category accents consistently across the background, scores, chart details, and light-facing edges. Preserve the dark neutral surface, subtle edge highlights, soft shadows, and enough contrast for supporting text. Keep team names below usernames and use recorded ranks for watermarks, with enough separation from the primary score.

Use `cogs.rendering.report_frame` for new informational reports. Its header takes the recorded context and leaves the body at native resolution. Use its shared surfaces for sections, group supporting values in open rows, and reserve a colour accent for the values readers compare. Give charts clear units and a readable empty state when recordings are missing.

Inspect new images at full size and Discord mobile width. Include long names, missing assets or stats, and partial pages when applicable. The legacy `+lb` portrait uses its original lockup. The premium landscape leaderboard is available through `+lbh`, `+premiumlb` and `+testlb`.
