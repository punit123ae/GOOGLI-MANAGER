"""Stable locations shared by cogs regardless of their package depth."""

from pathlib import Path

COGS_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = COGS_DIR.parent
ASSETS_DIR = COGS_DIR / "assets"
