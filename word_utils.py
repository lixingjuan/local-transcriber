"""Shared normalization for local dictionary lookups."""


def word_key(word: str) -> str:
    return " ".join(word.replace("_", " ").casefold().split())
