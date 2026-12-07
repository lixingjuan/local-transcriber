const menuID = "save-to-shengji";
const host = "com.local.shengji.capture";

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: menuID,
    title: "存到声迹",
    contexts: ["selection"],
    documentUrlPatterns: ["http://*/*", "https://*/*"],
  });
});

chrome.contextMenus.onClicked.addListener(async (info) => {
  if (info.menuItemId !== menuID || !info.selectionText?.trim()) return;

  let failure;
  try {
    const reply = await chrome.runtime.sendNativeMessage(host, {
      text: info.selectionText,
      source: info.frameUrl || info.pageUrl || "",
    });
    if (!reply?.ok) failure = reply?.error || "未能保存，请重试。";
  } catch {
    failure = "无法连接声迹摘录助手，请检查 Mac 端安装。";
  }

  await chrome.action.setBadgeBackgroundColor({ color: failure ? "#B42318" : "#12736B" });
  await chrome.action.setBadgeText({ text: failure ? "!" : "✓" });
  await chrome.action.setTitle({ title: failure || "已保存到待整理.md" });
});
