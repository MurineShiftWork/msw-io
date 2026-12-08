"""Read a v2 config tree as a v3 document, with a migration map and an alias table.

Used by the migration and its equivalence check, and by readers of v2 session
files (the alias table read backwards). Nothing here writes a config.
"""

from murineshiftwork.config.v2.aliases import (
    CONVERSIONS,
    Alias,
    AliasTable,
    Translation,
)
from murineshiftwork.config.v2.reader import Issue, V2Reading, read_v2_tree

__all__ = [
    "CONVERSIONS",
    "Alias",
    "AliasTable",
    "Issue",
    "Translation",
    "V2Reading",
    "read_v2_tree",
]
