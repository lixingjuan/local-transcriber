let current;

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id || sender.tab || message?.target !== "pronunciation-player") return;
  if (message.action === "stop") {
    if (current?.id === message.id) current.finish({ interrupted: true });
    return;
  }
  if (message.action !== "play") return;

  current?.finish({ interrupted: true });
  const mime = message.mime || "audio/wav";
  const audio = new Audio(`data:${mime};base64,${message.audio}`);
  const finish = (result = {}) => {
    if (current?.id !== message.id) return;
    current = undefined;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    reply(result);
  };
  current = { id: message.id, finish };
  audio.addEventListener("ended", () => finish(), { once: true });
  audio.addEventListener("error", () => finish({ error: "无法播放这段发音。" }), { once: true });
  audio.play().catch(() => finish({ error: "播放未开始，请点击发音按钮重试。" }));
  return true;
});
