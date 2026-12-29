(() => {
  "use strict";

  const page = document.querySelector("[data-editor]");
  const frame = document.querySelector("#poster-frame");
  const workspace = document.querySelector("#workspace");
  const fit = document.querySelector("#poster-fit");
  const stage = document.querySelector("#poster-scale");
  const selection = document.querySelector("#selection");
  const resizeHandle = document.querySelector("#resize-handle");
  const textEditor = document.querySelector("#text-editor");
  const saveButton = document.querySelector("#save");
  const undoButton = document.querySelector("#undo");
  const redoButton = document.querySelector("#redo");
  const statusLabel = document.querySelector("#save-status");
  const errorBox = document.querySelector("#save-error");
  const issuesBox = document.querySelector("#issues");
  const foreground = document.querySelector("#foreground");
  const background = document.querySelector("#background");
  const pngLink = document.querySelector("#png-link");
  const pdfLink = document.querySelector("#pdf-link");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const apiUrl = page.dataset.api;
  const editorCsp = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com";

  let doc;
  let selected = null;
  let scale = 1;
  let history = [];
  let historyIndex = -1;
  let savedHtml = "";
  let saving = false;
  let textNodes = null;

  const number = (value) => Number(value.toFixed(3));
  const isSvg = (element) => element instanceof frame.contentWindow.SVGElement;

  function serialized() {
    const clone = doc.documentElement.cloneNode(true);
    clone.querySelectorAll("[data-editor-ui]").forEach((node) => node.remove());
    return `<!doctype html>\n${clone.outerHTML}\n`;
  }

  function updateChrome() {
    const dirty = historyIndex >= 0 && history[historyIndex] !== savedHtml;
    undoButton.disabled = saving || historyIndex <= 0;
    redoButton.disabled = saving || historyIndex >= history.length - 1;
    saveButton.disabled = saving || !dirty;
    saveButton.textContent = saving ? "Saving…" : "Save";
    if (!saving && statusLabel.dataset.state !== "error") {
      statusLabel.textContent = dirty ? "Unsaved changes" : "All changes saved";
      statusLabel.dataset.state = dirty ? "dirty" : "saved";
    }
    page.classList.toggle("is-dirty", dirty);
  }

  function commit() {
    finishText(false);
    const html = serialized();
    if (history[historyIndex] === html) {
      updateChrome();
      return;
    }
    history = history.slice(0, historyIndex + 1);
    history.push(html);
    if (history.length > 60) history.shift();
    historyIndex = history.length - 1;
    statusLabel.dataset.state = "dirty";
    errorBox.hidden = true;
    updateChrome();
  }

  function clearSelection() {
    selected = null;
    selection.hidden = true;
    updateColorControls();
  }

  function selectElement(element) {
    selected = element;
    selection.hidden = !element;
    updateSelection();
    updateColorControls();
  }

  function updateSelection() {
    if (!selected || !selected.isConnected || !doc) {
      selection.hidden = true;
      return;
    }
    const rect = selected.getBoundingClientRect();
    const origin = frame.getBoundingClientRect();
    selection.style.left = `${(rect.left - origin.left) / scale}px`;
    selection.style.top = `${(rect.top - origin.top) / scale}px`;
    selection.style.width = `${rect.width / scale}px`;
    selection.style.height = `${rect.height / scale}px`;
    selection.hidden = false;
  }

  function editableTarget(target) {
    if (!(target instanceof frame.contentWindow.Element)) return null;
    if (isSvg(target)) {
      if (target.tagName.toLowerCase() === "svg" || target.closest("defs, clipPath, mask, pattern")) {
        return null;
      }
      return target;
    }
    let element = target;
    while (element && element !== doc.body) {
      if (["absolute", "fixed"].includes(doc.defaultView.getComputedStyle(element).position)) {
        return element;
      }
      element = element.parentElement;
    }
    return null;
  }

  function textTarget(target) {
    if (!(target instanceof frame.contentWindow.Element)) return null;
    if (isSvg(target)) return target.closest("tspan, text");
    const element = target.closest("p, h1, h2, h3, h4, h5, h6, span, strong, em, small, li, blockquote, div");
    if (!element || element === doc.body) return null;
    return [...element.childNodes].some(
      (node) => node.nodeType === Node.TEXT_NODE && node.data.trim(),
    ) ? element : null;
  }

  function finishText(apply) {
    if (!textNodes) return;
    if (apply && textNodes.length) {
      textNodes[0].data = textEditor.value;
      textNodes.slice(1).forEach((node) => { node.data = ""; });
    }
    textNodes = null;
    textEditor.hidden = true;
    textEditor.value = "";
  }

  function beginTextEdit(element) {
    finishText(false);
    const nodes = [...element.childNodes].filter(
      (node) => node.nodeType === Node.TEXT_NODE && node.data.trim(),
    );
    if (!nodes.length) return;
    selectElement(element);
    textNodes = nodes;
    const rect = element.getBoundingClientRect();
    const origin = frame.getBoundingClientRect();
    textEditor.style.left = `${(rect.left - origin.left) / scale}px`;
    textEditor.style.top = `${(rect.top - origin.top) / scale}px`;
    textEditor.style.width = `${Math.max(rect.width / scale, 180)}px`;
    textEditor.style.minHeight = `${Math.max(rect.height / scale, 48)}px`;
    textEditor.value = nodes.map((node) => node.data).join("");
    textEditor.hidden = false;
    textEditor.focus();
    textEditor.select();
  }

  function installDocument() {
    doc = frame.contentDocument;
    const head = doc.head || doc.documentElement;
    if (!head.querySelector("meta[data-editor-ui]")) {
      const csp = doc.createElement("meta");
      csp.setAttribute("http-equiv", "Content-Security-Policy");
      csp.setAttribute("content", editorCsp);
      csp.dataset.editorUi = "";
      head.prepend(csp);
    }
    const style = doc.createElement("style");
    style.dataset.editorUi = "";
    style.textContent = "[data-editor-ui]{display:none} body{cursor:default} *{user-select:none}";
    head.append(style);

    doc.addEventListener("click", (event) => {
      event.preventDefault();
      if (!event.target.closest("a")) selectElement(editableTarget(event.target));
    });
    doc.addEventListener("dblclick", (event) => {
      event.preventDefault();
      const target = textTarget(event.target);
      if (target) beginTextEdit(target);
    });
    doc.addEventListener("pointerdown", beginMove);
    doc.addEventListener("keydown", handleKeys);
    clearSelection();
  }

  function replaceDocument(html) {
    finishText(false);
    doc.open();
    doc.write(html);
    doc.close();
    installDocument();
    updateChrome();
  }

  function undo() {
    if (historyIndex > 0 && !saving) {
      historyIndex -= 1;
      replaceDocument(history[historyIndex]);
    }
  }

  function redo() {
    if (historyIndex < history.length - 1 && !saving) {
      historyIndex += 1;
      replaceDocument(history[historyIndex]);
    }
  }

  function beginMove(event) {
    if (event.button !== 0 || textNodes) return;
    const element = editableTarget(event.target);
    if (!element) return;
    event.preventDefault();
    selectElement(element);
    const start = { x: event.clientX, y: event.clientY, moved: false };
    const svg = isSvg(element);
    const originalTransform = svg ? element.getAttribute("transform") || "" : "";
    const style = svg ? null : doc.defaultView.getComputedStyle(element);
    const left = svg ? 0 : parseFloat(style.left) || element.offsetLeft;
    const top = svg ? 0 : parseFloat(style.top) || element.offsetTop;

    function move(moveEvent) {
      // Pointer events inside the iframe already use its untransformed CSS coordinates.
      const dx = moveEvent.clientX - start.x;
      const dy = moveEvent.clientY - start.y;
      if (Math.abs(dx) + Math.abs(dy) < 1) return;
      start.moved = true;
      if (svg) {
        element.setAttribute("transform", `translate(${number(dx)} ${number(dy)}) ${originalTransform}`.trim());
      } else {
        element.style.left = `${number(left + dx)}px`;
        element.style.top = `${number(top + dy)}px`;
      }
      updateSelection();
    }

    function end() {
      doc.removeEventListener("pointermove", move);
      doc.removeEventListener("pointerup", end);
      doc.removeEventListener("pointercancel", end);
      if (start.moved) commit();
    }

    doc.addEventListener("pointermove", move);
    doc.addEventListener("pointerup", end);
    doc.addEventListener("pointercancel", end);
  }

  function moveBy(dx, dy) {
    if (!selected) return;
    if (isSvg(selected)) {
      const original = selected.getAttribute("transform") || "";
      selected.setAttribute("transform", `translate(${dx} ${dy}) ${original}`.trim());
    } else {
      const style = doc.defaultView.getComputedStyle(selected);
      selected.style.left = `${number((parseFloat(style.left) || selected.offsetLeft) + dx)}px`;
      selected.style.top = `${number((parseFloat(style.top) || selected.offsetTop) + dy)}px`;
    }
    updateSelection();
    commit();
  }

  function beginResize(event) {
    if (!selected) return;
    event.preventDefault();
    event.stopPropagation();
    const element = selected;
    const start = { x: event.clientX, y: event.clientY, moved: false };
    const svg = isSvg(element);
    const box = svg ? element.getBBox() : { x: 0, y: 0, width: element.offsetWidth, height: element.offsetHeight };
    const originalTransform = svg ? element.getAttribute("transform") || "" : "";

    function resize(moveEvent) {
      const dx = (moveEvent.clientX - start.x) / scale;
      const dy = (moveEvent.clientY - start.y) / scale;
      start.moved = true;
      if (svg) {
        let sx = Math.max((box.width + dx) / box.width, 8 / Math.max(box.width, 1));
        let sy = Math.max((box.height + dy) / box.height, 8 / Math.max(box.height, 1));
        if (moveEvent.shiftKey) sx = sy = Math.max(sx, sy);
        element.setAttribute(
          "transform",
          `translate(${box.x} ${box.y}) scale(${number(sx)} ${number(sy)}) translate(${-box.x} ${-box.y}) ${originalTransform}`.trim(),
        );
      } else {
        element.style.width = `${number(Math.max(box.width + dx, 8))}px`;
        element.style.height = `${number(Math.max(box.height + dy, 8))}px`;
      }
      updateSelection();
    }

    function end() {
      window.removeEventListener("pointermove", resize);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      if (start.moved) commit();
    }

    window.addEventListener("pointermove", resize);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }

  function cssHex(value, fallback) {
    if (/^#[0-9a-f]{6}$/i.test(value)) return value;
    if (/^#[0-9a-f]{3}$/i.test(value)) {
      return `#${[...value.slice(1)].map((character) => character + character).join("")}`;
    }
    const channels = value.match(/[\d.]+/g);
    if (channels && channels.length >= 3) {
      return `#${channels.slice(0, 3).map((channel) => Math.round(Number(channel)).toString(16).padStart(2, "0")).join("")}`;
    }
    return fallback;
  }

  function foregroundProperty(element) {
    if (!isSvg(element)) return "color";
    const style = doc.defaultView.getComputedStyle(element);
    return style.fill === "none" && style.stroke !== "none" ? "stroke" : "fill";
  }

  function updateColorControls() {
    if (!doc) return;
    if (selected) {
      const style = doc.defaultView.getComputedStyle(selected);
      foreground.value = cssHex(style[foregroundProperty(selected)], "#111111");
      background.value = cssHex(isSvg(selected) ? style.fill : style.backgroundColor, "#ffffff");
    } else {
      const style = doc.defaultView.getComputedStyle(doc.body);
      foreground.value = "#111111";
      background.value = cssHex(style.backgroundColor, "#ffffff");
    }
  }

  function changeColor(kind) {
    if (!doc) return;
    const input = kind === "foreground" ? foreground : background;
    if (!selected) {
      if (kind === "background") doc.body.style.backgroundColor = input.value;
      return;
    }
    if (kind === "foreground") {
      selected.style.setProperty(foregroundProperty(selected), input.value);
    } else if (isSvg(selected)) {
      selected.style.setProperty("fill", input.value);
    } else {
      selected.style.backgroundColor = input.value;
    }
  }

  function showIssues(issues) {
    issuesBox.replaceChildren();
    issuesBox.hidden = !issues.length;
    if (!issues.length) return;
    const title = document.createElement("strong");
    title.textContent = "Automatic checks";
    const list = document.createElement("ul");
    issues.forEach((issue) => {
      const item = document.createElement("li");
      item.textContent = issue;
      list.append(item);
    });
    issuesBox.append(title, list);
  }

  async function errorMessage(response) {
    try {
      const data = await response.json();
      return data.detail || `Request failed (${response.status})`;
    } catch {
      return `Request failed (${response.status})`;
    }
  }

  async function save() {
    if (saving || historyIndex < 0) return;
    finishText(true);
    commit();
    const html = serialized();
    if (html === savedHtml) return;
    saving = true;
    statusLabel.dataset.state = "saving";
    statusLabel.textContent = "Saving and exporting…";
    errorBox.hidden = true;
    updateChrome();
    try {
      const response = await fetch(apiUrl, {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ html }),
      });
      if (!response.ok) throw new Error(await errorMessage(response));
      const result = await response.json();
      savedHtml = html;
      statusLabel.dataset.state = "saved";
      showIssues(result.issues || []);
      for (const [link, url] of [[pngLink, result.png], [pdfLink, result.pdf]]) {
        if (url) {
          const fresh = new URL(url, window.location.href);
          fresh.searchParams.set("v", Date.now());
          link.href = fresh.href;
        }
      }
    } catch (error) {
      statusLabel.dataset.state = "error";
      statusLabel.textContent = "Save failed";
      errorBox.textContent = `${error.message}. Your changes are still in the editor.`;
      errorBox.hidden = false;
    } finally {
      saving = false;
      updateChrome();
    }
  }

  function handleKeys(event) {
    const command = event.metaKey || event.ctrlKey;
    if (textNodes && event.key.toLowerCase() !== "s") return;
    if (command && event.key.toLowerCase() === "s") {
      event.preventDefault();
      save();
    } else if (command && event.key.toLowerCase() === "z") {
      event.preventDefault();
      event.shiftKey ? redo() : undo();
    } else if (command && event.key.toLowerCase() === "y") {
      event.preventDefault();
      redo();
    } else if (selected && !textNodes && ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
      const distance = event.shiftKey ? 10 : 1;
      const dx = event.key === "ArrowLeft" ? -distance : event.key === "ArrowRight" ? distance : 0;
      const dy = event.key === "ArrowUp" ? -distance : event.key === "ArrowDown" ? distance : 0;
      moveBy(dx, dy);
    }
  }

  function fitPoster() {
    const availableWidth = Math.max(workspace.clientWidth - 48, 240);
    const availableHeight = Math.max(workspace.clientHeight - 48, 300);
    scale = Math.min(availableWidth / 1080, availableHeight / 1350, 1);
    fit.style.width = `${1080 * scale}px`;
    fit.style.height = `${1350 * scale}px`;
    stage.style.transform = `scale(${scale})`;
    updateSelection();
  }

  async function load() {
    try {
      const response = await fetch(apiUrl);
      if (!response.ok) throw new Error(await errorMessage(response));
      const html = await response.text();
      const loaded = new Promise((resolve) => frame.addEventListener("load", resolve, { once: true }));
      frame.srcdoc = `<meta data-editor-ui http-equiv="Content-Security-Policy" content="${editorCsp}">${html}`;
      await loaded;
      installDocument();
      savedHtml = serialized();
      history = [savedHtml];
      historyIndex = 0;
      updateChrome();
      fitPoster();
    } catch (error) {
      statusLabel.textContent = "Could not open poster";
      statusLabel.dataset.state = "error";
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  }

  resizeHandle.addEventListener("pointerdown", beginResize);
  saveButton.addEventListener("click", save);
  undoButton.addEventListener("click", undo);
  redoButton.addEventListener("click", redo);
  document.addEventListener("keydown", handleKeys);
  textEditor.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      finishText(false);
    } else if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      finishText(true);
      commit();
    }
  });
  textEditor.addEventListener("blur", () => {
    if (textNodes) {
      finishText(true);
      commit();
    }
  });
  for (const [input, kind] of [[foreground, "foreground"], [background, "background"]]) {
    input.addEventListener("input", () => changeColor(kind));
    input.addEventListener("change", commit);
  }
  window.addEventListener("beforeunload", (event) => {
    if (historyIndex >= 0 && history[historyIndex] !== savedHtml) event.preventDefault();
  });
  new ResizeObserver(fitPoster).observe(workspace);
  load();
})();
