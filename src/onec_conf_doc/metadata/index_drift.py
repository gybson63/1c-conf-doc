"""Detect when XML export files are newer than the SQLite index."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path


def parse_indexed_at(indexed_at: str) -> datetime | None:
    """Parse ``configurations.indexed_at`` into an aware UTC datetime."""
    text = indexed_at.strip()
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def file_newer_than_index(path: Path, indexed_at: str) -> bool:
    """True when ``path`` exists and its mtime is later than ``indexed_at``."""
    indexed = parse_indexed_at(indexed_at)
    if indexed is None:
        return False
    try:
        if not path.is_file():
            return False
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return False
    return mtime > indexed


def export_newer_than_index(indexed_at: str, *paths: Path | str) -> bool:
    """True when any given export file is newer than the last index run."""
    for raw in paths:
        if not raw:
            continue
        if file_newer_than_index(Path(raw), indexed_at):
            return True
    return False
