"""Small, validated reader for unencrypted, zlib-compressed MDict 2.0 files."""

from __future__ import annotations

import html
import re
import struct
import zlib
from pathlib import Path
from typing import Iterator


_ATTRIBUTE = re.compile(r'(\w+)="(.*?)"', re.DOTALL)
_U64 = struct.Struct(">Q")
_KEY_HEADER = struct.Struct(">QQQQQ")
_RECORD_HEADER = struct.Struct(">QQQQ")


class MdxFormatError(ValueError):
    pass


def _checksum(payload: bytes, expected: int, section: str) -> None:
    if zlib.adler32(payload) & 0xFFFFFFFF != expected:
        raise MdxFormatError(f"{section}校验失败。")


def _decompress(block: bytes, expected_size: int, section: str) -> bytes:
    if len(block) < 8:
        raise MdxFormatError(f"{section}不完整。")
    kind, expected_checksum = block[:4], struct.unpack(">I", block[4:8])[0]
    if kind == b"\x00\x00\x00\x00":
        payload = block[8:]
    elif kind == b"\x02\x00\x00\x00":
        try:
            payload = zlib.decompress(block[8:])
        except zlib.error as error:
            raise MdxFormatError(f"{section}无法解压。") from error
    elif kind == b"\x01\x00\x00\x00":
        raise MdxFormatError("暂不支持使用 LZO 压缩的 MDX。")
    else:
        raise MdxFormatError(f"{section}使用了未知压缩格式。")
    if len(payload) != expected_size:
        raise MdxFormatError(f"{section}解压后的大小不正确。")
    _checksum(payload, expected_checksum, section)
    return payload


class MdxReader:
    """Read the MDX subset used by the local Oxford collocations dictionary."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.header, self._key_offset = self._read_header()
        if float(self.header.get("GeneratedByEngineVersion", "0")) < 2:
            raise MdxFormatError("暂只支持 MDX 2.0 或更新版本。")
        if self.header.get("Encrypted", "No") != "No":
            raise MdxFormatError("暂不支持加密的 MDX。")
        self.encoding = self.header.get("Encoding", "UTF-8")
        if self.encoding.casefold().replace("-", "") != "utf8":
            raise MdxFormatError("暂只支持 UTF-8 编码的 MDX。")

    def _read_header(self) -> tuple[dict[str, str], int]:
        with self.path.open("rb") as stream:
            size_data = stream.read(4)
            if len(size_data) != 4:
                raise MdxFormatError("MDX 文件头不完整。")
            size = struct.unpack(">I", size_data)[0]
            payload = stream.read(size)
            checksum_data = stream.read(4)
            if len(payload) != size or len(checksum_data) != 4:
                raise MdxFormatError("MDX 文件头不完整。")
            _checksum(payload, struct.unpack("<I", checksum_data)[0], "MDX 文件头")
            text = (payload[:-2] if payload.endswith(b"\x00\x00") else payload).decode("utf-16le")
            attributes = {key: html.unescape(value) for key, value in _ATTRIBUTE.findall(text)}
            return attributes, stream.tell()

    @staticmethod
    def _key_block_sizes(payload: bytes) -> list[tuple[int, int]]:
        offset = 0
        sizes = []
        while offset < len(payload):
            if offset + 8 + 2 > len(payload):
                raise MdxFormatError("MDX 关键词索引不完整。")
            offset += 8  # number of keys in this block
            first_size = struct.unpack_from(">H", payload, offset)[0]
            offset += 2 + first_size + 1
            if offset + 2 > len(payload):
                raise MdxFormatError("MDX 关键词索引不完整。")
            last_size = struct.unpack_from(">H", payload, offset)[0]
            offset += 2 + last_size + 1
            if offset + 16 > len(payload):
                raise MdxFormatError("MDX 关键词索引不完整。")
            compressed, decompressed = struct.unpack_from(">QQ", payload, offset)
            offset += 16
            sizes.append((compressed, decompressed))
        return sizes

    @staticmethod
    def _keys(payload: bytes) -> list[tuple[int, str]]:
        offset = 0
        keys = []
        while offset < len(payload):
            if offset + 8 > len(payload):
                raise MdxFormatError("MDX 关键词数据不完整。")
            record_offset = _U64.unpack_from(payload, offset)[0]
            start = offset + 8
            end = payload.find(b"\x00", start)
            if end < 0:
                raise MdxFormatError("MDX 关键词缺少结束标记。")
            keys.append((record_offset, payload[start:end].decode("utf-8")))
            offset = end + 1
        return keys

    def _read_keys(self, stream) -> tuple[list[tuple[int, str]], int]:
        stream.seek(self._key_offset)
        header = stream.read(_KEY_HEADER.size)
        if len(header) != _KEY_HEADER.size:
            raise MdxFormatError("MDX 关键词区不完整。")
        block_count, entry_count, info_raw_size, info_size, blocks_size = _KEY_HEADER.unpack(header)
        checksum_data = stream.read(4)
        if len(checksum_data) != 4:
            raise MdxFormatError("MDX 关键词区不完整。")
        _checksum(header, struct.unpack(">I", checksum_data)[0], "MDX 关键词区")
        compressed_info = stream.read(info_size)
        info = _decompress(compressed_info, info_raw_size, "MDX 关键词索引")
        sizes = self._key_block_sizes(info)
        if len(sizes) != block_count:
            raise MdxFormatError("MDX 关键词块数量不一致。")
        compressed_blocks = stream.read(blocks_size)
        keys = []
        offset = 0
        for index, (compressed_size, decompressed_size) in enumerate(sizes, 1):
            block = compressed_blocks[offset:offset + compressed_size]
            if len(block) != compressed_size:
                raise MdxFormatError("MDX 关键词块不完整。")
            keys.extend(self._keys(_decompress(block, decompressed_size, f"MDX 关键词块 {index}")))
            offset += compressed_size
        if offset != blocks_size or len(keys) != entry_count:
            raise MdxFormatError("MDX 关键词数量不一致。")
        return keys, stream.tell()

    def items(self) -> Iterator[tuple[str, str]]:
        with self.path.open("rb") as stream:
            keys, record_offset = self._read_keys(stream)
            stream.seek(record_offset)
            header = stream.read(_RECORD_HEADER.size)
            if len(header) != _RECORD_HEADER.size:
                raise MdxFormatError("MDX 词条区不完整。")
            block_count, entry_count, info_size, blocks_size = _RECORD_HEADER.unpack(header)
            if entry_count != len(keys) or info_size != block_count * 16:
                raise MdxFormatError("MDX 词条索引不一致。")
            info = stream.read(info_size)
            sizes = [struct.unpack_from(">QQ", info, offset) for offset in range(0, len(info), 16)]
            global_offset = 0
            key_index = 0
            consumed = 0
            for index, (compressed_size, decompressed_size) in enumerate(sizes, 1):
                block = stream.read(compressed_size)
                consumed += compressed_size
                payload = _decompress(block, decompressed_size, f"MDX 词条块 {index}")
                while key_index < len(keys):
                    start, key = keys[key_index]
                    if start - global_offset >= len(payload):
                        break
                    end = keys[key_index + 1][0] if key_index + 1 < len(keys) else global_offset + len(payload)
                    if end - global_offset > len(payload):
                        raise MdxFormatError("MDX 词条跨越了不受支持的数据块边界。")
                    value = payload[start - global_offset:end - global_offset]
                    yield key.strip(), value.decode("utf-8", errors="replace").strip("\x00")
                    key_index += 1
                global_offset += len(payload)
            if consumed != blocks_size or key_index != len(keys):
                raise MdxFormatError("MDX 词条数量不一致。")

    def __len__(self) -> int:
        with self.path.open("rb") as stream:
            keys, _ = self._read_keys(stream)
        return len(keys)
