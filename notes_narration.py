"""Play streamed PCM from the persistent local Qwen speech process."""

import base64
import json
import logging
import platform
import re
import sys
from collections import deque
from pathlib import Path

import av
from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio


MODEL_NAME = "Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"
PROJECT = Path(__file__).resolve().parent
RUNTIME = PROJECT / ".build/qwen-tts-venv/bin/python"
SAMPLE_RATE = 24000
_han = re.compile(r"[\u3400-\u9fff]")
_latin = re.compile(r"[a-zA-Z]")
_logger = logging.getLogger(__name__)


class SpeechTempo:
    """Adjust a paragraph's speed without changing the model's voice pitch."""

    def __init__(self, rate: float):
        self.graph = av.filter.Graph()
        source = self.graph.add_abuffer(sample_rate=SAMPLE_RATE, format="s16", layout="mono")
        tempo = self.graph.add("atempo", str(rate))
        sink = self.graph.add("abuffersink")
        source.link_to(tempo)
        tempo.link_to(sink)
        self.graph.configure()

    def feed(self, pcm: bytes | None) -> bytes:
        frame = None
        if pcm is not None:
            frame = av.AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
            frame.sample_rate = SAMPLE_RATE
            frame.planes[0].update(pcm)
        self.graph.push(frame)
        output = bytearray()
        try:
            while True:
                frame = self.graph.pull()
                output.extend(memoryview(frame.planes[0])[:frame.samples * 2])
        except (av.error.BlockingIOError, av.error.EOFError):
            return bytes(output)


class NaturalNarration(QObject):
    ready = Signal()
    paragraph_started = Signal(int)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, data_root: Path, parent: QObject):
        super().__init__(parent)
        self.data_root = data_root
        self.process: QProcess | None = None
        self._messages = bytearray()
        self._timer = QTimer(self, interval=15)
        self._timer.timeout.connect(self._pump_audio)
        self._sink: QAudioSink | None = None
        self._output = None
        self._pending = bytearray()
        self._boundaries: deque[tuple[int, int]] = deque()
        self._texts: list[str] = []
        self._language: str | None = None
        self._requested = -1
        self._playing = -1
        self._job = 0
        self._generating = False
        self._sent = False
        self.prepared = False
        self._received_bytes = 0
        self._tempo: SpeechTempo | None = None
        self.paused = False
        self.rate = 1.0

    def _model_path(self) -> Path | None:
        for path in (self.data_root / "Models" / MODEL_NAME, Path.home() / "Downloads" / MODEL_NAME):
            if all((path / file).is_file() for file in (
                "config.json", "model.safetensors", "speech_tokenizer/model.safetensors",
            )):
                return path
        return None

    def prepare(self) -> str:
        if self.process is not None:
            return ""
        if sys.platform != "darwin" or platform.machine() != "arm64":
            return "自然朗读需要搭载 Apple 芯片的 Mac。"
        path = self._model_path()
        if path is None:
            return "找不到 Qwen 模型，请将模型文件夹放到「下载」中。"
        if not RUNTIME.is_file():
            return "自然朗读环境尚未安装，请按项目 README 安装。"
        process = QProcess(self)
        self.process = process
        self._messages.clear()
        self.prepared = False
        process.started.connect(self._send_request)
        process.readyReadStandardOutput.connect(self._receive)
        process.readyReadStandardError.connect(self._read_log)
        process.errorOccurred.connect(self._process_error)
        process.finished.connect(self._process_finished)
        process.start(str(RUNTIME), ["-u", str(PROJECT / "qwen_narration_worker.py"), str(path)])
        return ""

    def play(self, texts: list[str], start: int, language: str | None) -> str:
        error = self.prepare()
        if error:
            return error
        self._texts = texts
        self._language = language.casefold().replace("_", "-").split("-")[0] if language else None
        self._requested = self._playing = start - 1
        self._request_next()
        return ""

    def toggle_pause(self) -> bool:
        self.paused = not self.paused
        if self._sink is not None:
            if self.paused:
                self._sink.suspend()
            else:
                self._sink.resume()
                self._pump_audio()
        return self.paused

    def stop(self) -> None:
        if self._sent and self._generating:
            self._send(type="cancel")
        self._job += 1
        self._texts = []
        self._generating = self._sent = self.paused = False
        self._received_bytes = 0
        self._tempo = None
        self._boundaries.clear()
        self._pending.clear()
        self._timer.stop()
        if self._sink is not None:
            self._sink.reset()
            self._sink.deleteLater()
            self._sink = self._output = None

    def close(self) -> None:
        self.stop()
        self.prepared = False
        if self.process is not None:
            process, self.process = self.process, None
            process.blockSignals(True)
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(300)
            process.deleteLater()

    def _request_next(self) -> None:
        self._requested += 1
        self._job += 1
        self._generating = True
        self._sent = False
        self._tempo = SpeechTempo(self.rate) if self.rate != 1.0 else None
        self._boundaries.append((self._received_bytes, self._requested))
        self._send_request()

    def _send_request(self) -> None:
        if not self._generating or self._sent or self.process is None or (
            self.process.state() != QProcess.ProcessState.Running
        ):
            return
        text = self._texts[self._requested]
        chinese = self._language in {"zh", "zho", "chi"} or (
            self._language is None and len(_han.findall(text)) > len(_latin.findall(text)) / 3
        )
        language = "Chinese" if chinese else (
            "English" if self._language in {"en", "eng"} or self._language is None else "Auto"
        )
        self._sent = True
        self._send(type="speak", id=self._job, text=text, language=language, speaker="Serena" if chinese else "Aiden")

    def _send(self, **message) -> None:
        if self.process is not None and self.process.state() == QProcess.ProcessState.Running:
            self.process.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")

    def _receive(self) -> None:
        if self.process is None:
            return
        self._messages.extend(self.process.readAllStandardOutput().data())
        lines = self._messages.split(b"\n")
        self._messages = lines.pop()
        for line in lines:
            try:
                message = json.loads(line)
                self._handle_message(message)
            except (ValueError, KeyError, av.FFmpegError):
                _logger.exception("Could not read the Qwen speech stream")
                self._fail("无法播放自然朗读音频。")
                return

    def _handle_message(self, message: dict) -> None:
        kind = message["type"]
        if kind == "ready":
            self.prepared = True
            self.ready.emit()
            return
        if message["id"] != self._job or not self._generating:
            return
        if kind == "error":
            self._fail("Qwen 无法朗读这段文字，可切换到系统语音。")
        elif kind == "audio":
            data = base64.b64decode(message["data"], validate=True)
            self._add_audio(self._tempo.feed(data) if self._tempo else data)
        elif kind == "done":
            if self._tempo:
                self._add_audio(self._tempo.feed(None))
                if not self._texts:
                    return
            self._tempo = None
            self._generating = False
            if not self._timer.isActive():
                self._fail("Qwen 没有生成可播放的音频。")

    def _add_audio(self, data: bytes) -> None:
        if not data:
            return
        self._received_bytes += len(data)
        self._pending.extend(data)
        if self._sink is None and not self.paused:
            self._start_audio()
        if self._texts and not self._timer.isActive():
            self._timer.start()

    def _start_audio(self) -> None:
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self._fail("找不到可用的音频输出设备。")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(SAMPLE_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._sink = QAudioSink(device, fmt, self)
        self._sink.setBufferSize(SAMPLE_RATE * 2 // 5)
        self._output = self._sink.start()
        if self._output is None:
            self._fail("无法开启自然朗读的音频输出。")

    def _pump_audio(self) -> None:
        if self.paused or not self._texts:
            return
        if self._sink is None:
            self._start_audio()
        if self._sink is None or self._output is None:
            return
        if self._sink.error() not in (QtAudio.Error.NoError, QtAudio.Error.UnderrunError):
            self._fail("自然朗读的音频输出中断。")
            return

        played_bytes = self._sink.processedUSecs() * (SAMPLE_RATE * 2) // 1_000_000
        while self._boundaries and self._boundaries[0][0] < played_bytes:
            _, self._playing = self._boundaries.popleft()
            self.paragraph_started.emit(self._playing)

        amount = max(0, min(len(self._pending), self._sink.bytesFree())) & ~1
        if amount:
            written = self._output.write(bytes(self._pending[:amount]))
            if written < 0:
                self._fail("无法写入自然朗读音频。")
                return
            del self._pending[:written]
        elif not self._pending and not self._generating and self._sink.state() == QtAudio.State.IdleState:
            if self._requested == len(self._texts) - 1:
                self.stop()
                self.finished.emit()
                return
            # An unusually short or silent paragraph can leave the sink idle.
            self._playing = self._requested

        if not self._generating and self._requested <= self._playing and self._requested + 1 < len(self._texts):
            self._request_next()

    def _fail(self, text: str) -> None:
        self.stop()
        self.failed.emit(text)

    def _read_log(self) -> None:
        if self.process is not None:
            _logger.debug("Qwen speech: %s", self.process.readAllStandardError().data().decode("utf-8", "replace").strip())

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._process_finished()

    def _process_finished(self, *_result) -> None:
        process, self.process = self.process, None
        self.prepared = False
        if process is not None:
            process.deleteLater()
            self._fail("无法启动或继续自然朗读，请检查本地 Qwen 模型和运行环境。")
