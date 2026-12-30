"""Shared with TranscriptMarks.swift. Immutable additions and observed deletions."""
import json
import logging
from threading import Lock
from uuid import UUID, uuid4

from PySide6.QtCore import QObject, QThreadPool, Signal

from mac_translation import CloudTranslationSync, TranslationCache

mark_write_lock = Lock()


def valid_part(part):
    return (isinstance(part, dict) and part.get("type") in ("original", "translation")
            and all(type(part.get(k)) is int and 0 <= part[k] < 2**53 for k in ("time", "start"))
            and isinstance(part.get("text"), str) and bool(part["text"]))


def merge(*states):
    marks, deleted = {}, set()
    for state in states:
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError("Unsupported mark format")
        removed = state.get("deleted")
        if not isinstance(removed, list) or not all(isinstance(i, str) for i in removed):
            raise ValueError("Invalid deletion list")
        deleted.update(removed)
        if not isinstance(state.get("marks"), dict):
            raise ValueError("Invalid marks")
        for key, parts in state["marks"].items():
            if not isinstance(parts, list) or not parts or not all(map(valid_part, parts)):
                raise ValueError("Invalid mark")
            marks[key] = parts
    return {"version": 1, "marks": {k: v for k, v in marks.items() if k not in deleted},
            "deleted": sorted(deleted)}


def reconcile(state, visible):
    result = merge(state)
    for key, parts in state["marks"].items():
        if parts not in visible:
            result["deleted"].append(key)
    for parts in visible:
        if parts not in state["marks"].values():
            result["marks"][str(uuid4())] = parts
    return merge(result)


def visible_marks(state):
    visible = []
    for parts in state["marks"].values():
        if parts not in visible:
            visible.append(parts)
    return visible


def read_directory(directory, local, own=None):
    result = local
    previous = None
    if directory.exists():
        for path in directory.glob("*.json"):
            try:
                UUID(path.stem)
            except ValueError:
                continue
            try:
                data = merge(json.loads(path.read_bytes()))
                result = merge(result, data)
                if path == own:
                    previous = data
            except (ValueError, OSError):
                if path == own:
                    raise
    return result, previous


def synchronize(directory, device, local):
    own = directory / (device.lower() + ".json")
    result, previous = read_directory(directory, local, own)
    if result != previous and (result["marks"] or result["deleted"]):
        TranslationCache.write_file(own, result)
    return result


class MarkSync(QObject):
    finished = Signal(str, dict)

    def sync(self, key, local, record, cache_path, cache, root, grouped, parse_transcript, *, known_folder=None):
        def work():
            result = local
            try:
                match = CloudTranslationSync.match_record(
                    record, cache_path, cache, root, grouped, parse_transcript, known_folder=known_folder,
                )
                if match:
                    folder, fingerprint, _ = match
                    with mark_write_lock:
                        result = synchronize(folder / "标记" / fingerprint, cache.device_id(), local)
            except (ValueError, OSError) as exc:
                logging.warning("Mark sync failed: %s", exc)
            finally:
                self.finished.emit(key, result)

        QThreadPool.globalInstance().start(work)
