function normalizeEnglishWord(text) {
  const word = text.trim().replaceAll("’", "'").toLowerCase();
  return word.length <= 64 && /^[a-z]+(?:['-][a-z]+)*$/.test(word) ? word : null;
}
