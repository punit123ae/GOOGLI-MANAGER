# Tournament automation

Everything is **off until staff opt in**, per server. Existing commands (`+result`, `+addresult`, `+as`, `+setresult`,
`+syncfielding` ...) work exactly as before; the automation listens to them and to game messages.

## Switching it on
`+automation` opens a dashboard (dropdown + buttons). Each feature is **Disabled**, **Approval** (the bot prepares the
step, staff press Approve) or **Automatic** (runs when its checks pass):
results · statistics import · fielding sync · points table · leaderboards · predictions · qualification · match reports · announcements.

Other commands (staff = Manage Server, bot owner, or a role whitelisted for `automation`):
`+automation sync` · `matches [status]` · `log <no> [stage]` · `retry|approve|skip <no> [stage]` ·
`result <no> <winning team>` · `status <no> upcoming|reserved|live|postponed|cancelled` ·
`competition <name>` · `catchhours <0-24>` · `channel log|report|announce|predict #channel`.

## What happens
1. **Schedule**: after `+generateschedule` (and at start-up / `+automation sync`) every fixture and reserved match is
   registered with a stable internal id. Numbers come from the same blocks `+schedule` uses. Re-running never duplicates.
   Statuses: upcoming, reserved, live, completed, postponed, cancelled.
2. **Result verified** (staff command already used, `+automation result`, or a detected scorecard): one pipeline starts:
   result post → points table → statistics import → fielding → leaderboards → prediction scoring → qualification → match report.
3. **Predictions**: an entry is created for each scheduled match whose teams are registered, closed when the match goes
   live or completes, and scored (winner plus top performers from the imported stats) when the result is verified.
4. **Corrections** (`+editresult`, `+syncresult`, ...): the registry notices the new winner, bumps the result version and
   re-runs the dependent steps once. The points table is corrected, not double counted; the original result post is kept.
5. **Log**: one message per match in the log channel shows each step (✓ done, – skipped, ✗ failed with the reason,
   ⏳ waiting, ✋ needs approval) with Approve / Reject / Retry buttons. Retry only re-runs steps that did not succeed.

## Safety rules
* Jobs live in `automation.db` (included in `+backupdata`). A restart resumes interrupted jobs.
* One job per (match, step, result version): duplicate events cannot repeat work.
* Never guesses: unclear match identity, unknown competition or an unconfigured competition for stats → **staff confirmation**.
* Competition: a match keeps the competition it was registered with, or the one staff chose in `+as`. Main Tournament,
  The Last Gate and custom competitions never share statistics.
* Statistics from a live-tracked stadium are not added to fielding a second time.
* The points table is only written for the active points stage (`+pointsstage`); a mismatch fails with instructions.
* Servers are independent: every table is keyed by server id.

## Limits (be aware)
* Scorecard detection uses the existing OCR.space key; it needs `OCR_SPACE_API_KEY` and is only as reliable as that OCR.
* Automatic statistics import needs the raw-stats message to be posted by the Hand Cricket bot or by staff in the
  stadium channel (or imported with `+as`, which links it automatically). Catch points are only included when
  `+automation catchhours` is above 0.
* Reserved matches are separate fixtures with their own numbers, they are not linked to a regular fixture.
* The slash-command scheduler (`/match_schedule`) is a separate system and is not connected.
* Qualification, leaderboards, H2H and previews are computed live from the data, so they update by themselves once
  results and statistics exist; the steps recalculate and report rather than store anything new.
* Corrections do not post a second result message.
