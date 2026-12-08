"""Who may put a message into the inbox, and when the listener refuses to run.

The listener turns channel messages into inbox files that a Claude Code
session reads. Anyone who can post in the channel would otherwise be
writing into that session's context, so the checks live here in code,
not as advice in the skill:

- only authors listed in ``DISCORD_ALLOWED_AUTHOR_IDS`` are recorded;
- bot messages (including the listener's own posts) are never recorded;
- the listener will not start while the project's Claude settings put
  sessions in ``bypassPermissions`` mode, because then an inbox message
  could run shell commands with no one asked.

Kept free of the ``discord`` import so it can be tested without it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

ALLOWED_AUTHORS_KEY = "DISCORD_ALLOWED_AUTHOR_IDS"

# Settings files a session started in the project reads (user-level
# ~/.claude/settings.json is outside the project and not checked here).
PROJECT_SETTINGS = (
    Path(".claude") / "settings.json",
    Path(".claude") / "settings.local.json",
)


def parse_author_ids(raw: str | None) -> frozenset[str]:
    """``"123, 456"`` → ``{"123", "456"}``. Non-numeric pieces are ignored."""
    if not raw:
        return frozenset()
    return frozenset(p.strip() for p in raw.split(",") if p.strip().isdigit())


def should_record(
    author_id: str,
    is_bot: bool,
    allowed: frozenset[str],
    self_id: str | None = None,
) -> bool:
    """True only for a non-bot author on the allow list."""
    if is_bot:
        return False
    if self_id is not None and author_id == self_id:
        return False
    return author_id in allowed


def bypass_settings(project_root: Path, extra: Iterable[Path] = ()) -> list[Path]:
    """Project settings files that turn on ``bypassPermissions``.

    A file that cannot be parsed is reported too: Claude Code would skip
    it, but we cannot tell what it meant to set.
    """
    found: list[Path] = []
    for rel in (*PROJECT_SETTINGS, *extra):
        path = project_root / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found.append(path)
            continue
        perms = data.get("permissions") if isinstance(data, dict) else None
        if isinstance(perms, dict) and perms.get("defaultMode") == "bypassPermissions":
            found.append(path)
    return found
