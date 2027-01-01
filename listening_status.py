"""Per-material learning status, shared with ListeningStatus.swift."""

from dataclasses import dataclass
import json
from pathlib import Path
from time import time_ns
from uuid import UUID

from mac_translation import TranslationCache

LABELS = {"unmarked": "未标记", "review": "待复习", "mastered": "已掌握"}
DIRECTORY = "学习状态"


@dataclass(frozen=True)
class StatusEntry:
    status: str
    updated_at: int
    device: str

    @classmethod
    def from_data(cls, data: object) -> "StatusEntry":
        if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
            raise ValueError("Unsupported learning status format")
        status, timestamp, device = (data.get(key) for key in ("status", "updatedAt", "device"))
        if (not isinstance(status, str) or status not in LABELS
                or type(timestamp) is not int or not 0 < timestamp < 2**53
                or not isinstance(device, str) or str(UUID(device)) != device):
            raise ValueError("Invalid learning status")
        return cls(status, timestamp, device)

    def to_data(self) -> dict:
        return {"version": 1, "status": self.status, "updatedAt": self.updated_at, "device": self.device}

    @classmethod
    def change(cls, status: str, device: str, previous: "StatusEntry | None") -> "StatusEntry":
        after = previous.updated_at + 1 if previous is not None else 0
        return cls(status, max(time_ns() // 1_000_000, after), device)


def latest(first: StatusEntry | None, second: StatusEntry | None) -> StatusEntry | None:
    if first is None:
        return second
    if second is not None and (second.updated_at, second.device) > (first.updated_at, first.device):
        return second
    return first


def synchronize(folder: Path, device: str, local: StatusEntry | None) -> StatusEntry | None:
    directory = folder / DIRECTORY
    winner = local
    own = None
    own_file = directory / f"{device}.json"
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        paths = []
    for path in paths:
        if path.suffix != ".json":
            continue
        try:
            if str(UUID(path.stem)) != path.stem:
                continue
            entry = StatusEntry.from_data(json.loads(path.read_bytes()))
            if entry.device != path.stem:
                raise ValueError("Learning status device does not match filename")
        except (OSError, ValueError):
            if path == own_file:
                raise
            continue
        if path == own_file:
            own = entry
        winner = latest(winner, entry)
    if winner is not None and winner.device == device and winner != own:
        # A reset is a normal update. Keeping it prevents earlier statuses from returning.
        directory.mkdir(exist_ok=True)
        TranslationCache.write_file(own_file, winner.to_data())
    return winner
