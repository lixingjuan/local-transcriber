"""Plain bilingual example formatting and display of earlier generated notes."""

import re

from word_utils import word_key


HAN_CHARACTER = re.compile(r"[\u3400-\u9fff\U00020000-\U000323af]")
EXAMPLE_LABEL = re.compile(r"^(?:英文例句|英文|原文|原句|例句|中文翻译|中文|翻译|译文)\s*[:：]\s*")
LEGACY_EXAMPLE = re.compile(
    r"^\s*[-*]\s*(?:原文|原句|例句)\s*[:：]\s*(.+?)\s*[(（]([^()（）]+)[)）]\s*$"
)
LEGACY_CONFUSABLE = re.compile(r"^\s*[-*]\s*易混用法\s*[:：]")


def format_examples(pairs):
    paragraphs = []
    seen = set()
    for english, chinese in pairs:
        english = EXAMPLE_LABEL.sub("", " ".join(english.split()))
        chinese = EXAMPLE_LABEL.sub("", " ".join(chinese.split()))
        key = word_key(english)
        if not key or not HAN_CHARACTER.search(chinese) or key in seen:
            raise ValueError("缺少英文例句或中文译文，或例句重复。")
        seen.add(key)
        paragraphs.append(f"{english}  \n{chinese}")
    return "\n\n".join(paragraphs)


def display_note(markdown):
    """Simplify recognizable older generated notes without changing the stored text."""
    paragraphs = re.split(r"\n[ \t]*\n", markdown.strip())
    if len(paragraphs) == 3:
        quote_pairs = [paragraph.splitlines() for paragraph in paragraphs]
        if all(len(lines) == 2 and all(line.startswith("> ") for line in lines) for lines in quote_pairs):
            try:
                return format_examples((english[2:], chinese[2:]) for english, chinese in quote_pairs)
            except ValueError:
                pass

    lines = markdown.splitlines()
    if not any(LEGACY_CONFUSABLE.match(line) for line in lines):
        return markdown
    if not any(line.startswith("##") for line in lines):
        return markdown
    pairs = []
    seen = set()
    for index, line in enumerate(lines):
        match = LEGACY_EXAMPLE.match(line)
        if match is None or (index and LEGACY_CONFUSABLE.match(lines[index - 1])):
            continue
        english, chinese = match.groups()
        key = word_key(english)
        if key and key not in seen and HAN_CHARACTER.search(chinese):
            seen.add(key)
            pairs.append((english, chinese))
    return format_examples(pairs[:3]) if len(pairs) >= 2 else markdown
