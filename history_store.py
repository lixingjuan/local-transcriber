"""Persistent local index of transcription results."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


@dataclass(frozen=True)
class TranscriptionRecord:
    id: str
    title: str
    result_path: str
    media_path: str
    created_at: str
    last_opened_at: str
    duration_seconds: float = 0.0
    segment_count: int = 0
    language: str = ""
    model: str = ""
    title_is_custom: bool = False
    programme: str = ""
    published_on: str = ""

    @classmethod
    def from_dict(cls, value: object) -> TranscriptionRecord | None:
        if not isinstance(value, dict):
            return None
        try:
            return cls(
                id=str(value["id"]),
                title=str(value["title"]),
                result_path=str(value["result_path"]),
                media_path=str(value["media_path"]),
                created_at=str(value["created_at"]),
                last_opened_at=str(value["last_opened_at"]),
                duration_seconds=float(value.get("duration_seconds", 0.0)),
                segment_count=int(value.get("segment_count", 0)),
                language=str(value.get("language", "")),
                model=str(value.get("model", "")),
                title_is_custom=value.get("title_is_custom") is True,
                programme=str(value.get("programme") or ""),
                published_on=str(value.get("published_on") or ""),
            )
        except (KeyError, TypeError, ValueError):
            return None


class HistoryStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list_records(self) -> list[TranscriptionRecord]:
        records = self._load()
        return sorted(records, key=lambda item: item.last_opened_at, reverse=True)

    def get(self, record_id: str) -> TranscriptionRecord | None:
        return next(
            (item for item in self._load() if item.id == record_id), None
        )

    def upsert(
        self,
        *,
        title: str,
        result_path: Path,
        media_path: Path,
        duration_seconds: float = 0.0,
        segment_count: int = 0,
        language: str = "",
        model: str = "",
        record_id: str | None = None,
        created_at: str | None = None,
        programme: str = "",
        published_on: str = "",
    ) -> TranscriptionRecord:
        records = self._load()
        resolved_result = str(result_path.expanduser().resolve())
        resolved_media = str(media_path.expanduser().resolve())
        existing = next((item for item in records if item.id == record_id), None)
        if existing is None:
            existing = next((item for item in records if item.result_path == resolved_result), None)
        now = _now()
        title_is_custom = existing is not None and existing.title_is_custom
        if existing is not None and title_is_custom:
            title = existing.title
        record = TranscriptionRecord(
            id=existing.id if existing else (record_id or uuid4().hex),
            title=title.strip() or result_path.stem,
            result_path=resolved_result,
            media_path=resolved_media,
            created_at=existing.created_at if existing else (created_at or now),
            last_opened_at=now,
            duration_seconds=max(0.0, float(duration_seconds)),
            segment_count=max(0, int(segment_count)),
            language=language,
            model=model,
            title_is_custom=title_is_custom,
            programme=programme or (existing.programme if existing else ""),
            published_on=published_on or (existing.published_on if existing else ""),
        )
        records = [item for item in records if item.id != record.id and item.result_path != resolved_result]
        records.append(record)
        self._write(records)
        return record

    def rename_title(self, record_id: str, title: str) -> TranscriptionRecord | None:
        title = title.strip()
        if not title:
            raise ValueError("Title cannot be blank")
        records = self._load()
        for index, record in enumerate(records):
            if record.id != record_id:
                continue
            if record.title == title:
                return record
            updated = replace(record, title=title, title_is_custom=True)
            records[index] = updated
            self._write(records)
            return updated
        return None

    def remove(self, record_id: str) -> bool:
        records = self._load()
        remaining = [item for item in records if item.id != record_id]
        if len(remaining) == len(records):
            return False
        self._write(remaining)
        return True

    def _load(self) -> list[TranscriptionRecord]:
        if not self.path.is_file():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        raw_records = payload.get("records", []) if isinstance(payload, dict) else []
        records = [TranscriptionRecord.from_dict(item) for item in raw_records]
        return [item for item in records if item is not None]

    def _write(self, records: list[TranscriptionRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "records": [asdict(item) for item in records],
        }
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.path)
