"""Guild-scoped reserve database paths. The legacy file is never opened by live cogs."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def reserve_db_path(guild_id: int, root: Path = ROOT) -> Path:
    if isinstance(guild_id, bool) or not isinstance(guild_id, int) or not 0 < guild_id < 2**64:
        raise ValueError("A valid Discord guild ID is required for reserve storage")
    path = Path(root).resolve() / f"reserve_matches_{guild_id}.db"
    if path.is_symlink():
        raise ValueError("Reserve database cannot be a symlink")
    return path


def legacy_reserve_path(root: Path = ROOT) -> Path:
    return Path(root).resolve() / "reserve_matches.db"
