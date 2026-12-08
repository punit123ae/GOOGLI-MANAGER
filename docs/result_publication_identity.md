# Result publication identity

New manual and automatic results are registered by the Discord scorecard message ID in each server. This prevents the same source from being published twice while allowing different scorecards to reuse a match number. Uncertain sends are reconciled by a scorecard ID marker in the result message before retrying. If history cannot be verified, delivery stays unresolved rather than blindly posting.

The old auto_posted table is kept intact. Its number-only rows cannot be reliably mapped to scorecards or seasons. The automatic command continues to skip these numbers by default. An owner may use the existing force option only after reviewing the relevant scorecards and existing posts. Historical manual posts that never had a persistent registry are not guessed.

Rebuild refuses conflicting same-number posts before any change and copies results before deleting original posts. Review partial new copies if Discord fails mid-rebuild. Use separate result channels or stage-specific schedules when the same displayed number is reused.
