const panel = document.getElementById("panel");
const entries = document.getElementById("entries");
const status = document.getElementById("status");
const more = document.getElementById("more");
const openPage = document.getElementById("open-page");
const sortControl = document.getElementById("sort-control");
const wordSort = document.getElementById("word-sort");
const buttons = document.querySelectorAll("button[data-view]");
const date = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "short", day: "numeric" });
const params = new URLSearchParams(location.search);
const fullPage = params.get("layout") === "page";
let view = fullPage && params.get("view") === "inbox" ? "inbox" : "words";
wordSort.value = params.get("sort") === "alphabetical" ? "alphabetical" : "newest";
let next = null;
let requestId = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function renderEntry(item) {
  const row = document.createElement("li");
  if (view === "words") {
    row.className = "word";
    const added = new Date(item.added);
    const timestamp = element("time", date.format(added), "metadata");
    timestamp.dateTime = added.toISOString();
    row.append(element("strong", item.word), timestamp);
    return row;
  }

  const metadata = [item.date, item.time].filter(Boolean).join(" ");
  if (metadata || item.host || item.continued) {
    const label = element("div", item.continued ? [metadata, "续"].filter(Boolean).join(" · ") : metadata, "metadata");
    if (item.host && /^https?:\/\//.test(item.url || "")) {
      const link = element("a", item.host);
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      if (label.textContent) label.append(" · ");
      label.append(link);
    }
    row.append(label);
  }
  row.append(element("p", item.text, "body"));
  return row;
}

async function load(offset = 0) {
  const current = ++requestId;
  more.hidden = true;
  status.textContent = "正在读取本地笔记…";
  try {
    const reply = await chrome.runtime.sendMessage({ kind: "list-local", view, offset, sort: wordSort.value });
    if (current !== requestId) return;
    if (!reply?.ok) throw new Error(reply?.error || "读取失败，请重试。");
    const words = view === "words";
    entries.append(...reply.items.map(renderEntry));
    status.textContent = reply.total ? (words ? `${reply.total} 个词` : `${reply.total} 条记录`) :
      (words ? "还没有生词。双击英文单词，或选中后右键「存到生词本」。" : "还没有摘录。选中文字后，右键「存到待整理」。");
    next = reply.next;
    more.textContent = words && wordSort.value === "alphabetical" ? "加载更多" : "查看更早";
  } catch (error) {
    if (current !== requestId) return;
    status.textContent = error.message;
    next = offset;
    more.textContent = "重试";
  }
  more.hidden = next == null;
}

function updateNavigation() {
  for (const button of buttons) {
    const active = button.dataset.view === view;
    button.setAttribute("aria-pressed", String(active));
    if (active) {
      entries.setAttribute("aria-label", button.textContent);
      if (fullPage) document.title = `${button.textContent} · 存到声迹`;
    }
  }
  sortControl.hidden = view !== "words";
  openPage.href = `popup.html?layout=page&view=${view}&sort=${wordSort.value}`;
}

if (fullPage) {
  document.body.classList.add("full-page");
  openPage.hidden = true;
}

function reloadList() {
  updateNavigation();
  entries.replaceChildren();
  if (fullPage) {
    history.replaceState(null, "", openPage.href);
    window.scrollTo(0, 0);
  } else {
    panel.scrollTop = 0;
  }
  load();
}

for (const button of buttons) {
  button.addEventListener("click", () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view;
    reloadList();
  });
}
wordSort.addEventListener("change", reloadList);
more.addEventListener("click", () => { if (next != null) load(next); });
document.getElementById("settings").addEventListener("click", () => chrome.runtime.openOptionsPage());

updateNavigation();
load();
