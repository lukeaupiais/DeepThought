"""The facts this tool reads and the graph elements it emits."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Fact:
    """One fact as read from source: where it is and what it names."""

    file: str
    line: int
    name: str
