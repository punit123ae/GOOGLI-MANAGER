# Result publication identity

New manual and automatic results are registered by the Discord scorecard message ID in each server. This prevents the same source from being published twice while allowing different scorecards to reuse a match number. Uncertain sends are reconciled by a scorecard ID marker in the result message before retrying. If history cannot be verified, delivery stays unresolved rather than blindly posting.

The old auto_posted table is kept intact. Its number-only rows cannot be reliably mapped to scorecards or seasons. The automatic command flags candidates with legacy match numbers for explicit review in its confirmation preview. An owner must verify the linked scorecards are new matches before confirming. Confirmed source IDs and confirmed numbers for the same schedule remain excluded unless the existing force option is used. Oversized legacy previews are refused rather than hiding candidates. No number-only row is deleted or assigned automatically. Historical manual posts that never had a persistent registry are not guessed.

Rebuild refuses conflicting same-number posts before any change and copies results before deleting original posts. Review partial new copies if Discord fails mid-rebuild. Use separate result channels or stage-specific schedules when the same displayed number is reused.
