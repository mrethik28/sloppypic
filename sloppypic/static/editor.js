"use strict";
(() => {
  // src/geometry.ts
  var isSvg = (node) => node.namespaceURI === "http://www.w3.org/2000/svg", isSvgText = (element) => isSvg(element) && element.localName === "text", round = (value, digits = 3) => Number(value.toFixed(digits));
  function matrixOf(element) {
    let m = element.getScreenCTM();
    return m ? new DOMMatrix([m.a, m.b, m.c, m.d, m.e, m.f]) : new DOMMatrix();
  }
  function parentMatrix(element) {
    let parent = element.parentNode;
    return parent && isSvg(parent) ? matrixOf(parent) : new DOMMatrix();
  }
  function toCanvas(matrix, x, y) {
    let p = matrix.transformPoint({ x, y });
    return { x: p.x, y: p.y };
  }
  var NUMBER = "(-?[\\d.]+(?:e-?\\d+)?)", LEADING_TRANSLATE = new RegExp(`^translate\\(\\s*${NUMBER}(?:[\\s,]+${NUMBER})?\\s*\\)\\s*`);
  function prepend(matrix, existing) {
    let { a, b, c, d, e, f } = matrix, rest = existing.trim(), close = (x, y) => Math.abs(x - y) < 1e-6;
    if (close(a, 1) && close(b, 0) && close(c, 0) && close(d, 1)) {
      let first = LEADING_TRANSLATE.exec(rest);
      return first && (e += Number(first[1]), f += Number(first[2] ?? 0), rest = rest.slice(first[0].length)), [close(e, 0) && close(f, 0) ? "" : `translate(${round(e)} ${round(f)})`, rest].filter(Boolean).join(" ");
    }
    let old = /^matrix\(([^)]*)\)\s*/.exec(rest);
    return old && ({ a, b, c, d, e, f } = matrix.multiply(new DOMMatrix(old[1].trim().split(/[\s,]+/).map(Number))), rest = rest.slice(old[0].length)), [`matrix(${[a, b, c, d].map((v) => round(v, 6)).concat(round(e), round(f)).join(" ")})`, rest].filter(Boolean).join(" ");
  }
  function setTransform(element, value) {
    value ? element.setAttribute("transform", value) : element.removeAttribute("transform");
  }
  function grip(element) {
    let parent = parentMatrix(element);
    if (isSvg(element) && element.style.transform) {
      let own = parent.inverse().multiply(matrixOf(element));
      element.style.removeProperty("transform"), element.style.removeProperty("transform-origin"), element.setAttribute("transform", prepend(own, ""));
    }
    let [x = 0, y = 0] = isSvg(element) ? [] : (element.style.translate.match(/-?[\d.]+/g) ?? []).map(Number);
    return { element, parent, transform: element.getAttribute("transform") ?? "", translate: { x, y } };
  }
  function moveFrom({ element, parent, transform, translate }, dx, dy) {
    if (!isSvg(element)) {
      element.style.translate = `${round(translate.x + dx)}px ${round(translate.y + dy)}px`;
      return;
    }
    let back = parent.inverse(), x = back.a * dx + back.c * dy, y = back.b * dx + back.d * dy;
    setTransform(element, prepend(new DOMMatrix([1, 0, 0, 1, x, y]), transform));
  }
  function scaleFrom({ element, parent, transform }, anchor, sx, sy) {
    let onCanvas = new DOMMatrix().translate(anchor.x, anchor.y).scale(sx, sy).translate(-anchor.x, -anchor.y);
    setTransform(element, prepend(parent.inverse().multiply(onCanvas).multiply(parent), transform));
  }
  var INHERITED = [
    "color",
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "stroke-dasharray",
    "stroke-dashoffset",
    "stroke-opacity",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "letter-spacing",
    "word-spacing",
    "text-anchor",
    "text-transform",
    "dominant-baseline",
    "visibility",
    "paint-order",
    "shape-rendering",
    "text-rendering",
    "clip-rule",
    "font-stretch",
    "font-feature-settings",
    "font-variation-settings"
  ];
  function reparent(elements, parent, next) {
    let view = parent.ownerDocument.defaultView, read = (e) => {
      let style = view.getComputedStyle(e);
      return INHERITED.map((name) => style.getPropertyValue(name));
    }, target = isSvg(parent) ? matrixOf(parent) : new DOMMatrix();
    for (let element of elements) {
      let all = [element, ...element.querySelectorAll("*")], looks = all.map(read);
      if (isSvg(element) && element.parentNode !== parent) {
        let { transform, parent: old } = grip(element);
        setTransform(element, prepend(target.inverse().multiply(old), transform));
      }
      parent.insertBefore(element, next), all.forEach((e, i) => {
        let now = read(e);
        INHERITED.forEach((name, k) => {
          now[k] !== looks[i][k] && e.style.setProperty(name, looks[i][k]);
        });
      });
    }
  }
  function union(boxes) {
    return boxes.length ? {
      left: Math.min(...boxes.map((b) => b.left)),
      top: Math.min(...boxes.map((b) => b.top)),
      right: Math.max(...boxes.map((b) => b.right)),
      bottom: Math.max(...boxes.map((b) => b.bottom))
    } : null;
  }
  var pen = null;
  function measureWith(doc2) {
    pen = doc2.createElement("canvas").getContext("2d");
  }
  function letterBox(text) {
    let count = text.getNumberOfChars();
    if (!pen || !count || !text.textContent?.trim()) return null;
    let view = text.ownerDocument.defaultView, matrix = matrixOf(text);
    if (Math.abs(matrix.b) > 1e-6 || Math.abs(matrix.c) > 1e-6) return null;
    let walker = text.ownerDocument.createTreeWalker(text, NodeFilter.SHOW_TEXT), baseline = text.getStartPositionOfChar(0).y;
    if (Math.abs(text.getEndPositionOfChar(count - 1).y - baseline) > 0.5 || text.getRotationOfChar(0)) return null;
    let up = -1 / 0, down = -1 / 0;
    for (; walker.nextNode(); ) {
      let run = walker.currentNode;
      if (!run.data.trim()) continue;
      let style = view.getComputedStyle(run.parentElement);
      pen.font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
      let shown = style.textTransform === "uppercase" ? run.data.toUpperCase() : run.data, size = pen.measureText(shown.trim());
      up = Math.max(up, size.actualBoundingBoxAscent), down = Math.max(down, size.actualBoundingBoxDescent);
    }
    let box = text.getBBox(), a = toCanvas(matrix, box.x, baseline - up), b = toCanvas(matrix, box.x + box.width, baseline + down);
    return union([{ left: a.x, top: a.y, right: b.x, bottom: b.y }, { left: b.x, top: b.y, right: a.x, bottom: a.y }]);
  }
  function turnedBox(shape2) {
    let matrix = matrixOf(shape2);
    if (Math.abs(matrix.b * matrix.a) < 1e-6 && Math.abs(matrix.c * matrix.d) < 1e-6) return null;
    let length = shape2.getTotalLength();
    if (!length) return null;
    let style = shape2.ownerDocument.defaultView.getComputedStyle(shape2), line = style.stroke === "none" ? 0 : parseFloat(style.strokeWidth) / 2 * Math.sqrt(Math.abs(matrix.a * matrix.d - matrix.b * matrix.c)), points = Array.from({ length: 65 }, (_, i) => {
      let p = shape2.getPointAtLength(length * i / 64);
      return toCanvas(matrix, p.x, p.y);
    });
    return union(points.map((p) => ({ left: p.x - line, top: p.y - line, right: p.x + line, bottom: p.y + line })));
  }
  function boxOf(element) {
    if (isSvgText(element)) {
      let letters = letterBox(element);
      if (letters) return letters;
    } else {
      if (isSvg(element) && element.localName === "g")
        return union([...element.children].map(boxOf).filter((b) => b !== null));
      if ("getTotalLength" in element) {
        let turned = turnedBox(element);
        if (turned) return turned;
      }
    }
    let r = element.getBoundingClientRect();
    return !r.width && !r.height ? null : { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
  }
  function coversPoster(box) {
    let width = Math.min(box.right, 1080) - Math.max(box.left, 0), height = Math.min(box.bottom, 1350) - Math.max(box.top, 0);
    return width > 0 && height > 0 && width * height > 0.95 * 1080 * 1350;
  }

  // src/parts.ts
  var UNSEEN = /* @__PURE__ */ new Set([
    "defs",
    "style",
    "title",
    "desc",
    "metadata",
    "symbol",
    "clippath",
    "mask",
    "pattern",
    "lineargradient",
    "radialgradient",
    "filter",
    "marker",
    "script",
    "link",
    "meta",
    "br"
  ]), SHAPES = {
    g: "Group",
    rect: "Rectangle",
    circle: "Circle",
    ellipse: "Ellipse",
    line: "Line",
    polyline: "Line",
    polygon: "Shape",
    path: "Shape",
    use: "Copy",
    svg: "Drawing"
  }, seen = (element) => !UNSEEN.has(element.localName.toLowerCase()), isCanvas = (element) => element.localName === "svg" && element.parentElement?.localName === "body", isText = (element) => isSvgText(element) || !isSvg(element) && [...element.childNodes].some((n) => n.nodeType === 3 && n.data.trim() !== "");
  function rootParts(doc2) {
    return [...doc2.body.children].filter(seen).flatMap((e) => isCanvas(e) ? [...e.children].filter(seen) : [e]);
  }
  function childParts(element) {
    return isText(element) || element.localName === "use" ? [] : [...element.children].filter(seen);
  }
  function allParts(doc2) {
    let walk = (e) => [e, ...childParts(e).flatMap(walk)];
    return rootParts(doc2).flatMap(walk);
  }
  var readable = (id) => {
    let words = id.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[-_]+/g, " ").trim().toLowerCase();
    return words.charAt(0).toUpperCase() + words.slice(1);
  };
  function nameOf(element) {
    let given = element.getAttribute("data-name");
    if (given) return given;
    if (isText(element)) return element.textContent.replace(/\s+/g, " ").trim() || "Empty text";
    if (element.id) return readable(element.id);
    if (element.localName === "use") {
      let link = element.getAttribute("href") ?? element.getAttribute("xlink:href") ?? "";
      return link.length > 1 ? `${readable(link.slice(1))} copy` : "Copy";
    }
    return SHAPES[element.localName] ?? "Part";
  }
  function pathTo(element, doc2) {
    let roots = new Set(rootParts(doc2)), path = [];
    for (let e = element; e; e = e.parentElement)
      if (path.unshift(e), roots.has(e)) {
        let text = path.findIndex(isText);
        return text < 0 ? path : path.slice(0, text + 1);
      }
    return [];
  }
  var isLocked = (path) => path.some((e) => e.hasAttribute("data-locked"));
  function pathAt(doc2, x, y) {
    for (let found of doc2.elementsFromPoint(x, y)) {
      let path = pathTo(found, doc2);
      if (!path.length || isLocked(path)) continue;
      let box = boxOf(path.at(-1));
      if (box && !coversPoster(box)) return path;
    }
    return [];
  }
  function pick(path, open2) {
    let inside = open2 ? path.indexOf(open2) : -1;
    return inside >= 0 && path[inside + 1] ? path[inside + 1] : path.find((e) => {
      let box = boxOf(e);
      return box && !coversPoster(box);
    }) ?? null;
  }

  // src/colors.ts
  var DRAWN = /* @__PURE__ */ new Set(["path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "textPath"]);
  function toHex(value) {
    let parts = /^rgba?\(([^)]+)\)$/.exec(value)?.[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return !parts || parts.length < 3 || parts[3] === 0 ? null : `#${parts.slice(0, 3).map((n) => Math.round(n).toString(16).padStart(2, "0")).join("")}`;
  }
  function colorsIn(roots, doc2) {
    let view = doc2.defaultView, found = /* @__PURE__ */ new Map(), visited = /* @__PURE__ */ new Set(), onlyLine = (element) => {
      let style = view.getComputedStyle(element);
      return element.localName === "line" || style.stroke !== "none" && style.fill === "rgb(0, 0, 0)" && !element.closest("[fill], [style*='fill:']");
    }, add = (element, property) => {
      let hex = toHex(view.getComputedStyle(element).getPropertyValue(property));
      if (!hex) return;
      let uses = found.get(hex) ?? [];
      uses.push({ element, property }), found.set(hex, uses);
    }, visit = (element) => {
      if (!(visited.has(element) || /^(defs|symbol|mask|clipPath|style|title|desc)$/.test(element.localName))) {
        if (visited.add(element), element.localName === "stop") add(element, "stop-color");
        else if (!isSvg(element))
          add(element, "background-color"), isText(element) && add(element, "color");
        else if (DRAWN.has(element.localName))
          (!/^t/.test(element.localName) || [...element.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) && (onlyLine(element) || add(element, "fill"), add(element, "stroke"));
        else if (element.localName === "use") {
          visitCopy(element);
          return;
        }
        for (let property of ["fill", "stroke"]) {
          let paint = /url\("?#([^")]+)"?\)/.exec(view.getComputedStyle(element).getPropertyValue(property)), gradient = paint && doc2.getElementById(paint[1]);
          gradient && visit(gradient);
        }
        for (let child of element.children) visit(child);
      }
    }, visitCopy = (copy) => {
      let source = doc2.querySelector((copy.getAttribute("href") ?? copy.getAttribute("xlink:href")) || "none");
      if (!source) return;
      let lent = /* @__PURE__ */ new Set();
      for (let shape2 of [source, ...source.querySelectorAll("*")])
        if (shape2.localName === "use" && visitCopy(shape2), !!DRAWN.has(shape2.localName))
          for (let property of ["fill", "stroke"]) {
            let given = shape2.closest(`[${property}]`);
            if (given?.getAttribute(property) === "currentColor" && source.contains(given)) {
              lent.add("color");
              continue;
            }
            if (property === "fill" && onlyLine(shape2)) continue;
            view.getComputedStyle(shape2).getPropertyValue(property) !== view.getComputedStyle(source.parentElement).getPropertyValue(property) || shape2.closest(`[${property}], [style*="${property}:"]`) && source.contains(shape2.closest(`[${property}], [style*="${property}:"]`)) ? shown.get(shape2)?.has(property) || (shown.set(shape2, (shown.get(shape2) ?? /* @__PURE__ */ new Set()).add(property)), add(shape2, property)) : lent.add(property);
          }
      for (let property of lent) add(copy, property);
    }, shown = /* @__PURE__ */ new Map();
    return roots.forEach(visit), [...found].map(([hex, uses]) => ({ hex, uses })).sort((a, b) => b.uses.length - a.uses.length);
  }
  function recolor(color, hex) {
    for (let { element, property } of color.uses) element.style.setProperty(property, hex);
  }

  // src/history.ts
  var History = class {
    observer;
    records = [];
    edits = [];
    position = 0;
    saved = null;
    constructor(root) {
      this.observer = new MutationObserver((records) => this.records.push(...records)), this.observer.observe(root, {
        attributes: !0,
        attributeOldValue: !0,
        characterData: !0,
        characterDataOldValue: !0,
        childList: !0,
        subtree: !0
      });
    }
    get canUndo() {
      return this.position > 0;
    }
    get canRedo() {
      return this.position < this.edits.length;
    }
    get dirty() {
      return this.current !== this.saved;
    }
    get current() {
      return this.edits[this.position - 1] ?? null;
    }
    markSaved(edit) {
      this.saved = edit;
    }
    /** Turn everything that changed since the last commit into one edit. */
    commit(label2, selectedBefore, selectedAfter) {
      let steps = this.takeSteps();
      return steps.length ? (this.edits.length = this.position, this.edits.push({ label: label2, steps, selectedBefore, selectedAfter }), this.position += 1, !0) : !1;
    }
    /** Put back everything that changed since the last commit. */
    revert() {
      let steps = this.takeSteps();
      this.apply(steps, !1);
    }
    undo() {
      let edit = this.current;
      return edit ? (this.apply(edit.steps, !1), this.position -= 1, edit) : null;
    }
    redo() {
      let edit = this.edits[this.position];
      return edit ? (this.apply(edit.steps, !0), this.position += 1, edit) : null;
    }
    takeSteps() {
      let records = this.records.concat(this.observer.takeRecords());
      this.records = [];
      let steps = [], seen2 = /* @__PURE__ */ new Map();
      for (let record of records) {
        if (record.type === "childList") {
          steps.push({
            kind: "tree",
            parent: record.target,
            added: [...record.addedNodes],
            removed: [...record.removedNodes],
            next: record.nextSibling
          });
          continue;
        }
        let key = record.type === "attributes" ? `${record.attributeNamespace ?? ""} ${record.attributeName}` : "", keys = seen2.get(record.target);
        if (keys || seen2.set(record.target, keys = /* @__PURE__ */ new Set()), keys.has(key)) continue;
        keys.add(key);
        let after = record.type === "attributes" ? record.target.getAttributeNS(record.attributeNamespace, record.attributeName) : record.target.data;
        after !== record.oldValue && steps.push({
          kind: "value",
          node: record.target,
          attribute: record.attributeName,
          namespace: record.attributeNamespace,
          before: record.oldValue,
          after
        });
      }
      return steps;
    }
    apply(steps, forward) {
      for (let step2 of forward ? steps : steps.toReversed())
        if (step2.kind === "value") {
          let value = forward ? step2.after : step2.before;
          if (step2.attribute === null) step2.node.data = value ?? "";
          else if (value === null) step2.node.removeAttributeNS(step2.namespace, step2.attribute);
          else {
            let element = step2.node, existing = element.getAttributeNodeNS(step2.namespace, step2.attribute);
            existing ? existing.value = value : element.setAttributeNS(step2.namespace, PREFIXES[step2.namespace ?? ""] + step2.attribute, value);
          }
        } else {
          for (let node of forward ? step2.removed : step2.added) step2.parent.removeChild(node);
          for (let node of forward ? step2.added : step2.removed) step2.parent.insertBefore(node, step2.next);
        }
      this.records = [], this.observer.takeRecords();
    }
  }, PREFIXES = {
    "": "",
    "http://www.w3.org/1999/xlink": "xlink:",
    "http://www.w3.org/XML/1998/namespace": "xml:"
  };

  // src/snap.ts
  function targets(others, texts) {
    let inset = Math.min(...texts.map((b) => b.left).filter((x2) => x2 >= 24 && x2 <= 160)), margin = Number.isFinite(inset) ? Math.round(inset) : 72, x = [0, 1080 / 2, 1080], y = [0, 1350 / 2, 1350];
    for (let box of others)
      x.push(box.left, (box.left + box.right) / 2, box.right), y.push(box.top, (box.top + box.bottom) / 2, box.bottom);
    return { x, y, marginX: [margin, 1080 - margin], marginY: [margin, 1350 - margin] };
  }
  function nearest(lines, goals, reach) {
    let best = null;
    for (let line of lines)
      for (let goal of goals) {
        let move = goal - line;
        Math.abs(move) <= reach && (best === null || Math.abs(move) < Math.abs(best)) && (best = move);
      }
    return best;
  }
  function guidesFor(xs, ys, t) {
    let guides2 = [];
    for (let [axis, lines, goals, margins] of [["x", xs, t.x, t.marginX], ["y", ys, t.y, t.marginY]]) {
      let found = /* @__PURE__ */ new Map();
      for (let line of lines) {
        for (let goal of margins) Math.abs(goal - line) < 0.05 && found.set(Math.round(goal * 10) / 10, !0);
        for (let goal of goals) Math.abs(goal - line) < 0.05 && found.set(Math.round(goal * 10) / 10, !1);
      }
      for (let [at, margin] of found) guides2.push({ axis, at, margin });
    }
    return guides2;
  }
  function snapMove(box, t, reach) {
    let xs = [box.left, (box.left + box.right) / 2, box.right], ys = [box.top, (box.top + box.bottom) / 2, box.bottom], dx = nearest(xs, [...t.x, ...t.marginX], reach) ?? 0, dy = nearest(ys, [...t.y, ...t.marginY], reach) ?? 0;
    return { dx, dy, guides: guidesFor(xs.map((x) => x + dx), ys.map((y) => y + dy), t) };
  }

  // src/text.ts
  var XML = "http://www.w3.org/XML/1998/namespace", SVG = "http://www.w3.org/2000/svg", TextSession = class {
    constructor(element, input, changed) {
      this.element = element;
      this.input = input;
      this.changed = changed;
      this.keptSpaces = element.getAttributeNS(XML, "space") === "preserve";
      for (let e of [element, ...element.querySelectorAll("[textLength]")]) {
        if (!isSvg(e) || !e.hasAttribute("textLength")) continue;
        let text = e, wanted = text.textLength.baseVal.value, natural = this.natural(text);
        natural && this.stretched.push({ element: text, ratio: wanted / natural });
      }
      this.collapseSpaces(), isSvg(element) ? element.setAttributeNS(XML, "xml:space", "preserve") : element.style.whiteSpace = "pre-wrap", this.value = this.runs().map((run) => run.data).join(""), input.value = this.value, input.addEventListener("input", this.onInput);
    }
    element;
    input;
    changed;
    /** Whether the person changed anything. Opening a text must leave the file alone. */
    touched = !1;
    value;
    stretched = [];
    keptSpaces;
    natural(text) {
      let value = text.getAttribute("textLength");
      text.removeAttribute("textLength");
      let length = text.getComputedTextLength();
      return text.setAttribute("textLength", value), length;
    }
    runs() {
      let walker = this.element.ownerDocument.createTreeWalker(this.element, NodeFilter.SHOW_TEXT), runs = [];
      for (; walker.nextNode(); )
        walker.currentNode.parentElement.localName !== "title" && runs.push(walker.currentNode);
      return runs.length || runs.push(this.element.appendChild(this.element.ownerDocument.createTextNode(""))), runs;
    }
    /** Line breaks in the file are not part of the text, so remove them as the browser does. */
    collapseSpaces() {
      if (this.keptSpaces) return;
      let afterSpace = !0, runs = this.runs();
      for (let run of runs) {
        let text = run.data.replace(/\s+/g, " ");
        afterSpace && (text = text.replace(/^ /, "")), text && (afterSpace = text.endsWith(" ")), text !== run.data && (run.data = text);
      }
      for (let run of runs.reverse())
        if (run.data && (run.data.endsWith(" ") && (run.data = run.data.slice(0, -1)), run.data))
          break;
    }
    onInput = () => {
      let next = this.input.value.replace(/[\r\n]+/g, " ");
      if (next !== this.input.value) {
        let at = this.input.selectionStart;
        this.input.value = next, this.input.setSelectionRange(at, at);
      }
      let old = this.value, limit = Math.min(old.length, next.length - this.input.selectionStart), tail = 0;
      for (; tail < limit && old[old.length - 1 - tail] === next[next.length - 1 - tail]; ) tail += 1;
      let head = 0;
      for (; head < Math.min(old.length, next.length) - tail && old[head] === next[head]; ) head += 1;
      this.replace(head, old.length - tail, next.slice(head, next.length - tail)), this.value = next, this.touched = !0, this.changed();
    };
    replace(from, to, text) {
      let offset = 0, placed = !1;
      for (let run of this.runs()) {
        let start = offset, end = offset += run.data.length, a = Math.max(from, start) - start, b = Math.min(to, end) - start, here = !placed && (to > from ? b > a : from <= end);
        (b > a || here) && (run.data = run.data.slice(0, a) + (here ? text : "") + run.data.slice(Math.max(a, b)), placed ||= here);
      }
      for (let { element, ratio } of this.stretched) {
        let length = this.natural(element) * ratio;
        length && element.setAttribute("textLength", String(Number(length.toFixed(1))));
      }
    }
    /** Style the selected letters, or the whole text when nothing or everything is selected. */
    style(styles) {
      let [from, to] = [this.input.selectionStart, this.input.selectionEnd];
      if (from === to || from === 0 && to === this.value.length)
        styleText(this.element, styles);
      else {
        let offset = 0;
        for (let run of this.runs()) {
          let start = offset, end = offset += run.data.length, a = Math.max(from, start) - start, b = Math.min(to, end) - start;
          if (b <= a) continue;
          let part = run;
          b < run.data.length && run.splitText(b), a > 0 && (part = run.splitText(a));
          let span = part.parentElement;
          if (span === this.element || span.childNodes.length > 1) {
            let doc2 = this.element.ownerDocument;
            span = isSvg(this.element) ? doc2.createElementNS(SVG, "tspan") : doc2.createElement("span"), part.replaceWith(span), span.append(part);
          }
          for (let [name, value] of Object.entries(styles)) span.style.setProperty(name, value);
        }
      }
      this.replace(0, 0, ""), this.touched = !0, this.changed();
    }
    /** The element whose style applies at the caret. */
    styledElement() {
      let at = this.input.selectionStart + (this.input.selectionStart < this.input.selectionEnd ? 1 : 0), offset = 0;
      for (let run of this.runs())
        if (offset += run.data.length, at <= offset) return run.parentElement;
      return this.element;
    }
    glyphs() {
      let doc2 = this.element.ownerDocument, view = doc2.defaultView, glyphs = [];
      if (isSvgText(this.element)) {
        let text = this.element, matrix = matrixOf(text), count = text.getNumberOfChars(), index = 0;
        for (let run of this.runs()) {
          let size = parseFloat(view.getComputedStyle(run.parentElement).fontSize);
          for (let i = 0; i < run.data.length && index < count; i += 1, index += 1) {
            let s = text.getStartPositionOfChar(index), e = text.getEndPositionOfChar(index), turn = text.getRotationOfChar(index) * Math.PI / 180, top = toCanvas(matrix, s.x + Math.sin(turn) * size * 0.8, s.y - Math.cos(turn) * size * 0.8), low = { x: -Math.sin(turn) * size * 0.2, y: Math.cos(turn) * size * 0.2 }, start = toCanvas(matrix, s.x + low.x, s.y + low.y);
            glyphs.push({ start, end: toCanvas(matrix, e.x + low.x, e.y + low.y), up: { x: top.x - start.x, y: top.y - start.y } });
          }
        }
        return glyphs;
      }
      let range = doc2.createRange();
      for (let run of this.runs())
        for (let i = 0; i < run.data.length; i += 1) {
          range.setStart(run, i), range.setEnd(run, i + 1);
          let r = range.getBoundingClientRect();
          glyphs.push({ start: { x: r.left, y: r.bottom }, end: { x: r.right, y: r.bottom }, up: { x: 0, y: -r.height } });
        }
      return glyphs;
    }
    /** The caret as a line, and the selected letters as shapes, in canvas pixels. */
    marks() {
      let glyphs = this.glyphs(), { selectionStart: from, selectionEnd: to } = this.input, raise = (p, up) => ({ x: p.x + up.x, y: p.y + up.y });
      if (from !== to)
        return {
          caret: null,
          letters: glyphs.slice(from, to).map((g) => [g.start, g.end, raise(g.end, g.up), raise(g.start, g.up)])
        };
      let glyph = glyphs[Math.max(0, from - 1)];
      if (!glyph) {
        let box = this.element.getBoundingClientRect(), x = Number(this.element.getAttribute("x") ?? box.left), y = Number(this.element.getAttribute("y") ?? box.bottom), size = parseFloat(this.element.ownerDocument.defaultView.getComputedStyle(this.element).fontSize);
        if (!isSvg(this.element)) return { caret: [{ x, y }, { x, y: y - size }], letters: [] };
        let matrix = matrixOf(this.element);
        return { caret: [toCanvas(matrix, x, y + size * 0.2), toCanvas(matrix, x, y - size * 0.8)], letters: [] };
      }
      let at = from === 0 ? glyph.start : glyph.end;
      return { caret: [at, raise(at, glyph.up)], letters: [] };
    }
    /** The place between two letters that is closest to a point. */
    indexAt(point) {
      let best = this.value.length, distance = 1 / 0;
      return this.glyphs().forEach((g, i) => {
        for (let [edge, index] of [[g.start, i], [g.end, i + 1]]) {
          let d = Math.hypot(edge.x + g.up.x / 2 - point.x, edge.y + g.up.y / 2 - point.y);
          d < distance && ([distance, best] = [d, index]);
        }
      }), best;
    }
    /** The word around an index, for a double click. */
    wordAt(index) {
      let before = /\S*$/.exec(this.value.slice(0, index))[0].length, after = /^\S*/.exec(this.value.slice(index))[0].length;
      return [index - before, index + after];
    }
    end() {
      this.input.removeEventListener("input", this.onInput), this.collapseSpaces(), isSvg(this.element) ? this.keptSpaces || this.element.removeAttributeNS(XML, "space") : this.element.style.removeProperty("white-space");
      for (let span of [...this.element.querySelectorAll("tspan, span")].reverse())
        span.textContent || span.remove();
      this.element.getAttribute("style") === "" && this.element.removeAttribute("style"), this.element.textContent.trim() || this.element.remove();
    }
  };
  function styleText(element, styles) {
    for (let [name, value] of Object.entries(styles)) {
      for (let span of element.querySelectorAll("*"))
        span.style.removeProperty(name), span.removeAttribute(name), span.getAttribute("style") === "" && span.removeAttribute("style");
      element.style.setProperty(name, value);
    }
  }

  // src/main.ts
  var $ = (selector) => document.querySelector(selector), SVG2 = "http://www.w3.org/2000/svg", page = document.body, api = page.dataset.api, designer = page.dataset.designer, csrf = $('meta[name="csrf-token"]').content, headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf }, POSTER_CSP = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com", frame = $("#poster-frame"), workspace = $("#workspace"), stage = $("#stage"), overlay = $("#overlay"), typing = $("#typing"), layers = $("#layers"), buttons = {
    undo: $("#undo"),
    redo: $("#redo"),
    save: $("#save"),
    group: $("#group"),
    ungroup: $("#ungroup"),
    forward: $("#forward"),
    backward: $("#backward"),
    copy: $("#duplicate"),
    remove: $("#remove")
  }, statusLabel = $("#save-status"), errorBox = $("#error"), askForm = $("#ask"), askInput = $("#ask-text"), reply = $("#reply"), doc, history, selected = [], open = null, hovered = null, session = null, guides = [], scale = 1, zoom = null, saving = !1, working = null, unfolded = /* @__PURE__ */ new WeakSet();
  function commit(label2, before = selected) {
    history.commit(label2, before, selected), refresh();
  }
  function change(label2, act) {
    endText();
    let before = selected;
    act(), commit(label2, before);
  }
  function step(edit, back) {
    edit && select((back ? edit.selectedBefore : edit.selectedAfter).filter((e) => e.isConnected));
  }
  function undo() {
    endText(), step(history.undo(), !0), refresh();
  }
  function redo() {
    endText(), step(history.redo(), !1), refresh();
  }
  function select(elements) {
    selected = elements, open = (elements[0] ? pathTo(elements[0], doc) : []).at(-2) ?? null;
    for (let element of elements) for (let parent of pathTo(element, doc).slice(0, -1)) unfolded.add(parent);
    refresh();
  }
  var outermost = (elements) => elements.filter((e) => !elements.some((other) => other !== e && other.contains(e))), inOrder = (elements) => {
    let order = new Map(allParts(doc).map((e, i) => [e, i]));
    return [...elements].sort((a, b) => order.get(a) - order.get(b));
  }, editable = () => outermost(selected).filter((e) => !isLocked(pathTo(e, doc)) && !working?.parts.some((p) => p.contains(e) || e.contains(p))), selectionBox = (elements = selected) => union(elements.map(boxOf).filter((b) => b !== null));
  function pointAt(event) {
    let r = overlay.getBoundingClientRect();
    return { x: (event.clientX - r.left) / scale, y: (event.clientY - r.top) / scale };
  }
  function drag(event, move, finish) {
    let start = { x: event.clientX, y: event.clientY }, moved = !1, onMove = (e) => {
      e.pointerId === event.pointerId && (moved ||= Math.hypot(e.clientX - start.x, e.clientY - start.y) > 3, moved && move(pointAt(e), e));
    }, stop = (keep) => {
      window.removeEventListener("pointermove", onMove), window.removeEventListener("pointerup", onUp), window.removeEventListener("pointercancel", onCancel), window.removeEventListener("keydown", onKey, !0), keep || history.revert(), guides = [], finish(moved && keep), draw();
    }, onUp = (e) => {
      e.pointerId === event.pointerId && stop(!0);
    }, onCancel = () => stop(!1), onKey = (e) => {
      e.key === "Escape" && (e.stopPropagation(), e.preventDefault(), stop(!1));
    };
    window.addEventListener("pointermove", onMove), window.addEventListener("pointerup", onUp), window.addEventListener("pointercancel", onCancel), window.addEventListener("keydown", onKey, !0);
  }
  function snapTargets(moving) {
    let parts = allParts(doc), free = (e) => !moving.some((m) => m.contains(e) || e.contains(m)), near = /* @__PURE__ */ new Set([...rootParts(doc), ...moving.flatMap((m) => m.parentElement ? childParts(m.parentElement) : [])]), visible = (boxes) => boxes.filter((b) => b !== null).filter((b) => !coversPoster(b));
    return targets(visible([...near].filter(free).map(boxOf)), visible(parts.filter(isText).filter(free).map(boxOf)));
  }
  function beginMove(event, from) {
    let moving = editable(), box = selectionBox(moving);
    if (!moving.length || !box) return;
    let grips = moving.map(grip), goals = snapTargets(moving);
    drag(event, (p, e) => {
      let dx = p.x - from.x, dy = p.y - from.y;
      if (e.shiftKey && (Math.abs(dx) > Math.abs(dy) ? dy = 0 : dx = 0), guides = [], !e.metaKey && !e.ctrlKey) {
        let snap = snapMove({ left: box.left + dx, right: box.right + dx, top: box.top + dy, bottom: box.bottom + dy }, goals, 7 / scale);
        (!e.shiftKey || dx) && (dx += snap.dx), (!e.shiftKey || dy) && (dy += snap.dy), guides = snap.guides.filter((g) => !e.shiftKey || (g.axis === "x" ? dx : dy));
      }
      grips.forEach((g) => moveFrom(g, dx, dy)), draw();
    }, (moved) => {
      moved && commit(`Move ${label(moving)}`);
    });
  }
  function beginScale(event, handle) {
    let parts = editable(), box = selectionBox(parts);
    if (!box) return;
    let grips = parts.map(grip), goals = snapTargets(parts), anchor = { x: handle.includes("w") ? box.right : box.left, y: handle.includes("n") ? box.bottom : box.top }, corner = { x: handle.includes("w") ? box.left : box.right, y: handle.includes("n") ? box.top : box.bottom }, width = corner.x - anchor.x, height = corner.y - anchor.y, least = (size) => 4 / Math.max(Math.abs(size), 4);
    drag(event, (p, e) => {
      let snapping = !e.metaKey && !e.ctrlKey, reach = snapping ? 7 / scale : 0, x = p.x + (nearest([p.x], [...goals.x, ...goals.marginX], reach) ?? 0), y = p.y + (nearest([p.y], [...goals.y, ...goals.marginY], reach) ?? 0), sx = Math.max((x - anchor.x) / width, least(width)), sy = Math.max((y - anchor.y) / height, least(height));
      if (handle.length === 2) {
        let along = ((p.x - anchor.x) * width + (p.y - anchor.y) * height) / (width * width + height * height), size = x !== p.x && (y === p.y || Math.abs(x - p.x) < Math.abs(y - p.y)) ? sx : y !== p.y ? sy : along;
        sx = sy = Math.max(size, least(width), least(height));
      } else /[ns]/.test(handle) ? sx = 1 : sy = 1;
      grips.forEach((g) => scaleFrom(g, anchor, sx, sy));
      let edges = { x: anchor.x + width * sx, y: anchor.y + height * sy };
      guides = snapping ? guidesFor(/[ew]/.test(handle) ? [edges.x] : [], /[ns]/.test(handle) ? [edges.y] : [], goals) : [], draw();
    }, (moved) => {
      moved && commit(`Resize ${label(parts)}`);
    });
  }
  overlay.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    let point = pointAt(event), handle = event.target.getAttribute("data-handle");
    if (handle) return beginScale(event, handle);
    let path = pathAt(doc, point.x, point.y);
    if (session) {
      if (path.includes(session.element)) return selectLetters(event, point);
      endText();
    }
    document.activeElement?.blur?.();
    let leaf = path.at(-1) ?? null, target = event.metaKey || event.ctrlKey ? leaf : pick(path, open);
    if (event.shiftKey) {
      target && select(selected.includes(target) ? selected.filter((e) => e !== target) : [...selected, target]);
      return;
    }
    if (!target) {
      open = null, select([]);
      return;
    }
    (!path.some((e) => selected.includes(e)) || event.metaKey || event.ctrlKey) && select([target]), beginMove(event, point);
  });
  overlay.addEventListener("dblclick", (event) => {
    let point = pointAt(event), path = pathAt(doc, point.x, point.y), leaf = path.at(-1);
    if (session)
      typing.setSelectionRange(...session.wordAt(session.indexAt(point))), draw();
    else if (leaf && isText(leaf))
      beginText(leaf, point);
    else if (leaf) {
      let at = path.findIndex((e) => selected.includes(e));
      select([path[at + 1] ?? leaf]);
    }
  });
  overlay.addEventListener("pointermove", (event) => {
    if (event.buttons) return;
    let point = pointAt(event), path = pathAt(doc, point.x, point.y), next = session ? null : pick(path, open);
    overlay.style.cursor = session && path.includes(session.element) ? "text" : next ? "move" : "default", next !== hovered && (hovered = next, draw());
  });
  overlay.addEventListener("pointerleave", () => {
    hovered = null, draw();
  });
  function beginText(element, point) {
    endText(), !(isLocked(pathTo(element, doc)) || working?.parts.some((p) => p.contains(element))) && (select([element]), session = new TextSession(element, typing, () => {
      draw(), inspect();
    }), typing.focus({ preventScroll: !0 }), point ? typing.setSelectionRange(...session.wordAt(session.indexAt(point))) : typing.select(), draw(), inspect());
  }
  function selectLetters(event, point) {
    let from = event.shiftKey ? typing.selectionStart : session.indexAt(point), extend = (p) => {
      if (!session) return;
      let to = session.indexAt(p);
      typing.setSelectionRange(Math.min(from, to), Math.max(from, to), to < from ? "backward" : "forward"), draw();
    };
    typing.focus({ preventScroll: !0 }), extend(point), drag(event, extend, () => inspect());
  }
  function endText() {
    if (!session) return;
    let { element, touched } = session;
    session.end(), touched || history.revert(), session = null, typing.value = "", typing.blur();
    let before = selected;
    element.isConnected || (selected = []), history.commit("Edit text", before, selected), refresh();
  }
  for (let kind of ["keyup", "select", "input", "focus", "blur"]) typing.addEventListener(kind, () => {
    session && (draw(), inspect());
  });
  typing.addEventListener("keydown", (event) => {
    (event.key === "Enter" || event.key === "Escape") && !event.isComposing ? (event.preventDefault(), event.stopPropagation(), endText()) : requestAnimationFrame(() => {
      session && draw();
    });
  });
  var label = (parts) => parts.length === 1 ? nameOf(parts[0]) : `${parts.length} parts`;
  function group() {
    let parts = inOrder(editable());
    parts.length < 2 || !parts.every(isSvg) || change("Group", () => {
      let top = parts.at(-1), wrapper = doc.createElementNS(SVG2, "g");
      wrapper.setAttribute("data-name", "Group"), top.parentNode.insertBefore(wrapper, top.nextSibling), reparent(parts, wrapper, null), selected = [wrapper];
    });
  }
  function canUngroup(element) {
    if (element.localName !== "g" || !childParts(element).length) return !1;
    let style = doc.defaultView.getComputedStyle(element);
    return style.opacity === "1" && ["clip-path", "mask", "filter"].every((p) => ["none", ""].includes(style.getPropertyValue(p))) && style.mixBlendMode === "normal";
  }
  function ungroup() {
    let groups = editable().filter(canUngroup);
    groups.length && change("Ungroup", () => {
      selected = groups.flatMap((g) => {
        let parts = [...g.children];
        return reparent(parts, g.parentElement, g), g.remove(), parts.filter((p) => pathTo(p, doc).length);
      });
    });
  }
  function reorder(direction) {
    let parts = inOrder(editable());
    parts.length && change(direction > 0 ? "Bring forward" : "Send backward", () => {
      for (let part of direction > 0 ? parts.toReversed() : parts) {
        let siblings = part.parentElement.localName === "body" ? rootParts(doc) : childParts(part.parentElement), next = siblings[siblings.indexOf(part) + direction];
        !next || parts.includes(next) || part.parentNode.insertBefore(part, direction > 0 ? next.nextSibling : next);
      }
    });
  }
  function remove() {
    let parts = editable();
    parts.length && change(`Delete ${label(parts)}`, () => {
      parts.forEach((p) => p.remove()), selected = [];
    });
  }
  function duplicate() {
    let parts = inOrder(editable());
    parts.length && change(`Duplicate ${label(parts)}`, () => {
      selected = parts.map((part) => {
        let copy = part.cloneNode(!0);
        isText(part) || copy.setAttribute("data-name", nameOf(part));
        for (let e of [copy, ...copy.querySelectorAll("[id]")])
          e !== copy && e.id && !e.hasAttribute("data-name") && e.setAttribute("data-name", nameOf(e)), e.removeAttribute("id");
        return part.after(copy), moveFrom(grip(copy), 24, 24), copy;
      });
    });
  }
  function nudge(dx, dy) {
    let parts = editable();
    parts.length && change(`Move ${label(parts)}`, () => parts.forEach((p) => moveFrom(grip(p), dx, dy)));
  }
  function shape(tag, attributes) {
    let element = document.createElementNS(SVG2, tag);
    for (let [name, value] of Object.entries(attributes)) element.setAttribute(name, String(value));
    return element;
  }
  var outline = (box, kind) => shape("rect", { class: kind, x: box.left, y: box.top, width: box.right - box.left, height: box.bottom - box.top });
  function draw() {
    if (!doc) return;
    let marks = [], over = hovered && !selected.includes(hovered) && hovered.isConnected ? boxOf(hovered) : null;
    over && marks.push(outline(over, "hover"));
    for (let part of working?.parts ?? []) {
      let box = part.isConnected ? boxOf(part) : null;
      box && marks.push(outline(box, "working"));
    }
    for (let g of guides)
      marks.push(shape("line", g.axis === "x" ? { class: g.margin ? "guide margin" : "guide", x1: g.at, x2: g.at, y1: 0, y2: 1350 } : { class: g.margin ? "guide margin" : "guide", y1: g.at, y2: g.at, x1: 0, x2: 1080 }));
    if (session) {
      let { caret, letters } = session.marks();
      for (let quad of letters) marks.push(shape("polygon", { class: "letters", points: quad.map((p) => `${p.x},${p.y}`).join(" ") }));
      caret && marks.push(shape("line", { class: "caret", x1: caret[0].x, y1: caret[0].y, x2: caret[1].x, y2: caret[1].y }));
    } else if (selected.length) {
      if (selected.length > 1) for (let e of selected) {
        let box2 = boxOf(e);
        box2 && marks.push(outline(box2, "hover"));
      }
      let box = selectionBox(), parts = editable();
      if (box && (marks.push(outline(box, "selected")), parts.length === outermost(selected).length && parts.every(isSvg))) {
        let middle = { x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2 }, sides = !parts.some((p) => isText(p) || p.querySelector("text")), at = [["nw", box.left, box.top], ["ne", box.right, box.top], ["sw", box.left, box.bottom], ["se", box.right, box.bottom]];
        sides && (box.right - box.left) * scale > 36 && at.push(["n", middle.x, box.top], ["s", middle.x, box.bottom]), sides && (box.bottom - box.top) * scale > 36 && at.push(["w", box.left, middle.y], ["e", box.right, middle.y]);
        let size = 10 / scale;
        for (let [handle, x, y] of at)
          marks.push(shape("rect", { class: `handle ${handle}`, "data-handle": handle, x: x - size / 2, y: y - size / 2, width: size, height: size }));
      }
    }
    overlay.replaceChildren(...marks);
  }
  var ICONS = {
    fold: "M9 6l6 6-6 6",
    shown: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
    hidden: "M3 3l18 18M10 5.300c7-1 12 6.700 12 6.700s-1 1.800-3 3.700M6 7c-2.600 2-4 5-4 5s4 7 10 7c2 0 3.600-.7 5-1.600",
    locked: "M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3",
    unlocked: "M6 11h12v9H6zM8 11V7a4 4 0 0 1 7.700-1.500"
  };
  function icon(name) {
    let svg = shape("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
    return svg.append(shape("path", { d: ICONS[name] })), svg;
  }
  function toggle(name, title, act) {
    let button = document.createElement("button");
    return button.type = "button", button.title = title, button.setAttribute("aria-label", title), button.append(icon(name)), button.addEventListener("click", act), button;
  }
  var isHidden = (e) => e.style.display === "none", carried = [];
  function layerRow(element, depth) {
    let item = document.createElement("li"), row = document.createElement("div"), parts = childParts(element), name = nameOf(element), locked = element.hasAttribute("data-locked");
    if (row.className = "row", row.style.setProperty("--depth", String(depth)), row.classList.toggle("is-selected", selected.includes(element)), row.classList.toggle("is-hidden", isHidden(element)), parts.length) {
      let fold = toggle("fold", `${unfolded.has(element) ? "Close" : "Open"} ${name}`, () => {
        unfolded.has(element) ? unfolded.delete(element) : unfolded.add(element), listLayers();
      });
      fold.classList.add("fold"), fold.setAttribute("aria-expanded", String(unfolded.has(element))), row.append(fold);
    }
    let main = document.createElement("button");
    main.type = "button", main.className = "name", main.textContent = name, main.setAttribute("aria-pressed", String(selected.includes(element))), main.addEventListener("click", (event) => {
      endText(), event.shiftKey || event.metaKey || event.ctrlKey ? select(selected.includes(element) ? selected.filter((e) => e !== element) : [...selected, element]) : select([element]);
    }), main.addEventListener("dblclick", () => isText(element) ? beginText(element) : rename(element)), main.addEventListener("pointerenter", () => {
      hovered = element, draw();
    }), main.addEventListener("pointerleave", () => {
      hovered = null, draw();
    }), row.append(main);
    let lock = toggle(locked ? "locked" : "unlocked", `${locked ? "Unlock" : "Lock"} ${name}`, () => change(locked ? "Unlock" : "Lock", () => locked ? element.removeAttribute("data-locked") : element.setAttribute("data-locked", ""))), eye = toggle(isHidden(element) ? "hidden" : "shown", `${isHidden(element) ? "Show" : "Hide"} ${name}`, () => change(isHidden(element) ? "Show" : "Hide", () => {
      let { style } = element;
      isHidden(element) ? style.removeProperty("display") : style.setProperty("display", "none"), element.getAttribute("style") || element.removeAttribute("style");
    }));
    lock.classList.toggle("is-on", locked), eye.classList.toggle("is-on", isHidden(element)), row.append(lock, eye), row.draggable = !0, row.addEventListener("dragstart", (event) => {
      endText(), carried = selected.includes(element) ? inOrder(outermost(selected)) : [element], event.dataTransfer.effectAllowed = "move", event.dataTransfer.setData("text/plain", name);
    });
    let place = (event) => {
      if (!carried.length || carried.some((c) => c.contains(element)) || !isSvg(element)) return null;
      let r = row.getBoundingClientRect(), y = (event.clientY - r.top) / r.height;
      return element.localName === "g" && y > 0.28 && y < 0.72 ? "into" : y < 0.5 ? "above" : "below";
    };
    if (row.addEventListener("dragover", (event) => {
      let where = place(event);
      where && (event.preventDefault(), row.dataset.drop = where);
    }), row.addEventListener("dragleave", () => {
      delete row.dataset.drop;
    }), row.addEventListener("dragend", () => {
      carried = [];
    }), row.addEventListener("drop", (event) => {
      let where = place(event);
      if (!where) return;
      event.preventDefault();
      let moving = carried;
      carried = [], change(`Reorder ${label(moving)}`, () => {
        let next = null;
        if (where !== "into")
          for (next = where === "above" ? element.nextSibling : element; next && moving.includes(next); ) next = next.nextSibling;
        reparent(moving, where === "into" ? element : element.parentElement, next), selected = moving;
      }), select(selected);
    }), item.append(row), parts.length && unfolded.has(element)) {
      let list = document.createElement("ul");
      list.append(...parts.toReversed().map((p) => layerRow(p, depth + 1))), item.append(list);
    }
    return item;
  }
  function listLayers() {
    let focused = document.activeElement?.closest("#layers") ? document.activeElement.getAttribute("aria-label") ?? document.activeElement.textContent : null, list = document.createElement("ul");
    list.append(...rootParts(doc).toReversed().map((p) => layerRow(p, 0)));
    let top = layers.scrollTop;
    layers.replaceChildren(list), layers.scrollTop = top, focused && [...layers.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === focused)?.focus({ preventScroll: !0 }), layers.querySelector(".is-selected")?.scrollIntoView({ block: "nearest" });
  }
  function rename(element) {
    let row = [...layers.querySelectorAll(".row.is-selected .name")][0];
    if (!row) return;
    let input = document.createElement("input");
    input.className = "name", input.value = nameOf(element), input.setAttribute("aria-label", "Layer name"), row.replaceWith(input), input.select();
    let done = !1, finish = (keep) => {
      if (done) return;
      done = !0;
      let name = input.value.trim();
      keep && name && name !== nameOf(element) ? change("Rename", () => element.setAttribute("data-name", name)) : listLayers();
    };
    input.addEventListener("keydown", (event) => {
      event.stopPropagation(), event.key === "Enter" && finish(!0), event.key === "Escape" && finish(!1);
    }), input.addEventListener("blur", () => finish(!0));
  }
  var swatch = null, colorBox = $("#colors");
  function listColors() {
    let scope = selected.length ? selected : allParts(doc).filter((e) => !childParts(e).length), colors = session ? [] : colorsIn(scope, doc);
    if ($("#colors-title").textContent = session ? "Letter color" : selected.length ? "Colors in this part" : "Poster colors", session) {
      let style = doc.defaultView.getComputedStyle(session.styledElement());
      colors.push({ hex: toHex(isSvg(session.element) ? style.fill : style.color) ?? "#000000", uses: [] });
    }
    colorBox.replaceChildren(...colors.slice(0, 12).map((color) => {
      let label2 = document.createElement("label"), input = document.createElement("input"), code = document.createElement("span");
      return input.type = "color", input.value = color.hex, code.textContent = color.hex.toUpperCase(), input.setAttribute("aria-label", `Change ${color.hex.toUpperCase()}`), input.addEventListener("input", () => {
        swatch = color, code.textContent = input.value.toUpperCase(), session ? session.style({ [isSvg(session.element) ? "fill" : "color"]: input.value }) : recolor(color, input.value);
      }), input.addEventListener("change", () => {
        swatch = null, session ? typing.focus({ preventScroll: !0 }) : commit("Change color");
      }), label2.append(input, code), label2;
    }));
  }
  var fontSelect = $("#font"), sizeInput = $("#size"), family = (value) => value.split(",")[0].trim().replace(/^["']|["']$/g, ""), WEIGHTS = { 100: "Thin", 200: "Extra light", 300: "Light", 400: "Regular", 500: "Medium", 600: "Semibold", 700: "Bold", 800: "Extra bold", 900: "Black" };
  function inspect() {
    if (swatch) return;
    listColors();
    let texts = session ? [session.styledElement()] : selected.filter(isText);
    if ($("#type").hidden = !texts.length, !texts.length) return;
    let style = doc.defaultView.getComputedStyle(texts[0]);
    document.activeElement !== sizeInput && (sizeInput.value = String(Math.round(parseFloat(style.fontSize))));
    let loaded = /* @__PURE__ */ new Map();
    for (let face of doc.fonts) {
      let name = family(face.family), weight = face.weight === "normal" ? "400" : face.weight === "bold" ? "700" : face.weight;
      face.style === "normal" && loaded.set(`${name}|${weight}`, `${name} ${WEIGHTS[weight] ?? weight}`);
    }
    let now = `${family(style.fontFamily)}|${style.fontWeight}`;
    loaded.has(now) || loaded.set(now, `${family(style.fontFamily)} ${WEIGHTS[style.fontWeight] ?? style.fontWeight}`), fontSelect.replaceChildren(...[...loaded].sort((a, b) => a[1].localeCompare(b[1])).map(([value, name]) => new Option(name, value, !1, value === now)));
  }
  function styleLetters(styles, name) {
    session ? (session.style(styles), typing.focus({ preventScroll: !0 })) : change(name, () => selected.filter(isText).forEach((t) => styleText(t, styles)));
  }
  fontSelect.addEventListener("change", () => {
    let [name, weight] = fontSelect.value.split("|");
    styleLetters({ "font-family": `'${name}', sans-serif`, "font-weight": weight }, "Change font");
  });
  sizeInput.addEventListener("change", () => {
    let size = Math.min(1200, Math.max(8, Number(sizeInput.value) || 0));
    styleLetters({ "font-size": `${size}px` }, "Change size");
  });
  function serialize(marked = []) {
    marked.forEach((e, i) => e.setAttribute("data-part", String(i + 1)));
    let copy = doc.documentElement.cloneNode(!0);
    return marked.forEach((e) => e.removeAttribute("data-part")), copy.querySelectorAll("[data-editor-ui]").forEach((node) => node.remove()), `<!doctype html>
${copy.outerHTML}
`;
  }
  function serializeMarked(parts) {
    let html = serialize(parts);
    return history.commit("", selected, selected), html;
  }
  function showAsk() {
    let parts = working?.parts ?? outermost(selected);
    $("#ask-tag").hidden = !parts.length, $("#ask-parts").textContent = parts.length ? label(parts) : "", $("#ask-clear").hidden = !!working, askInput.disabled = !!working || !parts.length, askInput.placeholder = parts.length ? "What should change?" : "Select a part first", $("#ask-send").disabled = !!working || !parts.length || !askInput.value.trim(), $("#ask-stop").hidden = !working;
  }
  async function failure(response) {
    let detail = await response.json().then((data) => data.detail, () => null);
    return new Error(typeof detail == "string" ? detail : `The request failed (${response.status}).`);
  }
  function say(text, done) {
    reply.hidden = !1, $("#reply-text").textContent = text;
    let back = $("#reply-undo");
    back.hidden = !done, back.onclick = () => {
      if (history.current !== done) return say("You made other changes after this one. Undo those first.");
      undo(), say("Back to how it was.");
    };
  }
  async function ask(note) {
    endText();
    let parts = inOrder(editable());
    if (!parts.length || working) return;
    let started = Date.now(), abort = new AbortController(), html = serializeMarked(parts);
    working = { parts, started, abort }, askInput.value = "";
    let names = label(parts), tick = () => say(`${designer} is working on ${names}, ${Math.round((Date.now() - started) / 1e3)} s`);
    tick();
    let timer = setInterval(tick, 1e3);
    refresh();
    try {
      let response = await fetch(`${api}/ask`, { method: "POST", headers, signal: abort.signal, body: JSON.stringify({ html, note, parts: parts.length }) });
      if (!response.ok) throw await failure(response);
      let answer = await response.json();
      clearInterval(timer), working = null, endText();
      let before = selected, kept = parts.some((p) => selected.includes(p)), fresh = [];
      for (let { part, markup } of answer.parts) {
        let old = parts[part - 1];
        if (!old?.isConnected) continue;
        let drawn = parse(markup, isSvg(old));
        drawn && (old.id && (drawn.id = old.id), old.hasAttribute("data-name") && drawn.setAttribute("data-name", old.getAttribute("data-name")), unfolded.has(old) && unfolded.add(drawn), old.replaceWith(drawn), fresh.push(drawn));
      }
      fresh.length && kept ? selected = fresh : selected = selected.filter((e) => e.isConnected);
      let changed = history.commit(`${designer}: ${note}`, before, selected);
      refresh(), say(answer.say, changed ? history.current : null);
    } catch (error) {
      askInput.value ||= note, say(abort.signal.aborted ? "Stopped. Nothing changed." : `${error.message} Nothing changed.`);
    } finally {
      clearInterval(timer), working = null, refresh();
    }
  }
  function parse(markup, svg) {
    let inert = new DOMParser().parseFromString(svg ? `<svg xmlns="${SVG2}">${markup}</svg>` : markup, "text/html"), root = svg ? inert.querySelector("svg") : inert.body, element = root?.firstElementChild;
    return !element || root.childElementCount !== 1 ? null : (element.removeAttribute("data-part"), doc.importNode(element, !0));
  }
  askForm.addEventListener("submit", (event) => {
    event.preventDefault();
    let note = askInput.value.trim();
    note && ask(note);
  });
  askInput.addEventListener("input", showAsk);
  askInput.addEventListener("focus", endText);
  askInput.addEventListener("keydown", (event) => {
    event.stopPropagation(), event.key === "Enter" && !event.shiftKey && !event.isComposing ? (event.preventDefault(), askForm.requestSubmit()) : event.key === "Escape" && askInput.blur();
  });
  $("#ask-clear").addEventListener("click", () => select([]));
  $("#ask-stop").addEventListener("click", () => working?.abort.abort());
  async function save() {
    if (endText(), saving || !history.dirty) return;
    saving = !0;
    let edit = history.current, html = serialize();
    errorBox.hidden = !0, refresh();
    try {
      let response = await fetch(api, { method: "PUT", headers, body: JSON.stringify({ html }) });
      if (!response.ok) throw await failure(response);
      let result = await response.json();
      history.markSaved(edit), $("#issues").hidden = !result.issues.length, $("#issues ul").replaceChildren(...result.issues.map((issue) => {
        let item = document.createElement("li");
        return item.textContent = issue, item;
      }));
      for (let [link, url] of [["#png-link", result.png], ["#pdf-link", result.pdf]]) $(link).href = `${url}?v=${Date.now()}`;
    } catch (error) {
      errorBox.textContent = `${error.message} Your changes are still here. Try to save again.`, errorBox.hidden = !1;
    } finally {
      saving = !1, refresh();
    }
  }
  function refresh() {
    if (!doc) return;
    hovered && !hovered.isConnected && (hovered = null);
    let parts = editable();
    buttons.undo.disabled = !history.canUndo, buttons.redo.disabled = !history.canRedo, buttons.save.disabled = saving || !history.dirty, buttons.save.textContent = saving ? "Saving" : "Save", buttons.group.disabled = parts.length < 2 || !parts.every(isSvg), buttons.ungroup.disabled = !parts.some(canUngroup);
    for (let b of [buttons.forward, buttons.backward, buttons.copy, buttons.remove]) b.disabled = !parts.length;
    statusLabel.textContent = saving ? "Saving and exporting" : history.dirty ? "Not saved" : "Saved", listLayers(), inspect(), showAsk(), draw();
  }
  function fit() {
    let room = Math.min((workspace.clientWidth - 64) / 1080, (workspace.clientHeight - 64) / 1350);
    scale = zoom ?? Math.max(room, 0.15), stage.style.setProperty("--scale", String(scale)), $("#zoom-now").textContent = `${Math.round(scale * 100)}%`, draw();
  }
  function zoomTo(next, around) {
    let r = stage.getBoundingClientRect(), w = workspace.getBoundingClientRect(), at = around ?? { x: w.left + w.width / 2, y: w.top + w.height / 2 }, point = { x: (at.x - r.left) / scale, y: (at.y - r.top) / scale };
    zoom = next === null ? null : Math.min(8, Math.max(0.15, next)), fit();
    let now = stage.getBoundingClientRect();
    workspace.scrollBy(now.left + point.x * scale - at.x, now.top + point.y * scale - at.y);
  }
  workspace.addEventListener("wheel", (event) => {
    !event.ctrlKey && !event.metaKey || (event.preventDefault(), zoomTo(scale * Math.exp(-event.deltaY * 0.01), { x: event.clientX, y: event.clientY }));
  }, { passive: !1 });
  workspace.addEventListener("pointerdown", (event) => {
    event.target === workspace && (endText(), select([]));
  });
  $("#zoom-in").addEventListener("click", () => zoomTo(scale * 1.25));
  $("#zoom-out").addEventListener("click", () => zoomTo(scale / 1.25));
  $("#zoom-now").addEventListener("click", () => zoomTo(null));
  buttons.undo.addEventListener("click", undo);
  buttons.redo.addEventListener("click", redo);
  buttons.save.addEventListener("click", () => {
    save();
  });
  buttons.group.addEventListener("click", group);
  buttons.ungroup.addEventListener("click", ungroup);
  buttons.forward.addEventListener("click", () => reorder(1));
  buttons.backward.addEventListener("click", () => reorder(-1));
  buttons.copy.addEventListener("click", duplicate);
  buttons.remove.addEventListener("click", remove);
  document.addEventListener("keydown", (event) => {
    if (!doc) return;
    let command = event.metaKey || event.ctrlKey, key = event.key.toLowerCase(), field = event.target.matches("input, select, textarea") && event.target !== typing, act = (run) => {
      event.preventDefault(), run();
    };
    if (command && key === "s") return act(() => {
      save();
    });
    if (field) return;
    if (command && key === "z") return act(event.shiftKey ? redo : undo);
    if (command && key === "y") return act(redo);
    if (session) return;
    if (command && key === "g") return act(event.shiftKey ? ungroup : group);
    if (command && key === "d") return act(duplicate);
    if (command && (key === "=" || key === "+")) return act(() => zoomTo(scale * 1.25));
    if (command && key === "-") return act(() => zoomTo(scale / 1.25));
    if (command && key === "0") return act(() => zoomTo(null));
    if (command) return;
    if (key === "]") return act(() => reorder(1));
    if (key === "[") return act(() => reorder(-1));
    if (key === "delete" || key === "backspace") return act(remove);
    if (key === "escape") return act(() => select(open ? [open] : []));
    let button = event.target.closest("button, a");
    if (key === "enter" && !button && selected.length === 1) {
      if (isText(selected[0])) return act(() => beginText(selected[0]));
      let first = childParts(selected[0]).at(-1);
      if (first) return act(() => select([first]));
    }
    let far = event.shiftKey ? 10 : 1, arrows = { arrowleft: [-far, 0], arrowright: [far, 0], arrowup: [0, -far], arrowdown: [0, far] };
    arrows[key] && selected.length && act(() => nudge(...arrows[key]));
  });
  window.addEventListener("beforeunload", (event) => {
    (history?.dirty || session) && event.preventDefault();
  });
  new ResizeObserver(fit).observe(workspace);
  async function load() {
    try {
      let response = await fetch(api);
      if (!response.ok) throw await failure(response);
      let html = await response.text(), ready = new Promise((resolve) => frame.addEventListener("load", resolve, { once: !0 }));
      frame.srcdoc = `<meta data-editor-ui http-equiv="Content-Security-Policy" content="${POSTER_CSP}">${html}`, await ready;
      let loaded = frame.contentDocument;
      await loaded.fonts.ready, measureWith(loaded), history = new History(loaded.documentElement), doc = loaded, fit(), refresh(), page.dataset.ready = "";
    } catch (error) {
      statusLabel.textContent = "", errorBox.textContent = `The poster did not open. ${error.message}`, errorBox.hidden = !1;
    }
  }
  load();
})();
