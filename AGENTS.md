# Googli Manager

- Use the explicit extension list in `bot.py`. Keep the load order, fail-fast startup, permission checks and persistent component IDs stable across moves.
- Put Discord commands in their feature package under `cogs/`. Keep competition settings and tournament rules in `tournaments`, standings math in `standings`, and image renderers in `rendering`.
- Share rendering primitives and the approved team profile header. Use [the image design guide](docs/bot-image-design.md). Keep renderers independent of Discord state and scoring calculations.
- Use `cogs.shared.paths` for paths anchored to the project. Preserve the existing database filenames, working-directory fallbacks, backup keys and asset bytes during moves.
- Merge modules that own the same responsibility. Separate storage, scoring and drawing when it clarifies their contracts. A file's length alone is insufficient grounds for splitting it.
- For architecture changes, compare `python tests/smoke_startup.py --registry <file>` before and after. Run `python -m unittest discover -s tests -v` and startup smoke. Review affected images with real renderer payloads at native resolution and Discord mobile width, including long labels and missing data.

- Follow [the Discord response style guide](docs/bot-reply-style.md) for public and ephemeral replies; keep command examples copyable and preserve behavior during copy-only edits.

See [Bot architecture](docs/bot-architecture.md) for ownership and path details.
