# Tournament automation — simple dashboard

Use **one command**: `+automation` (or the short alias `+auto`). The bot also
accepts each server's configured prefix.

## Quick start

1. Run `+automation` in your server (staff permission required).
2. Pick a feature in the dropdown and choose **Disabled**, **Approval**, or **Automatic**.
3. Press **Matches** to select a scheduled match from a dropdown, then:
   - Pick **Team A wins** or **Team B wins** and confirm the winner.
   - Change its status (upcoming, reserved, live, postponed, cancelled).
   - View the **Log**, or press **Approve**, **Retry**, or **Skip** for its queued steps.
   - Use Previous/Next if there are more than 25 matches.
4. Press **Settings** to select the competition, report/log/announcement/prediction channels,
   and the catch-scan window (0–24 hours).
5. Press **Sync** whenever you have changed the generated schedule or need to link
   already published results. Opening Matches also syncs the schedule first.

The main dashboard stays available for five minutes. Matches and Settings open
private controls that only the staff member who opened them can operate.
Picking a winning team requires a separate confirmation so accidental clicks do
not record or correct an official result.

## Automation features

Each feature can be set independently, per server:

| Feature | What it does |
| --- | --- |
| Results | Publish verified match results |
| Statistics import | Import runs, wickets and fantasy statistics |
| Fielding | Sync catches without duplicating live-tracked data |
| Points table | Record results for the active stage |
| Leaderboards | Refresh rankings derived from saved stats |
| Predictions | Open/close entries and score predictions |
| Qualification | Recalculate qualification information |
| Match reports | Post a summary with available top performers |
| Announcements | Announce live, postponed, cancelled and resumed matches |

**Disabled** skips the feature. **Approval** queues a step for staff.
**Automatic** runs it when its safety checks pass. Changing a setting does not
reopen work that was already skipped in the past; new events use the new setting.

## What happens

1. Generated fixtures and reserved matches are registered with stable IDs.
   Repeating Sync does not create duplicates.
2. Results can be verified by a staff member or detected from a scorecard
   (when OCR is configured). Unknown or ambiguous matches are not guessed.
3. The pipeline handles result publishing, points, stats, fielding, leaderboards,
   prediction scoring, qualification and reports, respecting dependencies.
4. Corrections create new job revisions. They do not publish a second result post.
5. Progress and failed steps appear in the per-match Log.

## Important limits

- Scorecard detection requires `OCR_SPACE_API_KEY` and is only as reliable
  as the OCR; use Approval mode initially if scorecards are inconsistent.
- Raw-stats auto-import requires the game bot or staff to post statistics in
  the stadium channel (or a linked manual `+as` import).
- The active points-table stage must match the match stage.
- `/match_schedule` is a separate scheduler, not connected to these fixtures.
- Matches and statistics are isolated by server and competition.
- The queue lives in `automation.db`, which is included in backups.
  Interrupted jobs resume when the bot restarts.

## Advanced fallback commands

Existing commands are still supported so old workflows and scripts do not break.
You normally do **not** need to type them:

`+automation sync`, `matches`, `log`, `result`, `status`,
`approve`, `retry`, `skip`, `competition`, `catchhours`,
and `channel`.

All of the above are nested under `+automation` and hidden from regular
help listings; the one-dashboard approach is recommended. Other established
commands such as `+result`, `+as`, `+setresult`, and `+syncfielding`
are unaffected.
