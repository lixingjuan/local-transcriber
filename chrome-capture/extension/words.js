(() => {
  let toast;

  function showToast({ x, y, range }, message, { action, error = false } = {}) {
    toast?.remove();
    const container = document.createElement("div");
    toast = container;
    const shadow = container.attachShadow({ mode: "closed" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
      :host { all: initial; position: fixed; z-index: 2147483647; }
      div { display: flex; align-items: center; max-width: min(340px, 85vw);
        font: 12px/1.5 system-ui, sans-serif; color: #555d57; }
      .receipt [role=status] { position: absolute; width: 1px; height: 1px; clip-path: inset(50%); overflow: hidden; }
      button { font: inherit; color: inherit; background: transparent; cursor: pointer; opacity: .74;
        border: 0; border-radius: 4px; min-width: 36px; min-height: 24px; padding: 0 3px; white-space: nowrap; }
      .check { font-size: 13px; }
      .undo-label, button:is(:hover, :focus-visible) .check { display: none; }
      button:is(:hover, :focus-visible) { background: #f0f1f0; opacity: 1; }
      button:is(:hover, :focus-visible) .undo-label { display: inline; }
      @media (prefers-color-scheme: dark) {
        div { color: #d4dad5; }
        button:is(:hover, :focus-visible) { background: #292d2a; }
      }
      div.error { color: #fff; background: #843628; border-radius: 5px; padding: 6px 9px; }
    `);
    shadow.adoptedStyleSheets = [sheet];
    const panel = document.createElement("div");
    if (error) panel.className = "error";
    if (action) panel.className = "receipt";
    const label = document.createElement("span");
    label.setAttribute("role", "status");
    label.textContent = message;
    panel.append(label);
    if (action) {
      const undo = document.createElement("button");
      undo.type = "button";
      undo.setAttribute("aria-label", "撤销收词");
      const check = document.createElement("span");
      check.className = "check";
      check.textContent = "✓";
      const undoLabel = document.createElement("span");
      undoLabel.className = "undo-label";
      undoLabel.textContent = "撤销";
      undo.append(check, undoLabel);
      undo.addEventListener("click", (event) => {
        if (!event.isTrusted) return;
        event.stopPropagation();
        undo.disabled = true;
        action();
      });
      panel.append(undo);
    }
    shadow.append(panel);
    document.documentElement.append(container);
    const { width, height } = panel.getBoundingClientRect();
    container.style.setProperty("left", `${Math.max(0, Math.min(x, innerWidth - width - 8))}px`, "important");
    const wordBounds = range?.getBoundingClientRect();
    const wordTop = wordBounds?.height ? wordBounds.top : y - 10;
    const wordBottom = wordBounds?.height ? wordBounds.bottom : y + 10;
    const gap = 12;
    const below = wordBottom + gap;
    const top = below + height <= innerHeight - 8 ? below : wordTop - height - gap;
    container.style.setProperty("top", `${Math.max(0, top)}px`, "important");
    const remove = () => container.remove();
    const timeout = setTimeout(remove, error ? 3800 : action ? 2500 : 1600);
    if (action) {
      let extended = false;
      const giveTimeToUndo = () => {
        if (extended) return;
        extended = true;
        clearTimeout(timeout);
        setTimeout(remove, 4500);
      };
      panel.addEventListener("pointerenter", giveTimeToUndo);
      panel.addEventListener("focusin", giveTimeToUndo);
    }
  }

  async function request(message) {
    let reply;
    try {
      reply = await chrome.runtime.sendMessage(message);
    } catch {
      throw new Error("无法连接「存到声迹」，请刷新此网页后重试。");
    }
    if (!reply?.ok) throw new Error(reply?.error || "生词本操作失败，请重试。");
    return reply;
  }

  function canCapture(event) {
    return event.isTrusted && event.button === 0 && !event.shiftKey && !event.ctrlKey && !event.metaKey &&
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

  async function saveWord(word, anchor) {
    try {
      const reply = await request({ kind: "word-add", word });
      if (reply.duplicate) return;
      showToast(anchor, "已收录", {
        action: async () => {
          try {
            await request({ kind: "word-undo", id: reply.id });
            showToast(anchor, "已撤销");
          } catch (error) {
            showToast(anchor, error.message, { error: true });
          }
        },
      });
    } catch (error) {
      showToast(anchor, error.message, { error: true });
    }
  }

  document.addEventListener("dblclick", (event) => {
    if (!canCapture(event) || event.altKey) return;
    const selection = document.getSelection();
    const word = normalizeEnglishWord(selection?.toString() || "");
    if (!word) return;
    const range = selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null;
    return saveWord(word, { x: event.clientX, y: event.clientY, range });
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
    return saveWord(hit.word, { x, y, range: hit.range });
  }, { capture: true });
})();
