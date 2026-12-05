"""Try the primary path and ordered backups through the same admission rule."""
from __future__ import annotations

from collections.abc import Iterator

from paph.simulation.types import Link


def candidate_links(primary: Link, alternatives: tuple[Link, ...]) -> Iterator[Link]:
    """Remove repeated proposals without changing the selector's ranking."""
    yield primary
    seen = {primary}
    for link in alternatives:
        if link not in seen:
            seen.add(link)
            yield link
