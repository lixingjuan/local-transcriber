"""Register the per-user local host for a Chrome installation on macOS."""

import argparse
import base64
import hashlib
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
HOST = "com.local.shengji.capture"


def replace_file(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(content)
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=Path.home() / (
        "Library/Mobile Documents/com~apple~CloudDocs/声迹/英语笔记"
    ))
    parser.add_argument("--database", type=Path, default=Path.home() / (
        "Library/Application Support/本地音视频转文字/vocabulary.sqlite3"
    ))
    args = parser.parse_args()
    folder = args.folder.expanduser().resolve()
    if not folder.is_dir():
        parser.error("请指定一个存在的笔记文件夹。")

    app_support = Path.home() / "Library/Application Support"
    chrome = app_support / "Google/Chrome"
    if sys.platform != "darwin" or not chrome.is_dir():
        parser.error("安装助手需要 macOS 上的 Google Chrome 用户目录。")
    if sys.version_info < (3, 11):
        parser.error("声迹查词助手需要 Python 3.11 或更新版本。")

    extension = HERE / "extension"
    key = json.loads((extension / "manifest.json").read_text(encoding="utf-8"))["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    extension_id = digest.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))

    install_dir = app_support / "ShengjiCapture"
    install_dir.mkdir(exist_ok=True)
    installed_host = install_dir / "host.py"
    launcher = install_dir / "launch"
    inbox = folder / "待整理.md"
    database = args.database.expanduser().resolve()
    command = shlex.join([
        sys.executable, str(installed_host), "--inbox", str(inbox),
        "--database", str(database), "--project", str(HERE.parent),
    ])
    replace_file(installed_host, (HERE / "host.py").read_bytes())
    replace_file(install_dir / "browser_vocabulary.py", (HERE / "browser_vocabulary.py").read_bytes())
    replace_file(launcher, f'#!/bin/sh\nexec {command} "$@"\n'.encode(), mode=0o700)

    manifests = chrome / "NativeMessagingHosts"
    manifests.mkdir(exist_ok=True)
    manifest = {
        "name": HOST,
        "description": "Shengji capture and vocabulary lookup",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }
    replace_file(manifests / f"{HOST}.json", json.dumps(manifest).encode())
    print(f"Chrome 扩展目录：{extension}")
    print(f"扩展 ID：{extension_id}")
    print(f"摘录目标：{inbox}")
    print(f"声迹生词本：{database}")


if __name__ == "__main__":
    main()
