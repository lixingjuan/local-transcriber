(() => {
  let active;
  let docked = false;
  let bubbleSize;
  const isPanel = location.href === chrome.runtime.getURL("sidepanel.html");
  const styles = new CSSStyleSheet();
  styles.replaceSync(`
    :host { all: initial; ${isPanel
      ? "display: block; width: 100%;"
      : "position: fixed !important; z-index: 2147483647 !important;"} }
    *, *::before, *::after { box-sizing: border-box; }
    [hidden] { display: none !important; }
    section {
      color: #202821; background: #fcfcf8; border: 1px solid #cbd4ca;
      box-shadow: 0 8px 26px #15261d33; border-radius: 12px;
      width: min(540px, calc(100vw - 16px)); max-height: min(480px, calc(100dvh - 16px));
      overflow: auto; overscroll-behavior: contain; padding: 14px 16px; overflow-wrap: anywhere;
      font: 14px/1.5 system-ui, sans-serif;
    }
    ${isPanel ? "section { width: 100%; max-height: none; border: 0; border-radius: 0; box-shadow: none; }" : ""}
    header, .row { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 9px; }
    header { justify-content: space-between; }
    h2 { font: 700 22px/1.25 system-ui, sans-serif; margin: 0; min-width: 0; }
    .saved { color: #265838; }
    button {
      font: inherit; color: #265838; background: transparent; padding: 3px 6px;
      border: 1px solid transparent; border-radius: 5px; cursor: pointer;
    }
    button:hover, button:focus-visible, button[aria-pressed="true"] { background: #e6eee3; }
    button:focus-visible { outline: 2px solid currentColor; outline-offset: 1px; }
    button:disabled { opacity: .6; cursor: default; }
    .voices { margin-top: 6px; }
    .detail { border-top: 1px solid #dfe5dd; margin-top: 9px; padding-top: 6px; }
    p { margin: 4px 0; white-space: pre-wrap; }
    .pos, .muted { color: #526357; }
    blockquote {
      border-inline-start: 2px solid #9db59f; color: #42584a; padding-inline-start: 9px;
      margin: 9px 0 0; white-space: pre-wrap;
    }
    mark { background: #dcebd4; color: inherit; border-radius: 2px; }
    .status { color: #95372a; font-size: 13px; }
    .word-map { margin-top: 9px; }
    .word-map summary { cursor: pointer; }
    .word-map select { max-width: 100%; margin-top: 6px; font: inherit; }
    .map-scroll { overflow-x: auto; margin: 8px 0; }
    .branches { position: relative; min-width: 355px; }
    .branches svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
    .map-node { position: absolute; transform: translate(-50%, -50%); text-align: center; }
    .map-root { background: #435269; color: white; border-radius: 40px; padding: 14px 5px;
      width: 18%; font-weight: bold; }
    .map-group { font-size: 11px; border-radius: 14px; padding: 2px 4px; background: var(--tint); color: #26332d; }
    .map-leaf { width: 22%; line-height: 1.25; padding: 2px; }
    .map-leaf span, .map-leaf small { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
    .map-leaf small { color: inherit; opacity: .8; }
    .tools { display: flex; justify-content: flex-end; gap: 6px; font-size: 12px; }
    .grip { position: absolute; right: 0; bottom: 0; padding: 1px 5px; cursor: nwse-resize;
      touch-action: none; user-select: none; background: Canvas; border-radius: 5px; }
    section { padding-bottom: 24px; }
    .status:empty { display: none; }
    @media (prefers-color-scheme: dark) {
      section { color: #e9eee7; background: #202822; border-color: #505d50; }
      button, .saved { color: #b6dfbc; }
      button:hover, button:focus-visible, button[aria-pressed="true"] { background: #36493b; }
      .pos, .muted, blockquote { color: #bdcbbc; }
      .detail { border-color: #465346; }
      mark { background: #385743; }
      .status { color: #f7b3a5; }
    }
  `);

  async function request(kind, fields = {}) {
    let reply;
    try {
      reply = await chrome.runtime.sendMessage({ kind, ...fields });
    } catch {
      throw new Error("无法连接「存到声迹」，请刷新此网页后重试。");
    }
    if (!reply?.ok) throw new Error(reply?.error || "声迹查词失败，请重试。");
    return reply;
  }

  function element(tag, value = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function button(label, action) {
    const control = element("button", label);
    control.type = "button";
    control.addEventListener("click", (event) => {
      if (event.isTrusted && event.composedPath().includes(active?.host)) action();
    });
    return control;
  }

  function sentenceAt(range, word) {
    if (!range) return null;
    const owner = range.commonAncestorContainer;
    const parent = owner.nodeType === Node.ELEMENT_NODE ? owner : owner.parentElement;
    const block = parent?.closest("p, li, blockquote, h1, h2, h3, h4, h5, h6, td, dd, dt, div") || parent;
    if (!block || block === document.body || !block.contains(range.startContainer) ||
        !block.contains(range.endContainer)) return null;
    const surface = range.toString();
    const prefix = document.createRange();
    prefix.selectNodeContents(block);
    prefix.setEnd(range.startContainer, range.startOffset);
    const suffix = document.createRange();
    suffix.selectNodeContents(block);
    suffix.setStart(range.endContainer, range.endOffset);
    const left = prefix.toString().slice(-270);
    const right = suffix.toString().slice(0, 270);
    const text = left + surface + right;
    const sentence = new Intl.Segmenter("en", { granularity: "sentence" }).segment(text).containing(left.length);
    if (!sentence || normalizeEnglishWord(surface) !== word) return null;
    const offset = left.length - sentence.index;
    return {
      before: sentence.segment.slice(0, offset).replace(/\s+/g, " ").trimStart(),
      word: surface,
      after: sentence.segment.slice(offset + surface.length).replace(/\s+/g, " ").trimEnd(),
    };
  }

  function position(view) {
    const { anchor, host, panel } = view;
    if (isPanel) return;
    panel.style.width = `min(${bubbleSize?.width || 540}px, calc(100vw - 16px))`;
    panel.style.height = bubbleSize ? `${bubbleSize.height}px` : "";
    panel.style.borderRadius = "";
    if (view.fixed) {
      panel.style.maxHeight = "calc(100dvh - 16px)";
      host.style.setProperty("left", `${Math.max(8, Math.min(view.fixed.x, innerWidth - panel.offsetWidth - 8))}px`, "important");
      host.style.setProperty("top", `${Math.max(8, Math.min(view.fixed.y, innerHeight - panel.offsetHeight - 8))}px`, "important");
      return;
    }
    const box = anchor.range?.getBoundingClientRect();
    const x = box?.width ? box.left : anchor.x;
    const top = box?.height ? box.top : anchor.y - 8;
    const bottom = box?.height ? box.bottom : anchor.y + 8;
    if (box?.height && (bottom < 0 || top > innerHeight || box.right < 0 || box.left > innerWidth)) {
      closeBubble();
      return;
    }
    const below = bottom + 8;
    const spaceAbove = Math.max(0, top - 16);
    const spaceBelow = Math.max(0, innerHeight - below - 8);
    const useAbove = spaceAbove >= Math.min(panel.scrollHeight + 2, bubbleSize?.height || 480) || spaceAbove >= spaceBelow;
    panel.style.maxHeight = `${Math.min(bubbleSize?.height || 480, Math.max(64, useAbove ? spaceAbove : spaceBelow))}px`;
    const y = useAbove ? top - panel.offsetHeight - 8 : below;
    host.style.setProperty("left", `${Math.max(8, Math.min(x, innerWidth - panel.offsetWidth - 8))}px`, "important");
    host.style.setProperty("top", `${Math.max(8, Math.min(y, innerHeight - panel.offsetHeight - 8))}px`, "important");
  }

  function stopAudio(view) {
    const id = view.playbackId;
    view.playbackId = null;
    if (id) request("browser-audio-stop", { playbackId: id }).catch(() => {});
    for (const control of Object.values(view.voices)) control.setAttribute("aria-pressed", "false");
  }

  async function play(view, accents, manual = false) {
    if (manual) view.manuallyPlayed = true;
    stopAudio(view);
    view.audioStatus.textContent = "";
    for (const accent of accents) {
      const playbackId = Array.from(crypto.getRandomValues(new Uint32Array(4)), (n) => n.toString(16)).join("-");
      view.playbackId = playbackId;
      view.voices[accent].setAttribute("aria-pressed", "true");
      try {
        const reply = await request("browser-audio-play", { word: view.word, accent, playbackId });
        if (reply.interrupted) {
          if (view.playbackId === playbackId) stopAudio(view);
          return;
        }
      } catch (error) {
        if (view.playbackId === playbackId) {
          stopAudio(view);
          view.audioStatus.textContent = error.message;
          position(view);
        }
        return;
      }
      if (view.playbackId !== playbackId) return;
      view.voices[accent].setAttribute("aria-pressed", "false");
      view.playbackId = null;
    }
  }

  function closeBubble() {
    if (!active) return;
    stopAudio(active);
    clearTimeout(active.undoTimer);
    active.observer.disconnect();
    active.host.remove();
    active = null;
  }

  function showFavorite(view, result) {
    view.deadline = Date.now() + (result.undoMs || 0);
    if (view.result) Object.assign(view.result, result, { id: result.id, undoMs: result.undoMs });
    clearTimeout(view.undoTimer);
    view.undo.hidden = !result.id || !result.undoMs;
    view.id = view.undo.hidden ? null : result.id;
    if (view.id) {
      view.undoTimer = setTimeout(() => {
        view.id = null;
        view.undo.hidden = true;
        position(view);
      }, result.undoMs);
    }
    view.add.hidden = result.favorite;
    view.saved.hidden = !result.favorite;
    view.saved.textContent = result.duplicate && !view.id ? "★ 已在生词本" : "★ 已加入生词本";
    view.status.textContent = result.saveError || "";
  }

  async function saveFavorite(view, undo = false) {
    const control = undo ? view.undo : view.add;
    if (control.disabled || (undo && !view.id)) return;
    control.disabled = true;
    try {
      const result = await request(undo ? "browser-undo" : "browser-add", {
        ...view.fields, id: undo ? view.id : undefined,
      });
      if (active === view) {
        showFavorite(view, result);
        if (undo && !result.favorite) {
          view.status.textContent = "已撤销收录";
          if (view.host === document.activeElement) view.add.focus();
        }
      }
    } catch (error) {
      if (active === view) view.status.textContent = error.message;
    } finally {
      control.disabled = false;
    }
  }

  function definition(line) {
    const paragraph = element("p");
    const pos = line.match(/^([a-z]+(?:\.[a-z]+)*\.)\s*(.+)$/i);
    if (pos) paragraph.append(element("span", pos[1], "pos"), ` ${pos[2]}`);
    else paragraph.textContent = line;
    return paragraph;
  }

  function wordMap(word, senses) {
    const graph = element("details", "", "word-map");
    graph.open = true;
    graph.append(element("summary", "联想图谱"));
    const picker = element("select");
    picker.setAttribute("aria-label", "单词义项");
    for (const sense of senses) picker.add(new Option(sense.label));
    if (senses.length > 1) graph.append(picker);
    const tree = element("div", "", "branches");
    const scroll = element("div", "", "map-scroll");
    const gloss = element("p", "", "muted");
    scroll.append(tree);
    graph.append(scroll, gloss);
    const styles = {
      similar: ["近义词", "#c5b48c"], antonym: ["反义词", "#cdb4b2"], phrase: ["短语", "#aebfd0"],
      family: ["词族", "#a9cdb8"], spelling: ["形近词", "#ccb6e0"],
    };
    function draw() {
      const sense = senses[picker.selectedIndex];
      const groups = Object.entries(sense.groups).sort((a, b) => b[1].length - a[1].length);
      const sides = [[], []], heights = [0, 0];
      for (const group of groups) {
        const side = heights[0] <= heights[1] ? 0 : 1;
        sides[side].push(group);
        heights[side] += group[1].length * 40 + 12;
      }
      const height = Math.max(88, ...heights);
      tree.style.height = `${height}px`;
      const ns = "http://www.w3.org/2000/svg";
      const lines = document.createElementNS(ns, "svg");
      lines.setAttribute("viewBox", `0 0 100 ${height}`);
      lines.setAttribute("preserveAspectRatio", "none");
      lines.setAttribute("aria-hidden", "true");
      tree.replaceChildren(lines);
      function place(node, x, y) {
        node.classList.add("map-node");
        node.style.left = `${x}%`;
        node.style.top = `${y}px`;
        tree.append(node);
      }
      function connect(x, y, end, row, color) {
        const path = document.createElementNS(ns, "path");
        const mid = (x + end) / 2;
        path.setAttribute("d", `M${x} ${y} C${mid} ${y} ${mid} ${row} ${end} ${row}`);
        path.setAttribute("stroke", color);
        path.setAttribute("vector-effect", "non-scaling-stroke");
        path.setAttribute("fill", "none");
        lines.append(path);
      }
      place(element("strong", word, "map-root"), 50, height / 2);
      gloss.textContent = sense.label;
      sides.forEach((side, index) => {
        const flip = x => index ? 100 - x : x;
        let y = (height - heights[index]) / 2 + 20;
        for (const [kind, nodes] of side) {
          const [name, color] = styles[kind] || [kind, "#b7c8b9"];
          const middle = y + (nodes.length - 1) * 20;
          connect(50, height / 2, flip(33), middle, color);
          const badge = element("span", name, "map-group");
          badge.style.setProperty("--tint", color);
          place(badge, flip(33), middle);
          for (const [label, meaning] of nodes) {
            connect(flip(33), middle, flip(22), y, color);
            const leaf = button("", () => { gloss.textContent = `${label} · ${meaning || "暂无释义"}`; });
            leaf.classList.add("map-leaf");
            leaf.title = `${label} · ${meaning}`;
            leaf.append(element("span", label), element("small", meaning));
            place(leaf, flip(11), y);
            y += 40;
          }
          y += 12;
        }
      });
    }
    picker.addEventListener("change", draw);
    draw();
    return graph;
  }

  async function lookupWord(word, anchor, record = null) {
    closeBubble();
    const excerpt = record?.excerpt || sentenceAt(anchor.range, word);
    const fields = record?.fields || {
      word, title: document.title, sentence: excerpt ? excerpt.before + excerpt.word + excerpt.after : "",
    };
    const surface = record?.surface || anchor.range?.toString().trim() || word;
    if (!isPanel && docked) {
      try {
        await request("open-lookup-panel", { record: { fields, excerpt, surface } });
        return;
      } catch {
        docked = false;
      }
    }
    const host = element("div");
    const shadow = host.attachShadow({ mode: "closed" });
    shadow.adoptedStyleSheets = [styles];
    const panel = element("section");
    panel.setAttribute("role", "region");
    panel.setAttribute("aria-label", `查词 · ${surface || word}`);
    const header = element("header");
    const favoriteBar = element("div", "", "row");
    const saving = element("span", "收录中…", "muted");
    const saved = element("span", "", "saved");
    const add = button("☆ 加入生词本", () => saveFavorite(view));
    const undo = button("撤销", () => saveFavorite(view, true));
    add.hidden = undo.hidden = saved.hidden = true;
    favoriteBar.append(saving, saved, undo, add);
    header.append(element("h2", surface || word), favoriteBar);
    const voiceBar = element("div", "", "row voices");
    const voices = {
      "en-GB": button("🔊 英音", () => play(view, ["en-GB"], true)),
      "en-US": button("🔊 美音", () => play(view, ["en-US"], true)),
    };
    for (const control of Object.values(voices)) control.setAttribute("aria-pressed", "false");
    const phonetic = element("span", "", "muted");
    voiceBar.append(...Object.values(voices), phonetic);

    const main = element("div", "", "detail");
    const loading = element("p", "正在查询声迹词库…", "muted");
    loading.setAttribute("role", "status");
    main.append(loading);
    const status = element("p", "", "status");
    const audioStatus = element("p", "", "status");
    for (const line of [status, audioStatus]) line.setAttribute("role", "status");
    const toolbar = element("div", "", "tools");
    const mode = button(isPanel ? "切换为气泡" : "在侧边栏打开", async () => {
      try {
        if (isPanel) {
          await request("use-bubble");
          window.close();
        } else {
          await request("open-lookup-panel", {
            choose: true, record: { fields, excerpt, surface, result: view.result, deadline: view.deadline },
          });
          if (active === view) closeBubble();
        }
      } catch (error) {
        status.textContent = error.message;
      }
    });
    mode.disabled = !isPanel;
    toolbar.append(mode, button("关闭", isPanel ? () => window.close() : closeBubble));
    panel.append(toolbar, header, voiceBar, main, status, audioStatus);
    if (excerpt) {
      const original = element("blockquote");
      original.append(excerpt.before, element("mark", excerpt.word), excerpt.after);
      panel.append(original);
    }
    const grip = element("div", "◢", "grip");
    grip.title = "拖动调整大小";
    shadow.append(panel);
    if (!isPanel) shadow.append(grip);
    grip.addEventListener("pointerdown", event => {
      if (!event.isTrusted || event.button !== 0) return;
      event.preventDefault();
      const bounds = panel.getBoundingClientRect();
      view.fixed = { x: bounds.left, y: bounds.top };
      const startX = event.clientX, startY = event.clientY;
      grip.setPointerCapture(event.pointerId);
      function move(e) {
        bubbleSize = {
          width: Math.min(innerWidth - 16, Math.max(240, bounds.width + e.clientX - startX)),
          height: Math.min(innerHeight - 16, Math.max(130, bounds.height + e.clientY - startY)),
        };
        position(view);
      }
      grip.addEventListener("pointermove", move);
      grip.addEventListener("lostpointercapture", () => grip.removeEventListener("pointermove", move), { once: true });
    });
    const observer = new ResizeObserver(() => {
      if (active === view) position(view);
    });
    const view = {
      word, anchor, host, panel, mode, grip, voices, status, audioStatus, add, undo, saved, observer,
      fields,
    };
    active = view;
    (isPanel ? document.body : document.documentElement).append(host);
    if (!isPanel) observer.observe(panel);
    position(view);

    try {
      const result = record?.result ? { ...record.result, autoplay: false, undoMs: Math.max(0, record.deadline - Date.now()) } : await request("browser-lookup", view.fields);
      if (active !== view) return;
      mode.disabled = false;
      view.result = result;
      position(view);
      showFavorite(view, result);
      main.replaceChildren();
      for (const [accent, label] of [["en-GB", "英音"], ["en-US", "美音"]]) {
        const ipa = result.accents?.[accent];
        if (ipa) voices[accent].textContent = `🔊 ${label}  ${ipa}`;
      }
      if (!result.accents?.["en-GB"] || !result.accents?.["en-US"]) phonetic.textContent = result.phonetic || "";
      if (result.lemmas?.length) main.append(element("p", `原形：${result.lemmas.join("、")}`, "muted"));
      const lines = result.definitions || [];
      if (result.partsOfSpeech?.length && !lines.slice(0, 3).some((line) => /^[a-z]+(?:\.[a-z]+)*\./i.test(line))) {
        main.append(element("p", result.partsOfSpeech.map((pos) => `${pos}.`).join(" · "), "muted"));
      }
      const definitions = lines.map(definition);
      main.append(...definitions.slice(0, 3));
      if (definitions.length > 3) {
        const extra = element("details");
        extra.append(element("summary", "更多释义"), ...definitions.slice(3));
        main.append(extra);
      }
      if (result.wordMap?.length) main.append(wordMap(word, result.wordMap));
      if (result.lookupStatus) main.append(element("p", result.lookupStatus, "muted"));
      if (result.autoplay && !view.playbackId && !view.manuallyPlayed) play(view, ["en-GB", "en-US"]);
    } catch (error) {
      if (active === view) {
        main.replaceChildren(element("p", error.message, "status"));
        add.hidden = false;
      }
    } finally {
      saving.hidden = true;
    }
  }

  if (isPanel) {
    chrome.windows.getCurrent().then(async win => {
      const key = `lookupPanel:${win.id}`;
      let last;
      function display(record) {
        if (!record || record.stamp === last) return;
        last = record.stamp;
        document.getElementById("empty").hidden = true;
        record.fields.url = record.url;
        lookupWord(record.fields.word, {}, record);
      }
      chrome.storage.onChanged.addListener((changes, area) => {
        if (area === "session" && changes[key]) display(changes[key].newValue);
      });
      const stored = await chrome.storage.session.get(key);
      if (last === undefined) display(stored[key]);
    });
    window.addEventListener("pagehide", closeBubble);
    return;
  }
  request("lookup-preference").then(result => { docked = result.lookupDocked === true; }).catch(() => {});
  chrome.runtime.onMessage.addListener(message => {
    if (message.kind === "lookup-mode") docked = message.docked;
  });

  document.addEventListener("pointerdown", (event) => {
    if (active && !docked && !event.composedPath().includes(active.host)) closeBubble();
  }, true);
  document.addEventListener("keydown", (event) => {
    if (active && event.key === "Escape" && event.isTrusted) {
      event.preventDefault();
      event.stopPropagation();
      closeBubble();
    }
  }, true);
  window.addEventListener("scroll", () => { if (active) position(active); }, { capture: true, passive: true });
  window.addEventListener("resize", () => { if (active) position(active); });
  window.addEventListener("pagehide", closeBubble);

  function canCapture(event) {
    return !event.composedPath().includes(active?.host) && event.isTrusted && event.button === 0 && !event.shiftKey && !event.ctrlKey && !event.metaKey &&
      document.designMode !== "on" && !event.composedPath().some((node) => node instanceof HTMLElement &&
        (node.isContentEditable || node.matches("input, textarea, select, button, [role=textbox]")));
  }

  function linkedWord(link, x, y) {
    const position = document.caretPositionFromPoint?.(x, y);
    const caret = position ? null : document.caretRangeFromPoint?.(x, y);
    const node = position?.offsetNode ?? caret?.startContainer;
    const offset = position?.offset ?? caret?.startOffset;
    if (node?.nodeType !== Node.TEXT_NODE || !link.contains(node)) return null;

    for (const match of node.textContent.matchAll(/[\p{L}\p{M}\p{N}]+(?:['’-][\p{L}\p{M}\p{N}]+)*/gu)) {
      const end = match.index + match[0].length;
      if (offset < match.index || offset > end) continue;
      const range = document.createRange();
      range.setStart(node, match.index);
      range.setEnd(node, end);
      if (Array.from(range.getClientRects()).some((rect) =>
        x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom)) {
        const word = normalizeEnglishWord(match[0]);
        return word ? { word, range } : null;
      }
    }
    return null;
  }

  document.addEventListener("dblclick", (event) => {
    if (!canCapture(event) || event.altKey) return;
    const selection = document.getSelection();
    const word = normalizeEnglishWord(selection?.toString() || "");
    if (!word) return;
    const range = selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null;
    return lookupWord(word, { x: event.clientX, y: event.clientY, range });
  }, { capture: true });

  window.addEventListener("click", (event) => {
    if (!event.altKey || !event.cancelable || !canCapture(event)) return;
    const link = event.composedPath().find((node) => node instanceof HTMLAnchorElement && node.hasAttribute("href"));
    if (!link) return;
    const { clientX: x, clientY: y } = event;
    const hit = linkedWord(link, x, y);
    if (!hit) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    return lookupWord(hit.word, { x, y, range: hit.range });
  }, { capture: true });
})();
