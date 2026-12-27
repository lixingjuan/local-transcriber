"""Discover listening materials in the iCloud Drive folder tree."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path


MEDIA_EXTENSIONS = {
    ".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".aiff",
    ".mp4", ".mov", ".mkv", ".webm", ".avi",
}


def recording_files(directory: Path, names: list[str]) -> tuple[Path, list[Path]] | None:
    audio = [directory / name for name in sorted(names)
             if not name.startswith(".") and Path(name).suffix.lower() in MEDIA_EXTENSIONS]
    if not audio:
        return None
    if "transcript.json" in names:
        return directory / "transcript.json", audio
    results = [name for name in names if not name.startswith(".") and name.endswith(".json")
               and not name.endswith(".dialogue.json")]
    if len(results) == 1:
        return directory / results[0], audio
    return None


def cloud_tree(root: Path, grouped: Path) -> Iterator[tuple[Path, tuple[Path, list[Path]] | None]]:
    """Yield categories and recording packages, without traversing package contents."""
    for path, directories, names in os.walk(grouped):
        directory = Path(path)
        directories[:] = [name for name in directories if not name.startswith(".")]
        package = recording_files(directory, names) if directory != grouped else None
        if package is not None:
            directories.clear()
        yield directory, package

    # Older recordings were stored directly in the iCloud root.
    _, legacy_dirs, _ = next(os.walk(root), (root, [], []))
    for name in legacy_dirs:
        directory = root / name
        if directory == grouped or name.startswith(".") or directory.is_symlink():
            continue
        _, _, names = next(os.walk(directory), (directory, [], []))
        if package := recording_files(directory, names):
            yield directory, package


def cloud_package_dirs(root: Path, grouped: Path, name: str) -> Iterator[Path]:
    """Find a package by its immediate directory name, including Finder moves."""
    direct = (grouped / name, root / name)
    yield from direct
    for directory, package in cloud_tree(root, grouped):
        if package is not None and directory.name == name and directory not in direct:
            yield directory
