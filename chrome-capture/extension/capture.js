importScripts("word-normalization.js");

const shengjiMenu = "save-to-shengji";
const inboxMenu = "save-to-inbox";
const wordMenu = "save-to-wordbook";
const host = "com.local.shengji.capture";
const syncAlarm = "shengji-eudic-sync";
const api = "https://api.frdic.com/api/open/v1/studylist/";
let syncWork;
let settingsWork = Promise.resolve();
let openingAudioPage;
let playback;

// The authorization stays in extension pages and the worker.
const restrictStorage = chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

chrome.runtime.onInstalled.addListener(() => {
  const contexts = ["selection"];
  const documentUrlPatterns = ["http://*/*", "https://*/*"];
  chrome.contextMenus.removeAll(() => {
    if (chrome.runtime.lastError) return;
    chrome.contextMenus.create({
      id: shengjiMenu,
      title: "存到声迹",
      contexts,
      documentUrlPatterns,
    }, () => {
      if (chrome.runtime.lastError) return;
      chrome.contextMenus.create({
        id: inboxMenu, parentId: shengjiMenu, title: "存到待整理", contexts,
      });
      chrome.contextMenus.create({
        id: wordMenu, parentId: shengjiMenu, title: "存到生词本", contexts,
      });
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info) => {
  if (![inboxMenu, wordMenu].includes(info.menuItemId) || !info.selectionText?.trim()) return;

  let failure;
  let success;
  try {
    if (info.menuItemId === wordMenu) {
      const word = normalizeEnglishWord(info.selectionText);
      if (!word) throw new Error("请只选中一个英文单词，再存到生词本。");
      const reply = await native("browser-add", { word, url: info.frameUrl || info.pageUrl });
      if (!reply.favorite) throw new Error(reply.saveError);
      success = reply.duplicate ? `「${word}」已在生词本` : `「${word}」已加入声迹生词本`;
    } else {
      await native(null, {
        text: info.selectionText,
        source: info.frameUrl || info.pageUrl || "",
      });
      success = "已保存到待整理.md";
    }
  } catch (error) {
    failure = error.message;
  }

  await chrome.action.setBadgeBackgroundColor({ color: failure ? "#B42318" : "#12736B" });
  await chrome.action.setBadgeText({ text: failure ? "!" : "✓" });
  await chrome.action.setTitle({ title: failure || success });
});

async function native(operation, fields = {}) {
  let reply;
  try {
    reply = await chrome.runtime.sendNativeMessage(host, operation ? { operation, ...fields } : fields);
  } catch {
    throw new Error("无法连接声迹助手，请重新运行 Mac 安装命令。");
  }
  if (!reply?.ok) {
    const error = reply?.error;
    throw new Error(operation && error === "请先选中一段文字。"
      ? "请更新 Mac 端声迹助手。"
      : error || "操作失败，请重试。");
  }
  return reply;
}

async function prepareAudioPage() {
  const url = "audio.html";
  if ((await chrome.runtime.getContexts({
    contextTypes: ["OFFSCREEN_DOCUMENT"], documentUrls: [chrome.runtime.getURL(url)],
  })).length) return;
  openingAudioPage ??= chrome.offscreen.createDocument({
    url, reasons: ["AUDIO_PLAYBACK"], justification: "在网页查词时播放声迹的英语发音",
  }).finally(() => { openingAudioPage = undefined; });
  await openingAudioPage;
}

async function playWord(message, sender) {
  const key = sender.documentId || `${sender.tab?.id}:${sender.frameId}`;
  const id = message.playbackId;
  if (typeof id !== "string" || id.length > 64) throw new Error("无效的发音请求。");
  if (message.kind === "browser-audio-stop") {
    if (playback?.key === key && playback.id === id) {
      playback = undefined;
      await stopAudioPage(id);
    }
    return;
  }
  const previous = playback;
  const turn = { key, id };
  playback = turn;
  if (previous) await stopAudioPage(previous.id);
  try {
    const sound = await native("browser-audio", { word: message.word, accent: message.accent });
    if (playback !== turn) return { interrupted: true };
    await prepareAudioPage();
    if (playback !== turn) return { interrupted: true };
    const result = await chrome.runtime.sendMessage({
      target: "pronunciation-player", action: "play", id, audio: sound.audio, mime: sound.mime,
    });
    if (result?.error) throw new Error(result.error);
    return { interrupted: result?.interrupted || playback !== turn };
  } finally {
    if (playback === turn) playback = undefined;
  }
}

function stopAudioPage(id) {
  return chrome.runtime.sendMessage({ target: "pronunciation-player", action: "stop", id }).catch(() => {});
}

async function eudic(path, token, body) {
  let response;
  try {
    response = await fetch(api + path, {
      method: body ? "POST" : "GET",
      headers: { Authorization: token, ...(body && { "Content-Type": "application/json" }) },
      body: body ? JSON.stringify(body) : undefined,
      credentials: "omit",
      redirect: "error",
      signal: AbortSignal.timeout(10000),
    });
  } catch {
    throw new Error("无法连接欧路，请检查网络后重试。");
  }
  if (response.status !== (body ? 201 : 200)) {
    const message = {
      400: "欧路拒绝了请求，请重新确认目标生词本。",
      401: "欧路授权无效或已过期，请重新配置授权。",
      403: "欧路暂时限制了请求，请稍后再试。",
      429: "欧路暂时限制了请求，请稍后再试。",
    }[response.status];
    throw Object.assign(new Error(message || `欧路请求失败（${response.status}）。`), { status: response.status });
  }
  return response.json();
}

async function getCategories(token) {
  if (typeof token !== "string" || !token.trim() || token.length > 1024 || /[^\x20-\x7e]/.test(token)) {
    throw new Error("请输入欧路网页提供的完整授权信息。");
  }
  const { data } = await eudic("category?language=en", token);
  if (!Array.isArray(data)) throw new Error("欧路未返回生词本列表。");
  return data.filter(({ id, name }) => typeof id === "string" && typeof name === "string");
}

async function ensureAlarm() {
  const { eudicConfig } = await chrome.storage.local.get("eudicConfig");
  if (!eudicConfig) return;
  if (!await chrome.alarms.get(syncAlarm)) {
    await chrome.alarms.create(syncAlarm, { periodInMinutes: 1 });
  }
}

async function sync(manual) {
  const { eudicConfig, syncStatus } = await chrome.storage.local.get(["eudicConfig", "syncStatus"]);
  if (!eudicConfig) throw new Error("请先配置欧路同步。");
  if (!manual && (syncStatus?.reconnect || syncStatus?.retryAt > Date.now())) return;

  const { target, token, category } = eudicConfig;
  try {
    const { words, pending } = await native("word-pending", { target });
    if (words.length) {
      // This documented compatibility field preserves stars on existing collections.
      await eudic("words", token, {
        language: "en",
        category_id: category.id,
        words: words.map(({ word }) => word),
      });
      await native("word-synced", { target, ids: words.flatMap(({ id, ids }) => ids || [id]) });
    }
    const remaining = pending - words.length;
    const status = {
      message: remaining ? `还有 ${remaining} 个词待同步，插件会继续处理。` : "生词本已同步。",
      ...(words.length && { lastSync: Date.now() }),
    };
    await chrome.storage.local.set({ syncStatus: { lastSync: syncStatus?.lastSync, ...status } });
    return status;
  } catch (error) {
    const failures = (syncStatus?.failures || 0) + 1;
    const delay = [403, 429].includes(error.status) ? 60 : Math.min(2 ** failures, 60);
    const status = {
      message: error.message,
      lastSync: syncStatus?.lastSync,
      failures,
      retryAt: Date.now() + delay * 60000,
      reconnect: error.status === 401,
    };
    await chrome.storage.local.set({ syncStatus: status });
    return status;
  }
}

function startSync(manual = false) {
  if (!syncWork) syncWork = settingsWork.then(() => sync(manual)).finally(() => { syncWork = undefined; });
  return syncWork;
}

function changeSettings(apply) {
  const running = syncWork;
  const change = settingsWork.then(async () => {
    await running?.catch(() => {});
    return apply();
  });
  settingsWork = change.catch(() => {});
  return change;
}

async function options(message) {
  switch (message.kind) {
    case "settings": {
      const { eudicConfig, syncStatus, lookupAutoplay } = await chrome.storage.local.get(
        ["eudicConfig", "syncStatus", "lookupAutoplay"],
      );
      const local = await native("word-pending", { target: eudicConfig?.target || "0".repeat(32) })
        .catch((error) => ({ error: error.message }));
      return { category: eudicConfig?.category, syncStatus, local, autoplay: lookupAutoplay !== false };
    }
    case "lookup-autoplay":
      await chrome.storage.local.set({ lookupAutoplay: message.enabled === true });
      return {};
    case "categories":
      return { categories: await getCategories(message.token) };
    case "connect":
      return changeSettings(async () => {
        const token = message.token;
        const category = (await getCategories(token)).find(({ id }) => id === message.categoryId);
        if (!category) throw new Error("请选择有效的欧路生词本。");
        const { eudicConfig } = await chrome.storage.local.get("eudicConfig");
        const target = eudicConfig?.token === token && eudicConfig.category.id === category.id
          ? eudicConfig.target : crypto.randomUUID().replaceAll("-", "");
        await chrome.storage.local.set({ eudicConfig: { token, category, target }, syncStatus: {} });
        await ensureAlarm();
        return { category };
      });
    case "disconnect":
      return changeSettings(async () => {
        await chrome.alarms.clear(syncAlarm);
        await chrome.storage.local.remove(["eudicConfig", "syncStatus"]);
      });
    case "sync-now":
      return { syncStatus: await startSync(true) };
    default:
      throw new Error("无法识别设置操作。");
  }
}

async function setLookupMode(docked) {
  await chrome.storage.local.set({ lookupDocked: docked });
  const tabs = await chrome.tabs.query({});
  await Promise.allSettled(tabs.map(tab => chrome.tabs.sendMessage(tab.id, { kind: "lookup-mode", docked })));
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (!message || sender.id !== chrome.runtime.id) return;
  const isSettings = sender.url === chrome.runtime.getURL("options.html");
  const isNotebookView = sender.url?.split(/[?#]/, 1)[0] === chrome.runtime.getURL("popup.html");
  const isWebPage = typeof sender.tab?.id === "number" && /^https?:\/\//.test(sender.url || "");
  const isPanel = sender.url === chrome.runtime.getURL("sidepanel.html");
  if (isWebPage && message.kind === "open-lookup-panel") {
    // open() needs the original click gesture, before any asynchronous storage access.
    const windowId = sender.tab.windowId;
    chrome.sidePanel.open({ windowId }).then(async () => {
      const record = { ...message.record, url: sender.url, stamp: Date.now() };
      await chrome.storage.session.set({ [`lookupPanel:${windowId}`]: record });
      if (message.choose) await setLookupMode(true);
      reply({ ok: true });
    }).catch(error => reply({ ok: false, error: error.message }));
    return true;
  }
  let handle;
  if (isSettings) handle = () => options(message);
  else if (isNotebookView && message.kind === "list-local") {
    handle = () => native("list-local", { kind: message.view, offset: message.offset, sort: message.sort });
  } else if (isWebPage && message.kind === "lookup-preference") {
    handle = () => chrome.storage.local.get("lookupDocked");
  } else if (isPanel && message.kind === "use-bubble") {
    handle = () => setLookupMode(false);
  } else if ((isWebPage || isPanel) && ["browser-lookup", "browser-add", "browser-undo"].includes(message.kind)) {
    handle = async () => {
      const { lookupAutoplay, lookupDocked } = await chrome.storage.local.get(["lookupAutoplay", "lookupDocked"]);
      const result = await native(message.kind, {
        word: message.word, id: message.id, title: message.title, sentence: message.sentence, url: isPanel ? message.url : sender.url,
      });
      return { ...result, autoplay: lookupAutoplay !== false, docked: lookupDocked === true };
    };
  } else if ((isWebPage || isPanel) && ["browser-audio-play", "browser-audio-stop"].includes(message.kind)) {
    handle = () => playWord(message, sender);
  } else return;

  restrictStorage.then(handle)
    .then((value) => reply({ ...value, ok: true }), (error) => reply({ ok: false, error: error.message }));
  return true;
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === syncAlarm) restrictStorage.then(() => startSync()).catch(() => {});
});
chrome.runtime.onStartup.addListener(() => restrictStorage.then(ensureAlarm));
chrome.runtime.onInstalled.addListener(() => restrictStorage.then(ensureAlarm));
