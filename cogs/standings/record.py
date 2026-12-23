"""One definition of a team's match record, shared by every statistical report.

    played     every match on the points table: wins + losses + ties + no results
    decided    played minus no results (a tie is a completed match, so it stays in)
    win rate   wins / decided, so a tie counts as a match that was not won

A no result says nothing about either side, so it never moves the win rate. Predictions use their
own won/lost figure (CompareTeams._record) and are deliberately not routed through here.
"""
from typing import NamedTuple


class TeamRecord(NamedTuple):
    played: int
    won: int
    lost: int
    tied: int
    no_results: int

    @property
    def decided(self):
        return self.played - self.no_results

    @property
    def win_rate(self):
        """Percentage 0-100, or None before any match with a result."""
        return self.won / self.decided * 100 if self.decided else None


def team_record(standing):
    """TeamRecord from a points-table standing ({"won", "lost", "tied", "no_results"}); None -> all zero."""
    s = standing or {}
    won, lost, tied, nr = (int(s.get(k, 0) or 0) for k in ("won", "lost", "tied", "no_results"))
    return TeamRecord(won + lost + tied + nr, won, lost, tied, nr)
