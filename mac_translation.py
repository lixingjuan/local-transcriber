"""Bridge to the macOS system translation helper and its local result cache."""

from __future__ import annotations

import json
import logging
import os
import platform
from hashlib import sha256
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Callable
from uuid import UUID, uuid4

from PySide6.QtCore import QObject, QProcess, QThreadPool, Signal

from listening_library import cloud_package_dirs


PROJECT_ROOT = Path(__file__).resolve().parent
SOURCE_DIR = PROJECT_ROOT / "macos"
BUILD_SCRIPT = SOURCE_DIR / "build_translation_helper.sh"
DEV_HELPER = PROJECT_ROOT / ".build/mac-translation/ShengjiTranslation.app/Contents/MacOS/shengji-translate"
TRANSLATION_SUFFIX = ".zh-Hans.json"
_cloud_write_lock = Lock()
_device_id_lock = Lock()


def supported() -> bool:
    major = platform.mac_ver()[0].partition(".")[0]
    return major.isdecimal() and int(major) >= 15


class TranslationCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path_for(self, items: list[dict[str, object]], revision: object = None) -> Path:
        # Include the segment order, text and timing so revised transcripts get a fresh cache.
        parts = [(item["start"], item["end"], item["text"]) for item in items]
        content = (revision, parts) if isinstance(revision, str) and revision else parts
        key = sha256(json.dumps(content, ensure_ascii=False).encode("utf-8")).hexdigest()
        return self.directory / f"{key}{TRANSLATION_SUFFIX}"

    @staticmethod
    def read(path: Path) -> dict[str, str]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {key: text for key, text in data.items() if isinstance(text, str) and text.strip()}

    def write(self, path: Path, translations: dict[str, str]) -> None:
        merged = self.read(path) | translations
        self.write_file(path, merged)

    @staticmethod
    def write_file(path: Path, translations: dict[str, str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        staging: Path | None = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
                staging = Path(file.name)
                json.dump(translations, file, ensure_ascii=False)
            staging.replace(path)
        finally:
            if staging is not None:
                staging.unlink(missing_ok=True)

    def device_id(self) -> str:
        # Translation and mark workers can both request the first ID on launch.
        with _device_id_lock:
            return self._load_device_id()

    def _load_device_id(self) -> str:
        path = self.directory / "sync-device-id"
        try:
            return str(UUID(path.read_text(encoding="ascii").strip()))
        except FileNotFoundError:
            self.directory.mkdir(parents=True, exist_ok=True)
            identifier = str(uuid4())
            try:
                with path.open("x", encoding="ascii") as file:
                    file.write(identifier)
            except FileExistsError:
                return str(UUID(path.read_text(encoding="ascii").strip()))
            return identifier


def _valid_rows(entries: object, count: int) -> dict[str, str]:
    if not isinstance(entries, dict):
        return {}
    return {key: value for key, value in entries.items()
            if isinstance(key, str) and len(key) <= len(str(count)) and key.isascii() and key.isdecimal()
            and str(int(key)) == key and int(key) < count and isinstance(value, str) and value.strip()}


def synchronize_cloud_translations(
    folder: Path, fingerprint: str, device: str | None, local: dict[str, str], count: int,
) -> dict[str, str]:
    # Same format as CloudTranslations.swift. Order by UUID for a stable winner if
    # two devices independently translate the same segment before iCloud catches up.
    directory = folder / "译文" / fingerprint
    local = _valid_rows(local, count)
    if not directory.is_dir():
        if not local or not device:
            return {}
        directory.mkdir(parents=True, exist_ok=True)
    own_path = directory / f"{device}{TRANSLATION_SUFFIX}" if device else None
    own: dict[str, str] = {}
    merged: dict[str, str] = {}
    for path in sorted(directory.iterdir()):
        if not path.name.endswith(TRANSLATION_SUFFIX):
            continue
        try:
            UUID(path.name.removesuffix(TRANSLATION_SUFFIX))
        except ValueError:
            continue
        try:
            entries = _valid_rows(json.loads(path.read_text(encoding="utf-8")), count)
        except (OSError, ValueError):
            if path == own_path:
                raise
            continue
        if path == own_path:
            own = entries
        for key, value in entries.items():
            merged.setdefault(key, value)
    missing = {key: value for key, value in local.items() if key not in merged}
    if own_path is not None and missing:
        TranslationCache.write_file(own_path, own | missing)
        merged.update(missing)
    return merged


class CloudTranslationSync(QObject):
    finished = Signal(object, object, dict)

    def sync(
        self, record: Path, cache_path: Path, cache: TranslationCache, root: Path, grouped: Path,
        parse_transcript: Callable[[object], tuple[list[dict[str, object]], str | None]],
    ) -> None:
        def work() -> None:
            result: dict[str, str] = {}
            try:
                result = self._synchronize(record, cache_path, cache, root, grouped, parse_transcript)
            except (OSError, ValueError) as exc:
                logging.getLogger(__name__).debug("Translation sync failed: %s", exc)
            finally:
                self.finished.emit(record, cache_path, result)

        QThreadPool.globalInstance().start(work)

    @staticmethod
    def _synchronize(
        record: Path, cache_path: Path, cache: TranslationCache, root: Path, grouped: Path,
        parse_transcript: Callable[[object], tuple[list[dict[str, object]], str | None]],
    ) -> dict[str, str]:
        match = CloudTranslationSync.match_record(record, cache_path, cache, root, grouped, parse_transcript)
        if not match:
            return {}
        folder, fingerprint, count = match
        with _cloud_write_lock:
            local = _valid_rows(cache.read(cache_path), count)
            return synchronize_cloud_translations(
                folder, fingerprint, cache.device_id() if local else None, local, count
            )

    @staticmethod
    def match_record(
        record: Path, cache_path: Path, cache: TranslationCache, root: Path, grouped: Path,
        parse_transcript: Callable[[object], tuple[list[dict[str, object]], str | None]],
        *, known_folder: Path | None = None,
    ) -> tuple[Path, str, int] | None:
        # The iCloud copy rewrites metadata.source. Compare all segments first, then
        # hash the cloud copy's bytes so iOS can reuse its original local cache key.
        parent = record.parent
        nearby = (parent,) if parent.is_relative_to(grouped) or parent.parent == root else ()
        folders = ((known_folder,) if known_folder is not None
                   else chain(nearby, cloud_package_dirs(root, grouped, parent.name)))
        visited: set[Path] = set()
        for folder in folders:
            if folder in visited:
                continue
            visited.add(folder)
            for name in dict.fromkeys(("transcript.json", record.name)):
                candidate = folder / name
                if not candidate.is_file():
                    continue
                try:
                    data = candidate.read_bytes()
                    payload = json.loads(data)
                    items, _ = parse_transcript(payload)
                    metadata = payload.get("metadata") if isinstance(payload, dict) else None
                    revision = metadata.get("transcript_revision") if isinstance(metadata, dict) else None
                except (OSError, ValueError):
                    continue
                if cache.path_for(items, revision) != cache_path:
                    continue
                return folder, sha256(data).hexdigest(), len(items)
        return None


class MacTranslation(QObject):
    status_changed = Signal(str)
    batch_ready = Signal(dict)
    finished = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process: QProcess | None = None
        self._building = False
        self._cancelled = False
        self._helper = DEV_HELPER
        self._request = b""
        self._pending_output = bytearray()
        self._result: str | None = None

    def start(self, request: dict[str, object]) -> None:
        self._request = json.dumps(request, ensure_ascii=False).encode("utf-8")
        self._pending_output.clear()
        self._result = None
        self._cancelled = False
        bundled = os.environ.get("SHENGJI_TRANSLATION_HELPER")
        self._helper = Path(bundled) if bundled else DEV_HELPER
        self._building = not bundled and not self._dev_helper_is_current()
        if self._building:
            self.status_changed.emit("正在准备翻译组件…")
            self._launch("/bin/zsh", [str(BUILD_SCRIPT)])
        else:
            self._start_helper()

    def _dev_helper_is_current(self) -> bool:
        try:
            modified = self._helper.stat().st_mtime_ns
            return all(
                file.stat().st_mtime_ns <= modified
                for file in (BUILD_SCRIPT, SOURCE_DIR / "TranslationHelper.swift", SOURCE_DIR / "TranslationHelper-Info.plist")
            )
        except OSError:
            return False

    def _start_helper(self) -> None:
        self._building = False
        self.status_changed.emit("正在准备系统翻译…")
        self._launch(str(self._helper), [])

    def _launch(self, program: str, arguments: list[str]) -> None:
        process = QProcess(self)
        self._process = process
        process.started.connect(self._send_request)
        process.readyReadStandardOutput.connect(self._read_output)
        process.finished.connect(self._process_finished)
        process.errorOccurred.connect(self._process_error)
        process.start(program, arguments)

    def _send_request(self) -> None:
        if self._process is not None and not self._building:
            self._process.write(self._request)
            self._process.closeWriteChannel()

    def _read_output(self) -> None:
        if self._process is None:
            return
        chunk = bytes(self._process.readAllStandardOutput())
        if self._building:
            return
        self._pending_output.extend(chunk)
        lines = self._pending_output.split(b"\n")
        self._pending_output = lines.pop()
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if isinstance(translations := event.get("translations"), dict):
                self.batch_ready.emit(translations)
            if event.get("done") is True:
                error = event.get("error")
                self._result = error if isinstance(error, str) else ""

    def _process_finished(self, code: int, status: QProcess.ExitStatus) -> None:
        self._read_output()
        self._dispose_process()
        if self._cancelled:
            self.finished.emit("已取消翻译。")
        elif self._building:
            if code == 0 and status == QProcess.ExitStatus.NormalExit:
                self._start_helper()
            else:
                self.finished.emit("无法编译系统翻译组件。请确认已安装含 macOS 15 SDK 或更新版本的 Xcode。")
        else:
            self.finished.emit(self._result if self._result is not None else "系统翻译提前退出，可以重试。")

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._dispose_process()
            self.finished.emit("无法启动系统翻译组件。")

    def _dispose_process(self) -> None:
        if self._process is not None:
            self._process.deleteLater()
            self._process = None

    def cancel(self) -> None:
        if self._process is not None:
            self._cancelled = True
            self._process.kill()

    def close(self) -> None:
        if process := self._process:
            self.cancel()
            process.waitForFinished(1000)
