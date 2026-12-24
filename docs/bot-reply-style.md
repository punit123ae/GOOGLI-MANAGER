# Discord response style

Use clear, natural, task-specific wording. A short reply is better than a decorative template when it conveys everything the member needs.

- Confirm successful changes plainly. Use **bold** for key values and outcomes; use an underlined heading for a multi-line panel only when it improves scanning.
- Put command examples, IDs, argument placeholders, and exact inputs in inline code. Prefer the server's real command prefix in examples where the command context makes it available.
- Explain errors with the problem and a usable next step. Avoid generic "command failed" replies when a precise reason is available.
- For private interaction refusals, explain whose menu it is and how the member can open their own. Preserve ephemeral visibility, ownership checks, permissions, and interaction acknowledgement behavior.
- Keep labels and status language consistent, but tailor the words to the action. Avoid excessive emojis, repeated headings, and filler.
- Do not expose raw exception messages or sensitive details in new public replies.
- Use copy-only changes for response polish. Do not change scoring, storage, permissions, command registration, or workflow logic as part of a wording edit. Record newly encountered bugs separately if the task is copy-only.

Review replies with missing inputs, invalid names, denied permissions, expired interactions, and successful actions.

- Keep routine success confirmations to one or two lines. Put detailed behavior in command help; include a longer note only for destructive actions, significant side effects or actionable warnings. For example, `setteamrole` confirms the team, assigned role and copyable role ID without repeating the automatic role rules.
- Use `cogs.shared.prefix_store.prefix_for` for command hints in replies and interaction callbacks. Use the configured prefix, not the invocation prefix (which may be a bot mention).
- Log unexpected exceptions privately; user-facing messages should describe the failure and next step. Retain specific, safe validation explanations.
