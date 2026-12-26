# Googli Manager player ratings

The official ratings come from `cogs.statistics.player_ratings.rate_player`. Ratings are whole points on a 0–100 scale. An em dash means the record lacks evidence for that skill. Fantasy points, historical achievements and leaderboard ranking rules keep their existing formulas. The comparative form and fantasy indices describe context and do not enter the official overall rating.

## Skill calculation

The anchors below use Hand Cricket scoring units. They set a stable scale across competitions and keep rare extremes from running away with the rating. Metric scores interpolate linearly between anchor points and stop at the endpoints. These are calibration choices, based on recorded match-stat shapes and the bot's existing emphasis on output and efficiency.

| Skill | Metric | Weight | Input → score |
| --- | --- | ---: | --- |
| Batting | Runs per innings | 60% | 0→0, 20→44, 45→76, 75→100 |
| Batting | Runs per 100 balls | 25% | 0→0, 110→35, 185→67, 280→100 |
| Batting | Innings reaching 20 | 15% | Proportion × 100 |
| Bowling | Wickets per 12 balls | 55% | 0→0, 0.5→36, 1.1→66, 2→100 |
| Bowling | Runs conceded per six balls | 30% | 7→100, 14→68, 20→35, 30→0 |
| Bowling | Spells taking a wicket | 15% | Proportion × 100 |
| Fielding | Recorded catch conversion | 100% | 0%→0, 60%→50, 80%→76, 100%→100 |

Batting counts rows with balls faced or runs scored. When runs exist without ball records, the rate component uses the output score. Bowling requires recorded balls. Fielding requires at least one recorded catch or drop. It measures conversion from caught and dropped outcomes. Missing catch opportunities carry no fielding rating.

Each skill shrinks toward 45 by taking a weighted average of the calculated score and a prior. The prior carries five units for batting and bowling and eight for fielding. Batting evidence is the smaller of innings and balls faced divided by 12, with one ball credited per recorded innings if ball counts are missing. Bowling evidence is the smaller of spells and balls divided by 12. Fielding evidence is catches plus drops. One full exceptional batting or bowling performance therefore scores at most 54 in that skill. Players with many opportunities can move substantially above or below the prior.

## Overall and specialization

The strongest batting or bowling skill leads. When both exist, the secondary skill contributes up to 24%. Its share scales with the smaller skill sample, reaching the full share at five effective innings or spells. A batter or bowler with a single primary skill gets that skill as the base. With recorded fielding there is a final blend of 85% base and 15% fielding. When catches are off or their outcomes are unavailable, the batting and bowling base receives the full weight. A player with fielding outcomes alone can have a fielding-based overall rating.

All-rounders need two effective units in both disciplines and skill scores within 16 points. Otherwise the stronger discipline gives the specialization. A player with no recorded opportunity in any enabled skill has no overall rating. Rounding happens once after the calculation.

## Scope and consumers

`+stats` and its legacy image renderers, `+playercard` / `+pc`, `+compareplayers`, `+scout`, player `+strengths`, `+awards` Rising Star, `+xi`, `+cxi`, `+dream` and the website export use the same calculation. XI-derived commands currently use Main Tournament. Selected-competition commands use the chosen guild and competition. Main uses recorded live catches and drops. Other competitions use the sum of that competition's imported fielding rows. TeamInfo displays raw statistics and competition ranks, so its leader watermarks continue to represent competition placement. `+strengths` retains its league percentile grades alongside the official skill values. `+similar` uses the official specialization and keeps its similarity score.

The scale is deterministic and does not depend on how other players performed. The tests cover rating ordering and small samples with recorded-style fixtures. The anchors are documented to make later calibration against broader anonymized match evidence possible.
