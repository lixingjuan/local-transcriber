"""Local Chrome native messaging host for the Shengji Markdown inbox."""

import argparse
import fcntl
import json
import os
import re
import struct
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit


MAX_MESSAGE_BYTES = 256 * 1024
SIZE = struct.Struct("=I")
DATE_HEADING = re.compile(r"(?m)^## (\d{4}-\d{2}-\d{2})[ \t]*$")
MARKDOWN_SYNTAX = re.compile(r"([\\!\[\]\x60*_~<>&])")
CAPTURE_HEADING = re.compile(r"(?m)^\*\*(\d{2}:\d{2})\*\*(?: · \[.*?\]\(<([^\n]*)>\))?[ \t]*$")
WORD = re.compile(r"[a-z]+(?:['-][a-z]+)*", re.ASCII)
ID = re.compile(r"[0-9a-f]{32}")
WORD_ENTRY = re.compile(
    r"(?m)^- ([a-z]+(?:['-][a-z]+)*) <!-- shengji:([0-9a-f]{32}):(\d{13})(?::([0-9a-f]{32}))? -->\r?$(?:\n)?"
)
UNDO_SECONDS = 10
SYNC_DELAY_SECONDS = 12


def open_private(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def safe_source(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            return None
        hostname = parts.hostname
        address = f"[{hostname}]" if ":" in hostname else hostname
        if parts.port is not None:
            address += f":{parts.port}"
        # Keep the page location but omit user credentials and URL parameters.
        path = quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
        return hostname, urlunsplit((parts.scheme, address, path, "", ""))
    except ValueError:
        return None


def append_capture(inbox, text, source, timestamp):
    date = timestamp.strftime("%Y-%m-%d")
    lines = [f"**{timestamp:%H:%M}**"]
    if source:
        hostname, url = source
        label = MARKDOWN_SYNTAX.sub(r"\\\1", hostname)
        lines[0] += f" · [{label}](<{url}>)"
    lines.append("")
    for line in text.splitlines():
        literal = MARKDOWN_SYNTAX.sub(r"\\\1", line)
        # A leading backslash preserves line-initial headings and list markers.
        literal = re.sub(r"^([ \t]*)([#>+-])", r"\1\\\2", literal)
        literal = re.sub(r"^([ \t]*\d+)([.)])(?=\s)", r"\1\\\2", literal)
        lines.append("> " + literal if literal else ">")
    entry = "\n".join(lines) + "\n"

    with open(inbox, "a+", encoding="utf-8", opener=open_private) as file:
        # Chrome may start a separate process for each capture.
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        existing = file.read()
        sections = DATE_HEADING.findall(existing)
        prefix = "" if existing.endswith("\n\n") else "\n" if existing.endswith("\n") else "\n\n"
        if not existing:
            prefix = "# 待整理\n\n"
        if not sections or sections[-1] != date:
            prefix += f"## {date}\n\n"
        file.write(prefix + entry)
        file.flush()
        os.fsync(file.fileno())


def replace_wordbook(path, contents):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(contents.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def entry_line(word, entry_id, added, target=None):
    marker = f"{entry_id}:{added}"
    if target:
        marker += f":{target}"
    return f"- {word} <!-- shengji:{marker} -->\n"


def read_markdown(path, lock=False):
    try:
        with open(path, encoding="utf-8", opener=open_private) as file:
            if lock:
                fcntl.flock(file, fcntl.LOCK_SH)
            return file.read()
    except FileNotFoundError:
        return ""


def inbox_entries(contents):
    def excerpt_text(lines):
        return "\n".join(
            re.sub(r"\\([\\!\[\]`*_~<>&#>+.)-])", r"\1", line[2:])
            if line.startswith("> ") else "" if line == ">" else line
            for line in lines.splitlines()
        )

    def entries_in_section(date, section):
        chunks = CAPTURE_HEADING.split(section)
        items = []
        opening = re.sub(r"\A\s*# 待整理[ \t]*(?:\n|$)", "", chunks[0]).strip()
        if opening:
            items.append({"date": date, "text": opening})
        for index in range(1, len(chunks), 3):
            clock, source, body = chunks[index:index + 3]
            item = {"date": date, "time": clock, "text": excerpt_text(body.strip("\n"))}
            source = safe_source(source) if source and len(source) <= 1024 else None
            if source:
                item["host"], item["url"] = source
            items.append(item)
        return reversed(items)

    sections = DATE_HEADING.split(contents)
    for index in range(len(sections) - 2, 0, -2):
        yield from entries_in_section(sections[index], sections[index + 1])
    yield from entries_in_section(None, sections[0])


def list_local(inbox, message):
    kind = message.get("kind")
    offset = message.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("无效的列表位置。")
    if kind == "words":
        contents = read_markdown(inbox.with_name("生词本.md"))
        words = [{"word": entry[1], "added": int(entry[3])}
                 for entry in WORD_ENTRY.finditer(contents) if len(entry[1]) <= 64]
        if message.get("sort") == "alphabetical":
            words.sort(key=lambda item: item["word"])
        else:
            words.reverse()
        end = offset + 50
        return {"ok": True, "items": words[offset:end], "next": end if end < len(words) else None,
                "total": len(words)}
    if kind == "inbox":
        notes = list(inbox_entries(read_markdown(inbox, lock=True)))
        items = []
        for note in notes:
            body = note["text"]
            for start in range(0, max(1, len(body)), 12000):
                items.append({**note, "text": body[start:start + 12000], "continued": start > 0})
        end = offset + 8
        return {"ok": True, "items": items[offset:end], "next": end if end < len(items) else None,
                "total": len(notes)}
    raise ValueError("无法识别要读取的列表。")


def vocabulary(inbox, message):
    operation = message['operation']
    path = inbox.with_name("生词本.md")
    # Lock a separate file so atomic replacement never changes the inode being locked.
    with open(path.with_name(".shengji-vocabulary.lock"), "a", opener=open_private) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8", opener=open_private, newline="") as file:
                contents = file.read()
        except FileNotFoundError:
            contents = ""

        entries = list(WORD_ENTRY.finditer(contents))
        now = int(time.time() * 1000)

        if operation == "word-add":
            word = message.get("word", "")
            if not isinstance(word, str) or len(word) > 64 or not WORD.fullmatch(word):
                raise ValueError("请双击选中一个英文单词。")
            if any(entry[1] == word for entry in entries):
                return {"ok": True, "duplicate": True}
            entry_id = uuid.uuid4().hex
            updated = contents or "# 生词本\n\n"
            if not updated.endswith("\n"):
                updated += "\n"
            replace_wordbook(path, updated + entry_line(word, entry_id, now))
            return {"ok": True, "id": entry_id}

        if operation == "word-undo":
            entry = next((entry for entry in entries if entry[2] == message.get("id")), None)
            if entry is None:
                return {"ok": True}
            if entry[4] or now - int(entry[3]) >= UNDO_SECONDS * 1000:
                raise ValueError("撤销时间已过。")
            replace_wordbook(path, contents[:entry.start()] + contents[entry.end():])
            return {"ok": True}

        target = message.get("target")
        if not isinstance(target, str) or not ID.fullmatch(target):
            raise ValueError("欧路生词本设置无效。")

        if operation == "word-pending":
            pending = [entry for entry in entries if entry[4] != target]
            ready = [entry for entry in pending if now - int(entry[3]) >= SYNC_DELAY_SECONDS * 1000]
            words = [{"word": entry[1], "id": entry[2]} for entry in ready[:100]]
            return {"ok": True, "words": words, "pending": len(pending), "total": len(entries)}

        if operation == "word-synced":
            ids = message.get("ids")
            if not isinstance(ids, list) or len(ids) > 100 or not all(
                isinstance(entry_id, str) and ID.fullmatch(entry_id) for entry_id in ids
            ):
                raise ValueError("同步记录无效。")
            confirmed = set(ids)

            def mark(entry):
                if entry[2] not in confirmed:
                    return entry[0]
                newline = "\r\n" if entry[0].endswith("\r\n") else "\n"
                return entry_line(entry[1], entry[2], entry[3], target).rstrip("\n") + newline

            updated = WORD_ENTRY.sub(mark, contents)
            if updated != contents:
                replace_wordbook(path, updated)
            return {"ok": True}

        raise ValueError("无法识别生词本操作，请更新 Mac 端助手。")


def read_message(stream):
    header = stream.read(SIZE.size)
    if len(header) != SIZE.size:
        raise ValueError("消息不完整。")
    length = SIZE.unpack(header)[0]
    if length > MAX_MESSAGE_BYTES:
        raise ValueError("选中的文字太长，请分几次保存。")
    payload = stream.read(length)
    if len(payload) != length:
        raise ValueError("消息不完整。")
    message = json.loads(payload)
    if not isinstance(message, dict):
        raise ValueError("无法读取摘录。")
    return message


def capture(inbox, stream):
    operation = None
    try:
        message = read_message(stream)
        operation = message.get("operation")
        if operation == "list-local":
            return list_local(inbox, message)
        if operation is not None:
            return vocabulary(inbox, message)
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请先选中一段文字。")
        append_capture(inbox, text.strip(), safe_source(message.get("source")), datetime.now())
        return {"ok": True}
    except (UnicodeError, json.JSONDecodeError):
        return {"ok": False, "error": "无法读取摘录。"}
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    except OSError:
        if operation == "list-local":
            return {"ok": False, "error": "无法读取本地笔记，请检查 iCloud Drive 文件夹。"}
        if operation is not None:
            return {"ok": False, "error": "无法访问生词本.md，请检查 iCloud Drive 文件夹。"}
        return {"ok": False, "error": "无法写入待整理.md，请检查 iCloud Drive 文件夹。"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inbox", required=True, type=Path)
    args, _chrome_arguments = parser.parse_known_args()
    result = capture(args.inbox, sys.stdin.buffer)
    payload = json.dumps(result, ensure_ascii=False).encode()
    sys.stdout.buffer.write(SIZE.pack(len(payload)) + payload)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
