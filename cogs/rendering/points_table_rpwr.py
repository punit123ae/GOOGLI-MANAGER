"""RPWR points-table design: thin wrapper over ``points_table_designs`` (kept for compatibility)."""
from __future__ import annotations

from cogs.rendering import points_table_designs as designs

_D = designs.RPWR
BACKGROUND = _D.background
ROWS_PER_PAGE = designs.ROWS_PER_PAGE
ROW_LINES = _D.row_lines
ROW_CENTRES = _D.row_centres
paginate = designs.paginate


def make_rpwr_table_image(group_name, rows, *, rank_offset=0):
    return designs.render(_D, group_name, rows, rank_offset=rank_offset)
