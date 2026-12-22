"""Read graph records from a user-supplied EuDic word-map dictionary."""

import json
import re
import zlib
from pathlib import Path

from wordnet_graph import word_key


_ZLIB_HEADER = re.compile(rb"\x78[\x01\x5e\x9c\xda]")
_RECORD = re.compile(rb'class="wm-data">(.*?)</script>', re.DOTALL)
_BLOCK_SIZE = 16384
_RELATIONS = {
    "near": "similar", "opposite": "antonym", "family": "family",
    "spelling": "spelling", "phrases": "collocation",
}


def _read_block(data, offset):
    decoder = zlib.decompressobj()
    try:
        block = decoder.decompress(data[offset:offset + _BLOCK_SIZE + 128], _BLOCK_SIZE + 1)
    except zlib.error:
        return None
    if not decoder.eof or not block or len(block) > _BLOCK_SIZE:
        return None
    return block, offset + min(len(data) - offset, _BLOCK_SIZE + 128) - len(decoder.unused_data)


class EudicWordMap:
    def __init__(self, path: Path):
        self.path = path
        self._entries = None

    def _load(self):
        if self._entries is not None:
            return self._entries
        with self.path.open("rb") as stream:
            data = stream.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ValueError("图谱词库超过试版支持的大小。")
        blocks = []
        for match in _ZLIB_HEADER.finditer(data):
            part = _read_block(data, match.start())
            if part is not None and b'class="wm-data">' in part[0]:
                break
        else:
            raise ValueError("没有找到可读的欧路词汇图谱。")
        while part is not None:
            block, offset = part
            blocks.append(block)
            if len(blocks) > 2048:
                raise ValueError("图谱词库超过试版支持的大小。")
            part = _read_block(data, offset)
        entries = {}
        # Join the text blocks before decoding: UTF-8 characters and records can span blocks.
        for match in _RECORD.finditer(b"".join(blocks)):
            try:
                record = json.loads(match[1])
            except (ValueError, UnicodeError):
                continue
            if isinstance(record, dict) and isinstance(record.get("w"), str) and isinstance(record.get("s"), list):
                entries[word_key(record["w"])] = [s for s in record["s"] if isinstance(s, dict)]
        if not entries:
            raise ValueError("没有找到可读的欧路图谱词条。")
        self._entries = entries
        return entries

    def word_count(self):
        return len(self._load())

    def senses(self, word: str):
        key = word_key(word)
        return [
            (f"eudic:{key}:{index}", str(sense.get("p", "")), str(sense.get("l", "")))
            for index, sense in enumerate(self._load().get(key, ()))
        ]

    @staticmethod
    def target_word(key: str):
        return key.removeprefix("eudic:").rpartition(":")[0]

    def relations(self, sense_id: str):
        key = self.target_word(sense_id)
        index = int(sense_id.rpartition(":")[2])
        senses = self._load().get(key, ())
        if not 0 <= index < len(senses):
            return {}
        nodes = senses[index].get("n")
        groups = {}
        for node in nodes if isinstance(nodes, list) else ():
            if not isinstance(node, list) or len(node) != 5 or not all(isinstance(value, str) for value in node):
                continue
            word, meaning, relation, _, target = node
            if relation in _RELATIONS and word and target:
                groups.setdefault(_RELATIONS[relation], []).append((word, f"eudic:{word_key(target)}:0", meaning))
        return groups
