const byId = (id) => document.getElementById(id);
const token = byId("token");
const pick = byId("pick");
const category = byId("category");
const result = byId("result");
const autoplay = byId("autoplay");
let busy = false;

async function request(kind, fields = {}) {
  const reply = await chrome.runtime.sendMessage({ kind, ...fields });
  if (!reply?.ok) throw new Error(reply?.error || "无法连接「存到声迹」。");
  return reply;
}

async function refresh() {
  const settings = await request("settings");
  autoplay.checked = settings.autoplay;
  autoplay.disabled = false;
  byId("local").textContent = settings.local.error || `本地已收录 ${settings.local.total} 个词。`;
  byId("connection").textContent = settings.category
    ? `已连接「${settings.category.name}」 · ${settings.local.pending ?? "—"} 个词待同步`
    : "尚未连接。本地收词可以独立使用。";
  byId("controls").hidden = !settings.category;
  if (!busy) result.textContent = settings.syncStatus?.message || "";
}

async function run(action) {
  if (busy) return;
  busy = true;
  for (const button of document.querySelectorAll("button")) button.disabled = true;
  result.textContent = "处理中…";
  try {
    result.textContent = await action();
  } catch (error) {
    result.textContent = error.message;
  } finally {
    busy = false;
    for (const button of document.querySelectorAll("button")) button.disabled = false;
  }
}

token.addEventListener("input", () => {
  pick.hidden = true;
  category.replaceChildren();
});

byId("load").addEventListener("click", () => {
  if (!token.reportValidity()) return;
  run(async () => {
    const requestedToken = token.value.trim();
    const { categories } = await request("categories", { token: requestedToken });
    if (token.value.trim() !== requestedToken) return "授权信息已更改，请重新读取。";
    category.replaceChildren(new Option("请选择", "", true, true));
    for (const { id, name } of categories) category.append(new Option(name, id));
    pick.hidden = !categories.length;
    return categories.length ? "" : "此账号没有英语生词本。";
  });
});

byId("connect").addEventListener("submit", (event) => {
  event.preventDefault();
  if (pick.hidden || !category.value) return;
  run(async () => {
    await request("connect", { token: token.value.trim(), categoryId: category.value });
    token.value = "";
    pick.hidden = true;
    category.replaceChildren();
    await refresh();
    return "自动同步已启用。";
  });
});

byId("sync").addEventListener("click", () => run(async () => {
  const { syncStatus } = await request("sync-now");
  await refresh();
  return syncStatus?.message || "同步正在运行。";
}));

byId("disconnect").addEventListener("click", () => run(async () => {
  await request("disconnect");
  await refresh();
  return "已断开欧路同步。";
}));
autoplay.addEventListener("change", async () => {
  autoplay.disabled = true;
  try {
    await request("lookup-autoplay", { enabled: autoplay.checked });
  } catch (error) {
    autoplay.checked = !autoplay.checked;
    result.textContent = error.message;
  } finally {
    autoplay.disabled = false;
  }
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (!busy && area === "local" && changes.syncStatus) {
    refresh().catch((error) => { result.textContent = error.message; });
  }
});
refresh().catch((error) => { result.textContent = error.message; });
