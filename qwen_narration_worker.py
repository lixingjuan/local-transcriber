"""Stream local Qwen speech to the desktop reader over stdin and stdout."""

import base64
import contextlib
import json
import os
import queue
import re
import sys
import threading
from pathlib import Path


def send(**message):
    print(json.dumps(message), file=protocol, flush=True)


def read_commands(commands):
    cancelled = threading.Event()
    for line in sys.stdin:
        command = json.loads(line)
        cancelled.set()
        if command["type"] == "speak":
            cancelled = threading.Event()
            commands.put((command, cancelled))
    cancelled.set()
    commands.put((None, None))


def passages(text, limit):
    while len(text) > limit:
        head = text[:limit]
        sentence_ends = [
            match.end() for match in re.finditer(r"[。！？；.!?;][”’\"]?\s*", head)
            if match.end() > limit // 2
        ]
        space = head.rfind(" ")
        end = sentence_ends[-1] if sentence_ends else space if space > limit // 2 else limit
        yield text[:end].strip()
        text = text[end:].lstrip()
    if text:
        yield text


def generate(model, text, language, speaker):
    return model.generate_custom_voice(
        text=text,
        language=language,
        speaker=speaker,
        instruct="用自然、平稳、略带暖意的语气朗读，像在读一本书。" if language == "Chinese"
        else "Read naturally and calmly, with a little warmth, like an audiobook narrator.",
        stream=True,
        streaming_interval=0.32,
    )


def run(model_path):
    import numpy as np
    from mlx_audio.tts.utils import load_model

    commands = queue.Queue()
    threading.Thread(target=read_commands, args=(commands,), daemon=True).start()
    model = load_model(model_path)
    if model.sample_rate != 24000:
        raise ValueError(f"Unexpected sample rate: {model.sample_rate}")

    # Warm the Metal kernels only when a real request is not already waiting.
    if commands.empty():
        with contextlib.closing(generate(model, "我们来读一段文字。", "Chinese", "Serena")) as chunks:
            first = next(chunks, None)
            if first is not None:
                np.asarray(first.audio)
    send(type="ready")

    while True:
        command, cancelled = commands.get()
        if command is None:
            return
        if cancelled.is_set():
            continue
        job = command["id"]
        language = command["language"]
        try:
            for passage in passages(command["text"], 300 if language == "Chinese" else 600):
                if cancelled.is_set():
                    break
                with contextlib.closing(generate(model, passage, language, command["speaker"])) as chunks:
                    for chunk in chunks:
                        if cancelled.is_set():
                            break
                        audio = np.asarray(chunk.audio)
                        if audio.size:
                            pcm = np.round(np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
                            send(type="audio", id=job, data=base64.b64encode(pcm.tobytes()).decode("ascii"))
        except Exception as error:
            print(error, file=sys.stderr, flush=True)
            send(type="error", id=job)
        else:
            send(type="done", id=job)


if __name__ == "__main__":
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    protocol = sys.stdout
    # Model loader output must stay out of the PCM protocol.
    with contextlib.redirect_stdout(sys.stderr):
        run(Path(sys.argv[1]).resolve(strict=True))
