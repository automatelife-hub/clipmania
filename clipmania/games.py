"""The "only these games" rule shared by the live watchers and the most-watched search.

The games come from ``[games] only`` in clipmania.toml. A stream counts when one of the
names appears in it, case ignored. Twitch and Kick name the game in the stream's category.
YouTube's category is a generic one such as "Gaming", so on YouTube the title decides.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

_TITLE_HOSTS = ("youtube.com", "youtu.be")


def _goes_by_title(url: str) -> bool:
    host = urlsplit(url if "://" in url else f"https://{url}").netloc.casefold()
    return any(host == h or host.endswith("." + h) for h in _TITLE_HOSTS)


def plays_game(games: Sequence[str], url: str, category: str | None, title: str | None) -> bool:
    """True when no games are set, or when the stream at ``url`` is in one of ``games``."""
    names = [g.strip().casefold() for g in games if g and g.strip()]
    if not names:
        return True
    text = (title if _goes_by_title(url) else category) or ""
    text = text.casefold()
    return any(name in text for name in names)
