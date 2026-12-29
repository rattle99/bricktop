"""Scope: whose clusters, warehouses and runs are shown.

Imports nothing from the widgets or Textual, so non-UI code can use it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterRow, RunRow, WarehouseRow

# In the order the scope key cycles through them.
SCOPES = ("mine", "tagged", "everyone")


@dataclass(frozen=True)
class Scope:
    """One of SCOPES, with the user and the tag settings it is judged by.

    Tagged stands for work something else launched on the user's behalf: its
    name starts with tag_prefix, or tag_user created it.
    """

    name: str
    me: str
    tag_prefix: str
    tag_user: str

    def matches_run(self, row: RunRow) -> bool:
        return self._matches(row.run_name, row.creator)

    def matches_cluster(self, row: ClusterRow | WarehouseRow) -> bool:
        """Whether the scope has the cluster or warehouse, by name and creator."""
        return self._matches(row.name, row.creator)

    def _matches(self, name: str, creator: str) -> bool:
        if self.name == "everyone":
            return True
        if self.name == "tagged":
            by_prefix = bool(self.tag_prefix) and name.startswith(self.tag_prefix)
            by_user = bool(self.tag_user) and creator == self.tag_user
            return by_prefix or by_user
        return creator == self.me


def next_scope(current: str, tagged_available: bool) -> str:
    """The scope after current in SCOPES, wrapping round to the first.

    Tagged is left out unless tagged_available, which is for the caller to
    say: it holds when a tag prefix or a tag user is set.
    """
    names = [name for name in SCOPES if name != "tagged" or tagged_available]
    index = names.index(current) if current in names else -1
    return names[(index + 1) % len(names)]
