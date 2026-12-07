"""Local Chrome native messaging host for the Shengji Markdown inbox."""

import argparse
import fcntl
import json
import os
import re
import struct
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit


MAX_MESSAGE_BYTES = 256 * 1024
SIZE = struct.Struct("=I")
DATE_HEADING = re.compile(r"(?m)^## (\d{4}-\d{2}-\d{2})[ \t]*$")
MARKDOWN_SYNTAX = re.compile(r"([\\!\[\]\x60*_~<>&])")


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

    def open_inbox(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW, 0o600)

    with open(inbox, "a+", encoding="utf-8", opener=open_inbox) as file:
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
    try:
        message = read_message(stream)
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
