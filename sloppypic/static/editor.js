"use strict";
(() => {
  // src/geometry.ts
  var isSvg = (node) => node.namespaceURI === "http://www.w3.org/2000/svg", isSvgText = (element) => isSvg(element) && element.localName === "text", isImage = (element) => (element.localName === "img" || element.localName === "image") && element.hasAttribute("data-asset"), isHtmlGroup = (element) => !isSvg(element) && element.hasAttribute("data-group"), round = (value, digits = 3) => Number(value.toFixed(digits));
  function matrixOf(element) {
    let m = element.getScreenCTM();
    return m ? new DOMMatrix([m.a, m.b, m.c, m.d, m.e, m.f]) : new DOMMatrix();
  }
  function turnOf(element) {
    let all = new DOMMatrix();
    for (let e = element; e; e = e.parentElement) {
      let style = e.ownerDocument.defaultView.getComputedStyle(e), own = new DOMMatrix();
      if (style.rotate !== "none" && own.rotateSelf(parseFloat(style.rotate)), style.scale !== "none") {
        let [x, y = x] = style.scale.split(" ").map(Number);
        own.scaleSelf(x, y);
      }
      style.transform !== "none" && own.multiplySelf(new DOMMatrix(style.transform)), own.e = own.f = 0, all = own.multiply(all);
    }
    return all;
  }
  function parentMatrix(element) {
    let parent = element.parentNode;
    return parent && isSvg(parent) ? matrixOf(parent) : turnOf(element.parentElement);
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
    let translate = { x: 0, y: 0 }, rotate = 0;
    if (!isSvg(element)) {
      let box = element, style = box.ownerDocument.defaultView.getComputedStyle(box), [x = "0", y = "0"] = style.translate === "none" ? [] : style.translate.split(" "), px = (value, size) => parseFloat(value) * (value.endsWith("%") ? size / 100 : 1);
      translate = { x: px(x, box.offsetWidth), y: px(y, box.offsetHeight) }, rotate = style.rotate === "none" ? 0 : parseFloat(style.rotate);
    }
    let frame2 = isImage(element) ? frameOf(element) : null;
    return { element, parent, transform: element.getAttribute("transform") ?? "", translate, rotate, frame: frame2 };
  }
  function moveFrom({ element, parent, transform, translate }, dx, dy) {
    let back = parent.inverse(), x = back.a * dx + back.c * dy, y = back.b * dx + back.d * dy;
    if (!isSvg(element)) {
      element.style.translate = `${round(translate.x + x)}px ${round(translate.y + y)}px`;
      return;
    }
    setTransform(element, prepend(new DOMMatrix([1, 0, 0, 1, x, y]), transform));
  }
  function scaleFrom({ element, parent, transform, frame: frame2 }, anchor, sx, sy) {
    if (!isSvg(element)) {
      if (!frame2) return;
      let { matrix: m, rect } = frame2, old = middleOf(frame2), width = rect.width * Math.hypot(m.a * sx, m.b * sy) / Math.hypot(m.a, m.b), height = rect.height * Math.hypot(m.c * sx, m.d * sy) / Math.hypot(m.c, m.d);
      setBox(element, { x: anchor.x + (old.x - anchor.x) * sx, y: anchor.y + (old.y - anchor.y) * sy }, width, height);
      return;
    }
    let onCanvas = new DOMMatrix().translate(anchor.x, anchor.y).scale(sx, sy).translate(-anchor.x, -anchor.y);
    setTransform(element, prepend(parent.inverse().multiply(onCanvas).multiply(parent), transform));
  }
  function turnFrom({ element, parent, transform, rotate }, around, degrees) {
    if (isSvg(element)) {
      let onCanvas = new DOMMatrix().translate(around.x, around.y).rotate(degrees).translate(-around.x, -around.y);
      return setTransform(element, prepend(parent.inverse().multiply(onCanvas).multiply(parent), transform));
    }
    let turned = Math.round((((rotate + degrees + 180) % 360 + 360) % 360 - 180) * 100) / 100;
    element.style.rotate = turned ? `${turned}deg` : "none", recenter(element, around);
  }
  function frameOf(element) {
    if (isSvg(element)) {
      let { x, y, width: width2, height: height2 } = element.getBBox();
      return width2 && height2 ? { matrix: matrixOf(element), rect: { x, y, width: width2, height: height2 } } : null;
    }
    let { style, across, down } = edgesOf(element), inside2 = style.boxSizing === "border-box", width = parseFloat(style.width) - (inside2 ? across[0] + across[1] : 0), height = parseFloat(style.height) - (inside2 ? down[0] + down[1] : 0);
    if (!(width > 0 && height > 0)) return null;
    let r = element.getBoundingClientRect(), matrix = turnOf(element);
    return matrix.e = (r.left + r.right) / 2, matrix.f = (r.top + r.bottom) / 2, { matrix, rect: { x: (across[0] - across[1] - width) / 2, y: (down[0] - down[1] - height) / 2, width, height } };
  }
  function edgesOf(element) {
    let style = element.ownerDocument.defaultView.getComputedStyle(element), edge = (side) => parseFloat(style[`border${side}Width`]) + parseFloat(style[`padding${side}`]);
    return { style, across: [edge("Left"), edge("Right")], down: [edge("Top"), edge("Bottom")] };
  }
  var middleOf = ({ matrix, rect }) => toCanvas(matrix, rect.x + rect.width / 2, rect.y + rect.height / 2);
  function cornersOf({ matrix, rect }) {
    let { x, y, width, height } = rect;
    return [[x, y], [x + width, y], [x + width, y + height], [x, y + height]].map(([a, b]) => toCanvas(matrix, a, b));
  }
  function setFrame(element, frame2, rect) {
    if (!isSvg(element)) return setBox(element, middleOf({ matrix: frame2.matrix, rect }), rect.width, rect.height);
    grip(element);
    let names = ["x", "y", "width", "height"];
    for (let name of names)
      element.style.removeProperty(name), element.setAttribute(name, String(round(rect[name])));
    let now = element.getBBox();
    for (let name of names) Math.abs(now[name] - rect[name]) > 0.1 && element.style.setProperty(name, `${round(rect[name])}px`);
  }
  function setBox(element, middle, width, height) {
    let { style, across, down } = edgesOf(element), inside2 = style.boxSizing === "border-box";
    element.style.width = `${round(width + (inside2 ? across[0] + across[1] : 0))}px`, element.style.height = `${round(height + (inside2 ? down[0] + down[1] : 0))}px`;
    let now = frameOf(element);
    now && (Math.abs(now.rect.width - width) > 0.1 || Math.abs(now.rect.height - height) > 0.1) && Object.assign(element.style, { maxWidth: "none", maxHeight: "none", minWidth: "0", minHeight: "0", flexShrink: "0" }), recenter(element, middle);
  }
  function recenter(element, middle) {
    let frame2 = isImage(element) ? frameOf(element) : null;
    if (!frame2) return;
    let now = middleOf(frame2);
    Math.hypot(middle.x - now.x, middle.y - now.y) > 0.01 && moveFrom(grip(element), middle.x - now.x, middle.y - now.y);
  }
  function angleOf({ matrix: m }) {
    let mirrored = m.a * m.d - m.b * m.c < 0 ? -1 : 1;
    return Math.atan2(m.b * mirrored, m.a * mirrored) * 180 / Math.PI;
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
      if (isSvg(element) && element.localName === "g" || isHtmlGroup(element))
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
  }, assetNames = /* @__PURE__ */ new Map(), seen = (element) => !UNSEEN.has(element.localName.toLowerCase()), isCanvas = (element) => element.localName === "svg" && element.parentElement?.localName === "body", isText = (element) => isSvgText(element) || !isSvg(element) && [...element.childNodes].some((n) => n.nodeType === 3 && n.data.trim() !== "");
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
    if (isImage(element)) return assetNames.get(element.getAttribute("data-asset")) ?? "Picture";
    if (isText(element)) return element.textContent.replace(/\s+/g, " ").trim() || "Empty text";
    if (element.id) return readable(element.id);
    if (element.localName === "use") {
      let link = element.getAttribute("href") ?? element.getAttribute("xlink:href") ?? "";
      return link.length > 1 ? `${readable(link.slice(1))} copy` : "Copy";
    }
    return isHtmlGroup(element) ? "Group" : SHAPES[element.localName] ?? "Part";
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
  function backdropAt(doc2, x, y) {
    return doc2.elementsFromPoint(x, y).find((e) => isImage(e) && !isLocked(pathTo(e, doc2))) ?? null;
  }
  function pick(path, open2) {
    let inside2 = open2 ? path.indexOf(open2) : -1;
    return inside2 >= 0 && path[inside2 + 1] ? path[inside2 + 1] : path.find((e) => {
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
    sealed = null;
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
    /** Later changes may not join the edit that is being saved. */
    seal() {
      this.sealed = this.current;
    }
    markSaved(edit) {
      this.saved = edit;
    }
    /** Turn everything that changed since the last commit into one edit, or add it to `into`. */
    commit(label2, selectedBefore, selectedAfter, into = null) {
      let steps = this.takeSteps();
      return steps.length ? into && into === this.current && into !== this.sealed && !this.canRedo ? (into.steps.push(...steps), into.selectedAfter = selectedAfter, !0) : (this.edits.length = this.position, this.edits.push({ label: label2, steps, selectedBefore, selectedAfter }), this.position += 1, !0) : !1;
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

  // src/edits.ts
  var WHOLE = { x: 0, y: 0, width: 1, height: 1 };
  function editOf(element) {
    try {
      return JSON.parse(element.getAttribute("data-edit") || "{}");
    } catch {
      return {};
    }
  }
  var sameEdit = (a, b) => {
    let text = (edit) => JSON.stringify(Object.entries(edit).filter(([, v]) => v !== void 0 && v !== !1).sort(([x], [y]) => x.localeCompare(y)));
    return text(a) === text(b);
  };
  function orientation(edit) {
    let flip = edit.flip ?? "";
    return new DOMMatrix().translate(0.5, 0.5).scale(flip.includes("h") ? -1 : 1, flip.includes("v") ? -1 : 1).rotate(edit.turn ?? 0).translate(-0.5, -0.5);
  }
  function through(matrix, r) {
    let a = matrix.transformPoint({ x: r.x, y: r.y }), b = matrix.transformPoint({ x: r.x + r.width, y: r.y + r.height });
    return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) };
  }
  var inside = (outer, part) => ({
    x: outer.x + part.x * outer.width,
    y: outer.y + part.y * outer.height,
    width: part.width * outer.width,
    height: part.height * outer.height
  }), cropRect = ({ crop }) => crop ? { x: crop[0], y: crop[1], width: crop[2], height: crop[3] } : WHOLE;
  function wholeOf(shown, edit) {
    let part = through(orientation(edit), cropRect(edit)), width = shown.width / part.width, height = shown.height / part.height;
    return { x: shown.x - part.x * width, y: shown.y - part.y * height, width, height };
  }
  function cropFor(whole, shown, edit) {
    let part = through(orientation(edit).inverse(), {
      x: (shown.x - whole.x) / whole.width,
      y: (shown.y - whole.y) / whole.height,
      width: shown.width / whole.width,
      height: shown.height / whole.height
    }), digits = (value) => Math.round(value * 1e4) / 1e4, x = digits(Math.min(Math.max(part.x, 0), 0.99)), y = digits(Math.min(Math.max(part.y, 0), 0.99)), width = digits(Math.min(Math.max(part.width, 0.01), 1 - x)), height = digits(Math.min(Math.max(part.height, 0.01), 1 - y));
    return x === 0 && y === 0 && width === 1 && height === 1 ? void 0 : [x, y, width, height];
  }
  function sizeOf(card, edit) {
    let part = cropRect(edit), [width, height] = [part.width * card.width, part.height * card.height];
    return edit.turn === 90 || edit.turn === 270 ? { width: height, height: width } : { width, height };
  }
  function marginOf(card, edit) {
    let { width, height } = sizeOf(card, edit), margin = (edit.outline?.width ?? 0) / 1e3 * Math.max(width, height);
    return { x: margin / width, y: margin / height };
  }
  var position = (value, room) => value.endsWith("%") ? parseFloat(value) / 100 * room : parseFloat(value) || 0;
  function drawnIn(element, rect, ratio) {
    let fit2, at;
    if (isSvg(element)) {
      let { align, meetOrSlice } = element.preserveAspectRatio.baseVal;
      fit2 = align === 1 ? "fill" : meetOrSlice === 2 ? "cover" : "contain", at = (width2, height2) => [(align - 2) % 3 / 2 * width2, Math.floor((align - 2) / 3) / 2 * height2];
    } else {
      let style = element.ownerDocument.defaultView.getComputedStyle(element);
      fit2 = style.objectFit === "scale-down" ? "contain" : style.objectFit === "none" ? "cover" : style.objectFit;
      let [x2 = "50%", y2 = "50%"] = style.objectPosition.split(" ");
      at = (width2, height2) => [position(x2, width2), position(y2, height2)];
    }
    if (fit2 === "fill") return { rect, covers: !1 };
    let width = rect.width / rect.height > ratio === (fit2 === "cover") ? rect.width : rect.height * ratio, height = width / ratio, [x, y] = at(rect.width - width, rect.height - height);
    return { rect: { x: rect.x + x, y: rect.y + y, width, height }, covers: fit2 === "cover" && Math.abs(rect.width / rect.height / ratio - 1) > 2e-3 };
  }
  function viewOf(element, card) {
    let frame2 = frameOf(element);
    if (!frame2) return null;
    let edit = editOf(element), size = sizeOf(card, edit), margin = marginOf(card, edit), ratio = size.width * (1 + 2 * margin.x) / (size.height * (1 + 2 * margin.y)), drawn = drawnIn(element, frame2.rect, ratio), width = drawn.rect.width / (1 + 2 * margin.x), height = drawn.rect.height / (1 + 2 * margin.y), shown = { x: drawn.rect.x + margin.x * width, y: drawn.rect.y + margin.y * height, width, height };
    if (!drawn.covers) return { frame: frame2, edit, shown };
    let box = frame2.rect, left = Math.max(shown.x, box.x), top = Math.max(shown.y, box.y), seen2 = {
      x: left,
      y: top,
      width: Math.min(shown.x + shown.width, box.x + box.width) - left,
      height: Math.min(shown.y + shown.height, box.y + box.height) - top
    };
    return { frame: frame2, edit: { ...edit, crop: cropFor(wholeOf(shown, edit), seen2, edit) }, shown: seen2 };
  }
  function follow({ edit, shown }, next) {
    let place = shown;
    ((next.turn ?? 0) - (edit.turn ?? 0)) % 180 && (place = {
      x: shown.x + (shown.width - shown.height) / 2,
      y: shown.y + (shown.height - shown.width) / 2,
      width: shown.height,
      height: shown.width
    });
    let whole = wholeOf(place, { ...next, crop: edit.crop });
    return inside(whole, through(orientation(next), cropRect(next)));
  }
  function setShown(element, frame2, shown, card, edit) {
    let margin = marginOf(card, edit);
    setFrame(element, frame2, {
      x: shown.x - margin.x * shown.width,
      y: shown.y - margin.y * shown.height,
      width: shown.width * (1 + 2 * margin.x),
      height: shown.height * (1 + 2 * margin.y)
    }), stretch(element);
  }
  function stretch(element) {
    isSvg(element) ? element.setAttribute("preserveAspectRatio", "none") : element.ownerDocument.defaultView.getComputedStyle(element).objectFit !== "fill" && (element.style.objectFit = "fill");
  }
  function loosen(element, card) {
    let view = viewOf(element, card);
    view && sameEdit(view.edit, editOf(element)) && setShown(element, view.frame, view.shown, card, view.edit);
  }
  var clamp = (value, low, high) => Math.min(Math.max(value, low), Math.max(low, high));
  function pull(start, side, to, ratio, whole) {
    let west = side.includes("w"), north = side.includes("n"), across = west || side.includes("e"), down = north || side.includes("s"), [right, bottom] = [whole.x + whole.width, whole.y + whole.height], fixed = { x: west ? start.x + start.width : start.x, y: north ? start.y + start.height : start.y }, least = { width: whole.width * 0.03, height: whole.height * 0.03 }, { width, height } = start;
    across && (width = clamp(west ? fixed.x - to.x : to.x - fixed.x, least.width, west ? fixed.x - whole.x : right - fixed.x)), down && (height = clamp(north ? fixed.y - to.y : to.y - fixed.y, least.height, north ? fixed.y - whole.y : bottom - fixed.y));
    let middle = { x: start.x + start.width / 2, y: start.y + start.height / 2 };
    if (ratio) {
      let roomX = across ? west ? fixed.x - whole.x : right - fixed.x : 2 * Math.min(middle.x - whole.x, right - middle.x), roomY = down ? north ? fixed.y - whole.y : bottom - fixed.y : 2 * Math.min(middle.y - whole.y, bottom - middle.y);
      width = across && down ? Math.max(width, height * ratio) : across ? width : height * ratio, width = Math.min(Math.max(width, least.width, least.height * ratio), roomX, roomY * ratio), height = width / ratio;
    }
    return {
      x: across ? west ? fixed.x - width : fixed.x : middle.x - width / 2,
      y: down ? north ? fixed.y - height : fixed.y : middle.y - height / 2,
      width,
      height
    };
  }
  function reshape(shown, ratio, whole) {
    let width = Math.min(Math.sqrt(shown.width * shown.height * ratio), whole.width, whole.height * ratio), height = width / ratio;
    return {
      x: clamp(shown.x + (shown.width - width) / 2, whole.x, whole.x + whole.width - width),
      y: clamp(shown.y + (shown.height - height) / 2, whole.y, whole.y + whole.height - height),
      width,
      height
    };
  }
  function cover(whole, shown) {
    return {
      ...whole,
      x: clamp(whole.x, shown.x + shown.width - whole.width, shown.x),
      y: clamp(whole.y, shown.y + shown.height - whole.height, shown.y)
    };
  }

  // src/brush.ts
  function layer(width, height) {
    let canvas = document.createElement("canvas");
    return canvas.width = width, canvas.height = height, canvas.getContext("2d");
  }
  var Brush = class {
    /** `visible` holds the alpha to start from, or its brightness when it is a painted mask. */
    constructor(canvas, image, size, visible, painted) {
      this.canvas = canvas;
      this.image = image;
      let scale2 = Math.min(1, 2048 / Math.max(size.width, size.height));
      if (this.width = canvas.width = Math.max(1, Math.round(size.width * scale2)), this.height = canvas.height = Math.max(1, Math.round(size.height * scale2)), [this.first, this.mask, this.lit] = [0, 0, 0].map(() => layer(this.width, this.height)), visible && this.first.drawImage(visible, 0, 0, this.width, this.height), visible && painted) {
        let pixels = this.first.getImageData(0, 0, this.width, this.height);
        for (let i = 0; i < pixels.data.length; i += 4) pixels.data[i + 3] = pixels.data[i];
        this.first.putImageData(pixels, 0, 0);
      }
      this.first.globalCompositeOperation = visible ? "source-in" : "source-over", this.first.fillStyle = "#fff", this.first.fillRect(0, 0, this.width, this.height), this.mask.drawImage(this.first.canvas, 0, 0), this.show();
    }
    canvas;
    image;
    width;
    height;
    first;
    // what could be seen at the start
    mask;
    // its alpha is what can be seen now
    lit;
    strokes = [];
    waiting = 0;
    get touched() {
      return this.strokes.length > 0;
    }
    start(point, width, erase) {
      this.strokes.push({ erase, width, points: [point] }), this.paint(this.strokes.at(-1), 0), this.show();
    }
    extend(point) {
      let stroke = this.strokes.at(-1);
      stroke.points.push(point), this.paint(stroke, stroke.points.length - 2), this.show();
    }
    undo() {
      if (this.strokes.pop()) {
        this.mask.globalCompositeOperation = "copy", this.mask.drawImage(this.first.canvas, 0, 0);
        for (let stroke of this.strokes) this.paint(stroke, 0);
        this.show();
      }
    }
    paint({ erase, width, points }, from) {
      let pen2 = this.mask;
      pen2.globalCompositeOperation = erase ? "destination-out" : "source-over", pen2.strokeStyle = "#fff", pen2.lineCap = pen2.lineJoin = "round", pen2.lineWidth = width, pen2.beginPath(), pen2.moveTo(points[from].x, points[from].y);
      for (let p of points.slice(points.length > 1 ? from + 1 : from)) pen2.lineTo(p.x, p.y);
      pen2.stroke();
    }
    /** The visible part, over a pale copy of all that can be brought back. */
    show() {
      this.waiting ||= requestAnimationFrame(() => {
        this.waiting = 0, this.lit.globalCompositeOperation = "copy", this.lit.drawImage(this.mask.canvas, 0, 0), this.lit.globalCompositeOperation = "source-in", this.lit.drawImage(this.image, 0, 0, this.width, this.height);
        let pen2 = this.canvas.getContext("2d");
        pen2.clearRect(0, 0, this.width, this.height), pen2.globalAlpha = 0.25, pen2.drawImage(this.image, 0, 0, this.width, this.height), pen2.globalAlpha = 1, pen2.drawImage(this.lit.canvas, 0, 0);
      });
    }
    /** White is visible, black is not. */
    file() {
      let pen2 = layer(this.width, this.height);
      return pen2.fillStyle = "#000", pen2.fillRect(0, 0, this.width, this.height), pen2.drawImage(this.mask.canvas, 0, 0), new Promise((resolve, reject) => pen2.canvas.toBlob((blob) => blob ? resolve(blob) : reject(new Error("The mask could not be saved.")), "image/png"));
    }
  };

  // src/controls.ts
  function gestures(input, use) {
    let gesture = null;
    return input.addEventListener("input", () => use(gesture ??= { step: null })), input.addEventListener("change", () => {
      gesture = null;
    }), () => gesture !== null;
  }
  function make(tag, className = "", text = "") {
    let element = document.createElement(tag);
    return className && (element.className = className), text && (element.textContent = text), element;
  }
  function button(text, act, className = "") {
    let element = make("button", className, text);
    return element.type = "button", element.addEventListener("click", act), element;
  }
  function slider(name, [min, max, usual], unit, use) {
    let row = make("label", "slider"), title = make("span", "", name), input = make("input"), shown = make("output");
    Object.assign(input, { type: "range", min: String(min), max: String(max), step: "1", title: "Double-click to reset" });
    let show = () => {
      shown.textContent = `${input.value}${unit}`;
      let part = (value) => (value - min) / (max - min) * 100, ends = [part(usual), part(Number(input.value))].sort((a, b) => a - b);
      input.style.setProperty("--from", `${ends[0]}%`), input.style.setProperty("--to", `${ends[1]}%`);
    }, busy = gestures(input, (gesture) => {
      show(), use(Number(input.value), gesture);
    });
    return input.addEventListener("dblclick", () => {
      input.value = String(usual), show(), use(usual, { step: null });
    }), row.append(title, input, shown), { row, name: title, input, set(value) {
      busy() || (input.value = String(Math.round(value)), show());
    } };
  }
  function colorRow(name, none, use) {
    let row = make("div", "color-row"), title = make("span", "", name), list = make("div", "swatches");
    row.setAttribute("role", "group");
    let input = make("input");
    input.type = "color";
    let busy = gestures(input, (gesture) => use(input.value.toUpperCase(), gesture)), known = "";
    return row.append(title, list), {
      row,
      name: title,
      set(value, palette) {
        row.setAttribute("aria-label", title.textContent), input.setAttribute("aria-label", `${title.textContent}: another color`), input.title = "Another color";
        let key = palette.join();
        (key !== known || !list.childElementCount) && (known = key, list.replaceChildren(...(none ? [null, ...palette] : palette).map((hex) => {
          let swatch2 = button("", () => use(hex, { step: null }), hex ? "swatch" : "swatch none");
          return hex && (swatch2.style.background = hex), swatch2.title = hex ?? none, swatch2.dataset.color = hex ?? "", swatch2.setAttribute("aria-label", `${title.textContent}: ${hex ?? none}`), swatch2;
        }), input));
        for (let swatch2 of list.querySelectorAll(".swatch")) swatch2.setAttribute("aria-pressed", String(swatch2.dataset.color === (value ?? "").toUpperCase()));
        value && !busy() && (input.value = value.toLowerCase());
      }
    };
  }

  // src/effects.ts
  var SIDE = 128, rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)), luminance = ([r, g, b]) => (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  function sample(image, edit) {
    let canvas = document.createElement("canvas");
    canvas.width = canvas.height = SIDE;
    let pen2 = canvas.getContext("2d", { willReadFrequently: !0 }), [x, y, w, h] = edit.crop ?? [0, 0, 1, 1], width = w * image.naturalWidth, height = h * image.naturalHeight, side = Math.min(width, height), m = orientation(edit);
    return pen2.setTransform(SIDE * m.a, SIDE * m.b, SIDE * m.c, SIDE * m.d, SIDE * m.e, SIDE * m.f), pen2.drawImage(image, x * image.naturalWidth + (width - side) / 2, y * image.naturalHeight + (height - side) / 2, side, side, 0, 0, 1, 1), pen2.getImageData(0, 0, SIDE, SIDE);
  }
  function preview(source, effect, colors, strength) {
    let result = new ImageData(new Uint8ClampedArray(source.data), SIDE, SIDE), { data } = result, inks = colors.map(rgb), put = (i, color) => {
      color ? data.set(color, i) : data[i + 3] = 0;
    }, light = (i) => luminance([source.data[i], source.data[i + 1], source.data[i + 2]]), cell = 5 + strength / 8, steps = 1 + Math.floor(strength / 10);
    for (let i = 0; effect && i < data.length; i += 4)
      if (effect === "gray") data.fill(light(i) * 255, i, i + 3);
      else if (effect === "duotone") {
        let l = light(i);
        put(i, inks[0].map((c, k) => c + (inks[1][k] - c) * l));
      } else if (effect === "stamp") put(i, light(i) < strength / 100 ? inks[0] : inks[1]);
      else if (effect === "grain") {
        let noise = (Math.random() - 0.5) * strength * 2;
        for (let k = 0; k < 3; k += 1) data[i + k] += noise;
      } else if (effect === "posterize")
        if (inks.length) {
          let far = (c) => c.reduce((sum, v, k) => sum + (v - source.data[i + k]) ** 2, 0);
          put(i, inks.reduce((a, b) => far(b) < far(a) ? b : a));
        } else for (let k = 0; k < 3; k += 1) data[i + k] = Math.round(data[i + k] / 255 * steps) / steps * 255;
      else {
        let x = i / 4 % SIDE, y = Math.floor(i / 4 / SIDE), u = Math.round((x + y) / Math.SQRT2 / cell) * cell, v = Math.round((y - x) / Math.SQRT2 / cell) * cell, cx = (u - v) / Math.SQRT2, cy = (u + v) / Math.SQRT2, at = 4 * (Math.min(SIDE - 1, Math.max(0, Math.round(cy))) * SIDE + Math.min(SIDE - 1, Math.max(0, Math.round(cx)))), radius = cell * 0.75 * Math.sqrt(1 - light(at));
        put(i, source.data[at + 3] > 128 && Math.hypot(x - cx, y - cy) < radius ? inks[0] : inks[1]);
      }
    return result;
  }

  // src/pictures.ts
  var $ = (selector) => document.querySelector(selector), SVG = "http://www.w3.org/2000/svg", XLINK = "http://www.w3.org/1999/xlink", RESHAPING = ["crop", "turn", "flip", "outline"], ADJUSTMENTS = [
    ["brightness", "Brightness", -100],
    ["contrast", "Contrast", -100],
    ["saturation", "Color", -100],
    ["warmth", "Warmth", -100],
    ["sharpness", "Sharpness", -100],
    ["blur", "Blur", 0]
  ], PLAIN_COLORS = { duotone: ["#1B1F3B", "#F6EBD9"], halftone: ["#111111"], stamp: ["#111111"] }, EFFECTS = [
    [null, "None", "", 0],
    ["gray", "Gray", "", 0],
    ["duotone", "Two colors", "", 0],
    ["halftone", "Dots", "Dot size", 30],
    ["posterize", "Few colors", "Steps", 30],
    ["stamp", "Stamp", "Ink", 50],
    ["grain", "Grain", "Strength", 30]
  ], RATIOS = [["Free", "free"], ["Original", "original"], ["1:1", 1], ["4:5", 4 / 5], ["16:9", 16 / 9]], SHAPES2 = [
    ["none", "Plain", "none"],
    ["rounded", "Rounded", "inset(0 round 48px)"],
    ["circle", "Circle", "circle(closest-side)"],
    ["oval", "Oval", "ellipse(50% 50%)"],
    ["arch", "Arch", "inset(0 round 9999px 9999px 0 0)"]
  ], styleOf = (element) => element.ownerDocument.defaultView.getComputedStyle(element);
  function shapeOf(element) {
    let style = styleOf(element), clip = style.clipPath, radius = parseFloat(/round (-?[\d.]+)px/.exec(clip)?.[1] ?? "0");
    if (clip === "none") {
      let corner = parseFloat(style.borderRadius) || 0;
      return corner ? { kind: "rounded", radius: corner } : { kind: "none", radius: 0 };
    }
    return clip.startsWith("circle(") ? { kind: "circle", radius: 0 } : clip.startsWith("ellipse(") ? { kind: "oval", radius: 0 } : /^inset\(0(px)? round/.test(clip) ? radius > 9e3 ? { kind: "arch", radius: 0 } : { kind: "rounded", radius } : { kind: "other", radius: 0 };
  }
  function setShape(element, clip) {
    element.style.removeProperty("clip-path"), (clip !== "none" || styleOf(element).clipPath !== "none") && (element.style.clipPath = clip), !isSvg(element) && parseFloat(styleOf(element).borderRadius) && (element.style.borderRadius = "0");
  }
  var picture = (url, doc2 = document) => {
    let image = doc2.createElement("img");
    return image.src = url, image.decode().then(() => image, () => {
      throw new Error("The picture did not load.");
    });
  }, Pictures = class {
    constructor(host) {
      this.host = host;
      this.files = `${host.project}/files/assets/`, this.listen();
    }
    host;
    mode = null;
    cards = /* @__PURE__ */ new Map();
    jobs = /* @__PURE__ */ new Map();
    closing = Promise.resolve();
    files;
    panel = this.build();
    pick = () => {
    };
    sampled = "";
    /* Files. A saved poster holds ../assets/…, which this page cannot load. */
    live(html) {
      return this.relink(html, "../assets/", this.files);
    }
    canonical(html) {
      return this.relink(html, this.files, "../assets/");
    }
    /** Works on text, because a picture element would start to load any address it is given. */
    relink(html, from, to) {
      return html.replace(/<(?:img|image)\b(?:[^>"']|"[^"]*"|'[^']*')*>/gi, (tag) => tag.replace(/(\s(?:src|href|xlink:href)\s*=\s*["'])([^"']*)/gi, (all, name, link) => link.startsWith(from) ? name + to + link.slice(from.length) : all));
    }
    async load() {
      let response = await fetch(`${this.host.project}/assets`);
      if (!response.ok) throw await this.host.failure(response);
      for (let card of (await response.json()).assets) this.know(card);
    }
    know(card) {
      this.cards.set(card.id, card), assetNames.set(card.id, card.subject || card.name.replace(/\.\w{2,4}$/, "") || "Picture");
    }
    async render(asset, edit, signal) {
      let response = await fetch(`${this.host.project}/assets/${asset}/render`, { method: "POST", headers: this.host.headers, signal, body: JSON.stringify({ edit }) });
      if (!response.ok) throw await this.host.failure(response);
      return response.json();
    }
    /** Slow work shows what it is and how long it takes. Quick work shows nothing. */
    busy(text) {
      let label2 = $("#busy"), started = Date.now(), mine = String(started), timer = setInterval(() => {
        let seconds = Math.round((Date.now() - started) / 1e3);
        label2.hidden = !1, label2.dataset.of = mine, label2.textContent = seconds > 1 ? `${text}, ${seconds} s` : text;
      }, 500);
      return () => {
        clearInterval(timer), label2.dataset.of === mine && (label2.hidden = !0);
      };
    }
    /* Edits */
    cardOf(element) {
      return this.cards.get(element.getAttribute("data-asset") ?? "");
    }
    current() {
      let [element, more] = this.host.selected();
      if (!element || more) return null;
      if (isImage(element)) return element;
      let inside2 = [...element.querySelectorAll("[data-asset]")].filter(isImage);
      return inside2.length === 1 && !element.querySelector("text") ? inside2[0] : null;
    }
    /** The edit people asked for last, even if its picture is not here yet. */
    wanted(element) {
      return this.jobs.get(element)?.next ?? editOf(element);
    }
    request(element, label2, edit, more = {}) {
      let card = this.cardOf(element);
      if (!card) return Promise.resolve();
      let old = this.jobs.get(element);
      old?.abort.abort(), old?.go();
      let own = editOf(element), next = edit(this.wanted(element));
      if (!more.asset && !more.shown && !old?.shown && RESHAPING.some((key) => JSON.stringify(own[key]) !== JSON.stringify(next[key]))) {
        let seen2 = viewOf(element, card)?.edit.crop;
        seen2 && JSON.stringify(next.crop) === JSON.stringify(own.crop) && !("crop" in next && next.crop === void 0) && (next = { ...next, crop: seen2 });
      }
      let job = {
        asset: more.asset ?? old?.asset ?? card.id,
        label: label2,
        next,
        gesture: more.gesture ?? { step: null },
        shown: more.shown ?? old?.shown ?? null,
        also: more.also ?? old?.also ?? null,
        abort: new AbortController(),
        go: () => {
        },
        done: Promise.resolve()
      }, start = new Promise((resolve) => {
        job.go = resolve, more.wait ? setTimeout(resolve, more.wait) : resolve();
      });
      return this.jobs.set(element, job), job.done = this.run(element, job, start), this.sync(), job.done;
    }
    async run(element, job, start) {
      await start;
      let { signal } = job.abort;
      if (signal.aborted) return;
      let fresh = job.next.cutout && !editOf(element).cutout, stop = this.busy(fresh ? "Removing the background" : "Changing the picture");
      $("#error").hidden = !0;
      try {
        let result = await this.render(job.asset, job.next, signal);
        await picture(result.url, this.host.doc()), await new Promise((resolve) => this.host.whenIdle(() => {
          !signal.aborted && element.isConnected && this.write(element, job, result), resolve();
        }));
      } catch (error) {
        signal.aborted || this.host.fail(error.message);
      } finally {
        stop(), this.jobs.get(element) === job && (this.jobs.delete(element), this.host.refresh());
      }
    }
    write(element, job, { url, edit }) {
      let view = viewOf(element, this.cardOf(element)), own = editOf(element), moves = job.shown || RESHAPING.some((key) => JSON.stringify(own[key]) !== JSON.stringify(edit[key]));
      this.jobs.delete(element), element.setAttribute("data-asset", job.asset), element.setAttribute("data-edit", JSON.stringify(edit)), isSvg(element) && element.removeAttributeNS(XLINK, "href"), element.setAttribute(isSvg(element) ? "href" : "src", url), view && moves && setShown(element, view.frame, job.shown ?? follow(view, edit), this.cards.get(job.asset), edit), job.also?.(), job.gesture.step = this.host.commit(job.label, job.gesture.step);
    }
    /** Changes that need no new file. */
    restyle(label2, gesture, act) {
      let element = this.current();
      !element || !this.host.editable(element) || (act(element), gesture.step = this.host.commit(label2, gesture.step));
    }
    edit(label2, change2, more = {}) {
      let element = this.current();
      element && this.host.editable(element) && this.request(element, label2, change2, more);
    }
    /** Everything people asked for is on the poster after this. */
    async settle() {
      this.finish(!0), await this.closing;
      for (let job of this.jobs.values()) job.go();
      await Promise.all([...this.jobs.values()].map((job) => job.done));
    }
    /** Takes back something that is not on the poster yet. */
    undo() {
      if (this.mode?.kind === "brush" && this.mode.brush.touched) this.mode.brush.undo();
      else if (this.mode) this.finish(!1);
      else if (this.jobs.size) {
        for (let job of this.jobs.values())
          job.abort.abort(), job.go();
        this.jobs.clear(), this.host.refresh();
      } else return !1;
      return !0;
    }
    get canUndo() {
      return !!this.mode || this.jobs.size > 0;
    }
    /* Working on the picture itself: the poster's own copy is out of sight, and a copy lies on top. */
    bench(element, ...content) {
      $("#bench").replaceChildren(...content);
      let away = element.animate([{ opacity: 0 }, { opacity: 0 }], { duration: 1, fill: "both" });
      return () => {
        away.cancel();
        for (let node of content) node.remove();
      };
    }
    open(mode) {
      this.mode = mode, document.body.dataset.mode = mode.kind, $(`#${mode.kind}-done`).focus({ preventScroll: !0 }), this.sync(), this.host.refresh();
    }
    async crop(element = this.current()) {
      if (!element || this.mode || !this.host.editable(element)) return;
      this.host.endText(), await this.settle();
      let card = this.cardOf(element), view = card && viewOf(element, card);
      if (!view) return;
      let stop = this.busy("Opening the picture");
      try {
        let { crop: _, outline: __, ...rest } = view.edit, { url } = await this.render(card.id, rest), [pale, clear] = await Promise.all([picture(url), picture(url)]);
        if (this.mode || this.current() !== element) return;
        pale.className = "pale", this.open({ kind: "crop", element, view, whole: wholeOf(view.shown, view.edit), shown: view.shown, ratio: null, close: this.bench(element, pale, clear) });
      } catch (error) {
        this.host.fail(error.message);
      } finally {
        stop();
      }
    }
    async paint(element = this.current()) {
      if (!element || this.mode || !this.host.editable(element)) return;
      await this.settle();
      let card = this.cardOf(element), view = card && viewOf(element, card);
      if (!view) return;
      let stop = this.busy("Opening the picture");
      try {
        let { mask, cutout, crop } = view.edit, start = mask ? `${this.files}${card.id}/mask-${mask}.png` : cutout ? `${this.files}${card.id}/cutout.png` : card.alpha ? card.url : null, [image, visible] = await Promise.all([picture(card.url), start ? picture(start) : null]);
        if (this.mode || this.current() !== element) return;
        let canvas = make("canvas"), brush = new Brush(canvas, image, card, visible, !!mask);
        if (crop) {
          let [x, y, width, height] = crop;
          canvas.style.clipPath = `inset(${y * 100}% ${(1 - x - width) * 100}% ${(1 - y - height) * 100}% ${x * 100}%)`;
        }
        let whole = wholeOf(view.shown, view.edit), place = view.frame.matrix.translate(whole.x, whole.y).scale(whole.width, whole.height).multiply(orientation(view.edit)).scale(1 / brush.width, 1 / brush.height);
        canvas.style.transform = `scale(var(--scale)) ${place}`, this.open({
          kind: "brush",
          element,
          brush,
          at: null,
          toOriginal: place.inverse(),
          toPoster: Math.sqrt(Math.abs(place.a * place.d - place.b * place.c)),
          close: this.bench(element, canvas)
        });
      } catch (error) {
        this.host.fail(error.message);
      } finally {
        stop();
      }
    }
    finish(keep) {
      let { mode } = this;
      if (!mode) return;
      this.mode = null, delete document.body.dataset.mode;
      let { element } = mode, work = null;
      if (keep && mode.kind === "crop") {
        let crop = cropFor(mode.whole, mode.shown, mode.view.edit);
        (mode.shown !== mode.view.shown || !sameEdit({ ...mode.view.edit, crop }, mode.view.edit)) && (work = this.request(element, "Crop", (now) => ({ ...now, crop }), { shown: mode.shown }));
      } else keep && mode.kind === "brush" && mode.brush.touched && (work = this.sendMask(element, mode.brush));
      work ? this.closing = work.finally(() => mode.close()) : mode.close(), this.host.refresh();
    }
    async sendMask(element, brush) {
      let stop = this.busy("Saving what you painted");
      try {
        let asset = element.getAttribute("data-asset"), response = await fetch(`${this.host.project}/assets/${asset}/mask`, { method: "POST", headers: { ...this.host.headers, "Content-Type": "image/png" }, body: await brush.file() });
        if (!response.ok) throw await this.host.failure(response);
        let { mask } = await response.json();
        await this.request(element, "Erase or restore", (now) => ({ ...now, mask }));
      } catch (error) {
        this.host.fail(error.message);
      } finally {
        stop();
      }
    }
    /* The pointer and the keyboard while cropping or painting */
    pointerdown(event, point) {
      let { mode } = this;
      if (mode?.kind === "crop") {
        let { whole, shown, ratio } = mode, back = mode.view.frame.matrix.inverse(), from = back.transformPoint(point), side = event.target.getAttribute("data-handle"), over = from.x > whole.x && from.y > whole.y && from.x < whole.x + whole.width && from.y < whole.y + whole.height;
        if (!side && !over) return this.finish(!0);
        this.host.drag(event, (p) => {
          let to = back.transformPoint(p);
          side ? mode.shown = pull(shown, side, to, ratio, whole) : mode.whole = cover({ ...whole, x: whole.x + to.x - from.x, y: whole.y + to.y - from.y }, shown), this.host.draw();
        }, (kept) => {
          kept || Object.assign(mode, { whole, shown }), this.sync();
        });
      } else if (mode) {
        let size = Number(this.panel.brush.input.value) / mode.toPoster;
        mode.brush.start(mode.toOriginal.transformPoint(point), size, this.panel.erase.getAttribute("aria-pressed") === "true"), this.host.drag(event, (p) => {
          mode.at = p, mode.brush.extend(mode.toOriginal.transformPoint(p)), this.host.draw();
        }, () => this.sync());
      }
    }
    hover(point) {
      this.mode?.kind === "brush" && (this.mode.at = point, this.host.draw());
    }
    /** Whether the key belongs to cropping or painting. */
    key(event) {
      let { mode } = this;
      if (!mode || event.metaKey || event.ctrlKey) return !1;
      let { key } = event, target = event.target;
      if (key === "Escape" || key === "Enter" && !target.matches("#crop-cancel, #brush-cancel")) this.finish(key === "Enter");
      else {
        if (target.matches("input")) return !1;
        if (mode.kind === "brush" && (key === "[" || key === "]"))
          this.panel.brush.set(Number(this.panel.brush.input.value) + (key === "]" ? 10 : -10)), this.host.draw();
        else if (mode.kind === "crop" && key.startsWith("Arrow")) {
          let far = event.shiftKey ? 10 : 1, dx = key === "ArrowLeft" ? -far : key === "ArrowRight" ? far : 0, dy = key === "ArrowUp" ? -far : key === "ArrowDown" ? far : 0;
          mode.whole = cover({ ...mode.whole, x: mode.whole.x + dx, y: mode.whole.y + dy }, mode.shown), this.host.draw();
        } else return !1;
      }
      return !0;
    }
    marks() {
      let { mode } = this, { shape: shape2 } = this.host, scale2 = this.host.scale();
      if (mode?.kind === "brush")
        return mode.at ? ["ring dark", "ring"].map((name) => shape2("circle", { class: name, cx: mode.at.x, cy: mode.at.y, r: Number(this.panel.brush.input.value) / 2 })) : [];
      if (!mode) return [];
      let { whole, shown } = mode, { matrix } = mode.view.frame, [pale, clear] = $("#bench").children;
      for (let image of [pale, clear])
        image.style.width = `${whole.width}px`, image.style.height = `${whole.height}px`, image.style.transform = `scale(var(--scale)) ${matrix.translate(whole.x, whole.y)}`;
      let left = shown.x - whole.x, top = shown.y - whole.y;
      clear.style.clipPath = `inset(${top}px ${whole.width - left - shown.width}px ${whole.height - top - shown.height}px ${left}px)`;
      let line = (name, from, to) => {
        let [a, b] = [from, to].map(([x, y]) => toCanvas(matrix, shown.x + x * shown.width, shown.y + y * shown.height));
        return shape2("line", { class: name, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
      };
      return [
        ...[1 / 3, 2 / 3].flatMap((t) => [line("third", [t, 0], [t, 1]), line("third", [0, t], [1, t])]),
        shape2("polygon", { class: "crop", points: cornersOf({ matrix, rect: shown }).map((p) => `${p.x},${p.y}`).join(" ") }),
        ...handlesOf({ matrix, rect: shown }, scale2, shape2, 12)
      ];
    }
    setRatio(ratio) {
      let { mode } = this;
      if (mode?.kind !== "crop") return;
      let { matrix: m } = mode.view.frame;
      ratio === "original" && (mode.shown = { ...mode.whole }), typeof ratio == "number" && (mode.shown = reshape(mode.shown, ratio * Math.hypot(m.c, m.d) / Math.hypot(m.a, m.b), mode.whole)), mode.ratio = ratio === "free" ? null : mode.shown.width / mode.shown.height;
      for (let choice of this.panel.ratios.children) choice.setAttribute("aria-pressed", String(choice.dataset.ratio === String(ratio)));
      this.sync(), this.host.draw();
    }
    zoom(to) {
      let { mode } = this;
      if (mode?.kind !== "crop") return;
      let { whole, shown } = mode, k = to / 100 / Math.min(whole.width / shown.width, whole.height / shown.height), x = shown.x + shown.width / 2, y = shown.y + shown.height / 2;
      mode.whole = cover({ x: x + (whole.x - x) * k, y: y + (whole.y - y) * k, width: whole.width * k, height: whole.height * k }, shown), this.host.draw();
    }
    /* Adding and replacing */
    choose(title, pick2) {
      this.pick = pick2, $("#library h2").textContent = title, this.listLibrary(), $("#library").showModal();
    }
    listLibrary() {
      $("#library-list").replaceChildren(...[...this.cards.values()].map((card) => {
        let tile = button("", () => {
          $("#library").close(), this.pick(card);
        }), image = make("img");
        return image.src = card.thumb, image.alt = "", image.loading = "lazy", tile.append(image, make("span", "", assetNames.get(card.id))), tile;
      })), $("#library-empty").hidden = this.cards.size > 0;
    }
    async upload(files, use) {
      for (let [index, file] of files.entries()) {
        let stop = this.busy(`Uploading ${file.name}`);
        $("#error").hidden = !0;
        try {
          let body = new FormData();
          body.append("file", file, file.name), body.append("role", "use");
          let { "Content-Type": _, ...headers2 } = this.host.headers, response = await fetch(`${this.host.project}/assets`, { method: "POST", headers: headers2, body });
          if (!response.ok) throw await this.host.failure(response);
          let card = await response.json();
          this.know(card), use(card, index);
        } catch (error) {
          this.host.fail(error.message);
        } finally {
          stop();
        }
      }
    }
    async add(card, middle = { x: 1080 / 2, y: 1350 / 2 }) {
      let doc2 = this.host.doc();
      try {
        await picture(card.url, doc2);
      } catch (error) {
        return this.host.fail(error.message);
      }
      let size = Math.min(1080 / 2 / card.width, 1350 / 2 / card.height, 2), width = card.width * size, height = card.height * size, rect = { x: middle.x - width / 2, y: middle.y - height / 2, width, height };
      this.host.whenIdle(() => this.host.change(`Add ${assetNames.get(card.id)}`, () => {
        let drawing = [...doc2.body.children].findLast((e) => !/^(script|style|link)$/.test(e.localName)), box = drawing && boxOf(drawing), inside2 = drawing && isSvg(drawing) && box && coversPoster(box) ? drawing : null, element = inside2 ? doc2.createElementNS(SVG, "image") : doc2.createElement("img");
        if (element.setAttribute("data-asset", card.id), element.setAttribute("data-edit", "{}"), element.setAttribute(inside2 ? "href" : "src", card.url), inside2) {
          let back = matrixOf(inside2).inverse(), a = back.transformPoint(rect), b = back.transformPoint({ x: rect.x + width, y: rect.y + height });
          for (let [name, value] of Object.entries({ x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y })) element.setAttribute(name, String(Math.round(value * 1e3) / 1e3));
          element.setAttribute("preserveAspectRatio", "none"), inside2.append(element);
        } else {
          let front = Math.max(0, ...[...doc2.body.children].map((e) => Number(styleOf(e).zIndex) || 0));
          element.setAttribute("alt", card.description || assetNames.get(card.id)), element.setAttribute("style", `position:absolute;left:${rect.x}px;top:${rect.y}px;margin:0;width:${width}px;height:${height}px${front ? `;z-index:${front + 1}` : ""}`), doc2.body.append(element);
          let frame2 = frameOf(element);
          if (frame2) {
            let now = middleOf(frame2), back = frame2.matrix.inverse(), a = back.transformPoint(now), b = back.transformPoint(middle);
            setFrame(element, frame2, { x: b.x - a.x - width / 2, y: b.y - a.y - height / 2, width, height });
          }
        }
        return [element];
      }));
    }
    /** The new picture gets the same place and the same treatment. */
    replace(element, card) {
      let old = this.cardOf(element), view = old && viewOf(element, old);
      if (!view || !element.isConnected) return;
      let { crop: _, turn: __, flip: ___, mask, cutout, ...look } = this.wanted(element), { shown } = view, { matrix: m } = view.frame, { width, height } = sizeOf(card, {}), ratio = width / height * Math.hypot(m.c, m.d) / Math.hypot(m.a, m.b), middle = { x: shown.x + shown.width / 2, y: shown.y + shown.height / 2 }, wide = shown.width / shown.height > ratio, whole = card.alpha || old.alpha || cutout || mask, w = wide === !whole ? shown.width : shown.height * ratio, drawn = { x: middle.x - w / 2, y: middle.y - w / ratio / 2, width: w, height: w / ratio }, next = whole ? { ...look } : { ...look, crop: cropFor(drawn, shown, {}) };
      (cutout || mask) && !card.alpha && (next.cutout = !0), this.request(element, `Replace ${nameOf(element)}`, () => next, {
        asset: card.id,
        shown: whole ? drawn : shown,
        also: () => {
          isSvg(element) || element.setAttribute("alt", card.description || assetNames.get(card.id));
        }
      });
    }
    /* The panel */
    build() {
      let adjust = $("#adjust"), adjustments = ADJUSTMENTS.map(([key, name, min]) => {
        let control = slider(name, [min, 100, 0], "", (value, gesture) => this.edit(`Change ${name.toLowerCase()}`, (now) => ({ ...now, [key]: value || void 0 }), { wait: 120, gesture }));
        return adjust.append(control.row), [key, control];
      }), effects = EFFECTS.map(([effect, name]) => {
        let choice = button("", () => this.setEffect(effect)), canvas = make("canvas");
        return canvas.width = canvas.height = SIDE, choice.append(canvas, make("span", "", name)), $("#effects").append(choice), { effect, choice, canvas };
      }), ink = (index) => (hex, gesture) => this.edit("Change effect color", (now) => {
        let colors = [...now.colors ?? PLAIN_COLORS[now.effect] ?? []];
        return hex ? colors[index] = hex : colors.length = index, { ...now, colors };
      }, { wait: 120, gesture }), first = colorRow("Ink", null, ink(0)), second = colorRow("Paper", "No color", ink(1)), lightest = colorRow("Light", null, ink(1)), own = button("Use the poster's colors", () => this.edit("Change effect color", ({ colors, ...now }) => colors ? now : { ...now, colors: this.host.palette().slice(0, 6) }), "wide"), strength = slider("Strength", [1, 100, 30], "", (value, gesture) => this.edit("Change effect", (now) => ({ ...now, scale: value }), { wait: 120, gesture }));
      $("#effect-options").append(first.row, second.row, lightest.row, own, strength.row);
      let rotation = slider("Rotate", [-180, 180, 0], "\xB0", (value, gesture) => this.restyle("Rotate", gesture, (element) => {
        let frame2 = frameOf(element);
        frame2 && turnFrom(grip(element), middleOf(frame2), value - angleOf(frame2));
      })), opacity = slider("Opacity", [0, 100, 100], "%", (value, gesture) => this.restyle("Change opacity", gesture, (element) => {
        element.style.opacity = String(value / 100);
      }));
      $("#turning").append(rotation.row, opacity.row);
      let shapes = SHAPES2.map(([kind, name, clip]) => {
        let choice = button(name, () => this.restyle("Change shape", { step: null }, (element) => setShape(element, clip)));
        return $("#shapes").append(choice), { kind, choice };
      }), corners = slider("Corners", [1, 300, 48], "", (value, gesture) => this.restyle("Change corners", gesture, (element) => setShape(element, `inset(0 round ${value}px)`)));
      $("#shapes").after(corners.row);
      let outline2 = slider("Width", [0, 60, 0], "", (width, gesture) => this.edit("Change outline", (now) => ({
        ...now,
        outline: width ? { width, color: now.outline?.color ?? this.lightest() } : void 0
      }), { wait: 120, gesture })), outlineColor = colorRow("Color", null, (color, gesture) => this.edit("Change outline", (now) => ({
        ...now,
        outline: { width: now.outline?.width ?? 12, color }
      }), { wait: 120, gesture }));
      $("#outline").append(outline2.row, outlineColor.row);
      let ratios = $("#ratios");
      for (let [name, ratio] of RATIOS) {
        let choice = button(name, () => this.setRatio(ratio));
        choice.dataset.ratio = String(ratio), ratios.append(choice);
      }
      let zoom2 = slider("Zoom", [100, 600, 100], "%", (value) => this.zoom(value));
      ratios.after(zoom2.row);
      let erase = $("#brush-erase"), brush = slider("Size", [4, 300, 50], "", () => this.host.draw());
      return brush.set(50), $("#brush-kinds").after(brush.row), { adjustments, effects, first, second, lightest, own, strength, rotation, opacity, shapes, corners, outline: outline2, outlineColor, ratios, zoom: zoom2, erase, brush };
    }
    listen() {
      let click = (id, act) => $(id).addEventListener("click", act);
      click("#crop", () => {
        this.crop();
      }), click("#paint", () => {
        this.paint();
      }), click("#cutout", () => this.edit("Change background", ({ cutout, mask, ...now }) => cutout || mask ? now : { ...now, cutout: !0 })), click("#turn", () => this.edit("Turn", ({ turn = 0, flip: flip2, ...now }) => {
        let next = (turn + 90) % 360;
        return { ...now, turn: next || void 0, flip: flip2 === "h" ? "v" : flip2 === "v" ? "h" : flip2 };
      }));
      let flip = (way) => () => this.edit("Flip", (now) => {
        let has = now.flip ?? "", both = ["h", "v"].filter((w) => w === way !== has.includes(w)).join("");
        return { ...now, flip: both || void 0 };
      });
      click("#flip-h", flip("h")), click("#flip-v", flip("v")), click("#original", () => {
        let element = this.current();
        !element || !this.host.editable(element) || this.request(element, "Back to the original", () => ({ crop: void 0 }), {
          also: () => {
            setShape(element, "none"), element.style.removeProperty("opacity"), styleOf(element).opacity !== "1" && (element.style.opacity = "1");
          }
        });
      }), click("#replace", () => {
        let element = this.current();
        element && this.choose("Replace with", (card) => this.replace(element, card));
      }), click("#add", () => {
        this.finish(!0), this.choose("Add a picture", (card) => {
          this.add(card);
        });
      });
      for (let kind of ["crop", "brush"])
        click(`#${kind}-cancel`, () => this.finish(!1)), click(`#${kind}-done`, () => this.finish(!0));
      let kinds = [$("#brush-erase"), $("#brush-restore")];
      for (let kind of kinds) kind.addEventListener("click", () => kinds.forEach((k) => k.setAttribute("aria-pressed", String(k === kind))));
      $("#effects").closest("details").addEventListener("toggle", () => this.sync());
      let input = $("#library-file"), dialog = $("#library");
      click("#library-upload", () => input.click()), click("#library-close", () => dialog.close()), dialog.addEventListener("click", (event) => {
        event.target === dialog && dialog.close();
      }), input.addEventListener("change", () => {
        let files = [...input.files ?? []];
        input.value = "", dialog.close();
        let { pick: pick2 } = this;
        this.upload(files.slice(0, 1), (card) => pick2(card));
      });
      let carries = (event) => event.dataTransfer?.types.includes("Files") && !dialog.open, workspace2 = $("#workspace");
      window.addEventListener("dragover", (event) => {
        carries(event) && (event.preventDefault(), workspace2.classList.toggle("is-target", workspace2.contains(event.target)));
      }), window.addEventListener("dragleave", (event) => {
        event.relatedTarget || workspace2.classList.remove("is-target");
      }), window.addEventListener("drop", (event) => {
        if (!carries(event) || (event.preventDefault(), workspace2.classList.remove("is-target"), !workspace2.contains(event.target))) return;
        let r = $("#stage").getBoundingClientRect(), inside2 = (value, size) => Math.min(Math.max(value / this.host.scale(), 0), size);
        this.addFiles(event.dataTransfer.files, { x: inside2(event.clientX - r.left, 1080), y: inside2(event.clientY - r.top, 1350) });
      }), document.addEventListener("paste", (event) => {
        let files = event.clipboardData?.files;
        !files?.length || dialog.open || (event.preventDefault(), this.addFiles(files));
      });
    }
    addFiles(files, at = { x: 1080 / 2, y: 1350 / 2 }) {
      let pictures2 = [...files].filter((file) => file.type.startsWith("image/"));
      if (!pictures2.length) return this.host.fail("Only pictures can go on the poster.");
      this.finish(!0), this.upload(pictures2, (card, i) => {
        this.add(card, { x: at.x + i * 40, y: at.y + i * 40 });
      });
    }
    byLight() {
      return this.host.palette().toSorted((a, b) => luminance(rgb(a)) - luminance(rgb(b)));
    }
    lightest() {
      return this.byLight().at(-1) ?? "#FFFFFF";
    }
    usualColors(effect) {
      let colors = this.byLight(), plain = (effect && PLAIN_COLORS[effect]) ?? [];
      return colors.length < plain.length ? plain : plain.length === 2 ? [colors[0], colors.at(-1)] : colors.slice(0, plain.length);
    }
    setEffect(effect) {
      this.edit("Change effect", ({ effect: _, colors: __, scale: ___, ...now }) => {
        let colors = this.usualColors(effect);
        return { ...now, ...effect ? { effect } : {}, ...colors.length ? { colors } : {} };
      });
    }
    /** Show the values of the selected picture. */
    sync() {
      let { mode, panel } = this;
      if ($("#cropping").hidden = mode?.kind !== "crop", $("#painting").hidden = mode?.kind !== "brush", mode?.kind === "crop") {
        let { whole, shown } = mode;
        if (panel.zoom.set(Math.min(whole.width / shown.width, whole.height / shown.height) * 100), !mode.ratio) for (let choice of panel.ratios.children) choice.setAttribute("aria-pressed", String(choice.dataset.ratio === "free"));
        return;
      }
      if (mode) return;
      let element = this.current();
      if ($("#picture").hidden = !element, !element) return;
      let card = this.cardOf(element);
      $("#picture fieldset").disabled = !card || !this.host.editable(element);
      let edit = this.wanted(element), frame2 = frameOf(element), palette = this.host.palette().slice(0, 7), removed = !!(edit.cutout || edit.mask);
      $("#cutout").setAttribute("aria-pressed", String(removed)), $("#cutout span").textContent = removed ? "Bring back all" : "Remove background";
      for (let [key, control] of panel.adjustments) control.set(edit[key] ?? 0);
      frame2 && panel.rotation.set(angleOf(frame2)), panel.opacity.set(Number(styleOf(element).opacity) * 100);
      let { kind, radius } = shapeOf(element);
      for (let { kind: k, choice } of panel.shapes) choice.setAttribute("aria-pressed", String(k === kind));
      panel.corners.row.hidden = kind !== "rounded", panel.corners.set(radius);
      let covered = kind !== "none" && !edit.outline;
      panel.outline.input.disabled = covered, $("#outline-note").hidden = !covered, panel.outline.set(edit.outline?.width ?? 0), panel.outlineColor.row.hidden = !edit.outline, panel.outlineColor.set(edit.outline?.color ?? null, palette);
      let effect = edit.effect ?? null, [, , name, usual] = EFFECTS.find(([e]) => e === effect), colors = edit.colors ?? (effect && PLAIN_COLORS[effect]) ?? [], inked = effect === "halftone" || effect === "stamp";
      for (let { effect: e, choice } of panel.effects) choice.setAttribute("aria-pressed", String(e === effect));
      panel.first.row.hidden = !inked && effect !== "duotone", panel.first.name.textContent = effect === "duotone" ? "Dark" : "Ink", panel.first.set(colors[0] ?? null, palette), panel.second.row.hidden = !inked, panel.second.set(colors[1] ?? null, palette), panel.lightest.row.hidden = effect !== "duotone", panel.lightest.set(colors[1] ?? null, palette), panel.own.hidden = effect !== "posterize" || palette.length < 2, panel.own.setAttribute("aria-pressed", String(!!edit.colors)), panel.strength.row.hidden = !name || effect === "posterize" && !!edit.colors, panel.strength.name.textContent = name, panel.strength.set(edit.scale ?? usual), card && $("#effects").closest("details").open && this.showEffects(card, edit, effect);
    }
    async showEffects(card, edit, active) {
      let { crop, turn, flip, cutout, mask, colors, scale: scale2 } = edit, key = JSON.stringify([card.id, crop, turn, flip, cutout, mask, active, colors, scale2, this.byLight()]);
      if (key === this.sampled) return;
      this.sampled = key;
      let image = await (cutout && !mask ? picture(`${this.files}${card.id}/cutout.png`) : Promise.reject()).catch(() => picture(card.thumb)).catch(() => null);
      if (!image || key !== this.sampled) return;
      let source = sample(image, edit);
      for (let { effect, canvas } of this.panel.effects) {
        let usual = EFFECTS.find(([e]) => e === effect)[3], own = effect === active;
        canvas.getContext("2d").putImageData(preview(source, effect, own ? colors ?? (effect && PLAIN_COLORS[effect]) ?? [] : this.usualColors(effect), own && scale2 || usual), 0, 0);
      }
    }
  };
  function handlesOf(frame2, scale2, shape2, size = 10) {
    let [nw, ne, se, sw] = cornersOf(frame2), middle = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }), at = [["nw", nw], ["ne", ne], ["se", se], ["sw", sw]];
    Math.hypot(ne.x - nw.x, ne.y - nw.y) * scale2 > 36 && at.push(["n", middle(nw, ne)], ["s", middle(sw, se)]), Math.hypot(sw.x - nw.x, sw.y - nw.y) * scale2 > 36 && at.push(["w", middle(nw, sw)], ["e", middle(ne, se)]);
    let side = size / scale2, turn = angleOf(frame2);
    return at.map(([name, p]) => shape2("rect", {
      class: `handle ${name}`,
      "data-handle": name,
      x: p.x - side / 2,
      y: p.y - side / 2,
      width: side,
      height: side,
      ...Math.abs(turn) > 0.01 && { transform: `rotate(${turn} ${p.x} ${p.y})` }
    }));
  }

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
  var XML = "http://www.w3.org/XML/1998/namespace", SVG2 = "http://www.w3.org/2000/svg", TextSession = class {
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
            span = isSvg(this.element) ? doc2.createElementNS(SVG2, "tspan") : doc2.createElement("span"), part.replaceWith(span), span.append(part);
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
  var $2 = (selector) => document.querySelector(selector), SVG3 = "http://www.w3.org/2000/svg", page = document.body, api = page.dataset.api, designer = page.dataset.designer, csrf = $2('meta[name="csrf-token"]').content, headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf }, project = page.dataset.project, POSTER_CSP = `img-src ${location.origin}${project}/files/assets/; default-src 'none'; script-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com`, frame = $2("#poster-frame"), workspace = $2("#workspace"), stage = $2("#stage"), overlay = $2("#overlay"), typing = $2("#typing"), layers = $2("#layers"), buttons = {
    undo: $2("#undo"),
    redo: $2("#redo"),
    save: $2("#save"),
    group: $2("#group"),
    ungroup: $2("#ungroup"),
    forward: $2("#forward"),
    backward: $2("#backward"),
    copy: $2("#duplicate"),
    remove: $2("#remove")
  }, statusLabel = $2("#save-status"), errorBox = $2("#error"), askForm = $2("#ask"), askInput = $2("#ask-text"), reply = $2("#reply"), doc, history, selected = [], open = null, hovered = null, session = null, guides = [], scale = 1, zoom = null, saving = !1, working = null, unfolded = /* @__PURE__ */ new WeakSet(), dragging = !1, waiting = [], idle = () => !dragging && !session && !swatch;
  function whenIdle(act) {
    idle() ? act() : waiting.push(act);
  }
  function resume() {
    for (; waiting.length && idle(); ) waiting.shift()();
  }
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
    endText(), !pictures.undo() && (step(history.undo(), !0), refresh());
  }
  function redo() {
    endText(), !pictures.canUndo && (step(history.redo(), !1), refresh());
  }
  function select(elements) {
    pictures.mode && (elements.length !== 1 || elements[0] !== pictures.mode.element) && pictures.finish(!0), selected = elements, open = (elements[0] ? pathTo(elements[0], doc) : []).at(-2) ?? null;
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
    let start = { x: event.clientX, y: event.clientY }, moved = !1;
    dragging = !0;
    let onMove = (e) => {
      e.pointerId === event.pointerId && (moved ||= Math.hypot(e.clientX - start.x, e.clientY - start.y) > 3, moved && move(pointAt(e), e));
    }, stop = (keep) => {
      window.removeEventListener("pointermove", onMove), window.removeEventListener("pointerup", onUp), window.removeEventListener("pointercancel", onCancel), window.removeEventListener("keydown", onKey, !0), keep || history.revert(), guides = [], finish(moved && keep), dragging = !1, draw(), resume();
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
    if (parts.length === 1 && isImage(parts[0])) return beginImageScale(event, handle, parts[0]);
    let grips = parts.flatMap((p) => isHtmlGroup(p) ? [...p.children] : [p]).map(grip), goals = snapTargets(parts), anchor = { x: handle.includes("w") ? box.right : box.left, y: handle.includes("n") ? box.bottom : box.top }, corner = { x: handle.includes("w") ? box.left : box.right, y: handle.includes("n") ? box.top : box.bottom }, width = corner.x - anchor.x, height = corner.y - anchor.y, least = (size) => 4 / Math.max(Math.abs(size), 4);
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
  function beginImageScale(event, handle, element) {
    let start = frameOf(element), card = pictures.cards.get(element.getAttribute("data-asset"));
    if (!start) return;
    let { matrix } = start, back = matrix.inverse(), straight = Math.abs(matrix.b) < 1e-6 && Math.abs(matrix.c) < 1e-6, goals = snapTargets([element]), west = handle.includes("w"), north = handle.includes("n"), across = west || handle.includes("e"), down = north || handle.includes("s"), free = !1, { rect } = start;
    drag(event, (p, e) => {
      e.shiftKey && !free && (free = !0, card && loosen(element, card), rect = frameOf(element)?.rect ?? rect);
      let reach = straight && !e.metaKey && !e.ctrlKey ? 7 / scale : 0, dx = across && reach ? nearest([p.x], [...goals.x, ...goals.marginX], reach) ?? 0 : 0, dy = down && reach ? nearest([p.y], [...goals.y, ...goals.marginY], reach) ?? 0 : 0, anchor = { x: west ? rect.x + rect.width : rect.x, y: north ? rect.y + rect.height : rect.y }, sizeAt = (at) => {
        let q = back.transformPoint(at);
        return { x: (q.x - anchor.x) * (west ? -1 : 1) / rect.width, y: (q.y - anchor.y) * (north ? -1 : 1) / rect.height };
      }, to = sizeAt({ x: p.x + dx, y: p.y + dy }), sx = across ? to.x : 1, sy = down ? to.y : 1;
      if (!e.shiftKey) {
        let raw = sizeAt(p), [w2, h2] = [rect.width ** 2, rect.height ** 2], along = across && down ? (raw.x * w2 + raw.y * h2) / (w2 + h2) : across ? to.x : to.y;
        sx = sy = across && down && (dx || dy) ? dx && (!dy || Math.abs(dx) < Math.abs(dy)) ? to.x : to.y : along;
      }
      let least = 8 / Math.min(rect.width * Math.hypot(matrix.a, matrix.b), rect.height * Math.hypot(matrix.c, matrix.d));
      sx === sy && (sx = sy = Math.max(sx, least));
      let width = rect.width * Math.max(sx, 0.01), height = rect.height * Math.max(sy, 0.01), next = {
        x: across ? west ? anchor.x - width : anchor.x : rect.x + (rect.width - width) / 2,
        y: down ? north ? anchor.y - height : anchor.y : rect.y + (rect.height - height) / 2,
        width,
        height
      };
      setFrame(element, start, next);
      let a = toCanvas(matrix, west ? next.x : next.x + width, north ? next.y : next.y + height);
      guides = reach ? guidesFor(across ? [a.x] : [], down ? [a.y] : [], goals) : [], draw();
    }, (moved) => {
      moved && commit(`Resize ${label([element])}`);
    });
  }
  function beginTurn(event, element) {
    let start = frameOf(element);
    if (!start) return;
    let held = grip(element), middle = middleOf(start), first = angleOf(start), angle = (p) => Math.atan2(p.y - middle.y, p.x - middle.x) * 180 / Math.PI, from = angle(pointAt(event));
    drag(event, (p, e) => {
      let free = first + angle(p) - from, grid = e.shiftKey ? 15 : 45, near = Math.round(free / grid) * grid;
      turnFrom(held, middle, (e.shiftKey || Math.abs(near - free) < 3 ? near : free) - first), draw(), pictures.sync();
    }, (moved) => {
      moved ? commit(`Rotate ${label([element])}`) : pictures.sync();
    });
  }
  overlay.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    let point = pointAt(event);
    if (pictures.mode) return pictures.pointerdown(event, point);
    if (event.target.hasAttribute("data-turn")) return beginTurn(event, selected[0]);
    let handle = event.target.getAttribute("data-handle");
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
      let backdrop = backdropAt(doc, point.x, point.y);
      if (backdrop && selected.includes(backdrop)) return beginMove(event, point);
      open = null, select(backdrop ? [backdrop] : []);
      return;
    }
    (!path.some((e) => selected.includes(e)) || event.metaKey || event.ctrlKey) && select([target]), beginMove(event, point);
  });
  overlay.addEventListener("dblclick", (event) => {
    if (pictures.mode) return;
    let point = pointAt(event), path = pathAt(doc, point.x, point.y), leaf = path.at(-1) ?? backdropAt(doc, point.x, point.y);
    if (session)
      typing.setSelectionRange(...session.wordAt(session.indexAt(point))), draw();
    else if (leaf && isText(leaf))
      beginText(leaf, point);
    else if (leaf && isImage(leaf) && selected.includes(leaf))
      pictures.crop();
    else if (leaf) {
      let at = path.findIndex((e) => selected.includes(e));
      select([path[at + 1] ?? leaf]);
    }
  });
  overlay.addEventListener("pointermove", (event) => {
    if (event.buttons) return;
    let point = pointAt(event);
    if (pictures.mode)
      return overlay.style.cursor = pictures.mode.kind === "crop" ? "move" : "none", pictures.hover(point);
    let path = pathAt(doc, point.x, point.y), next = session ? null : pick(path, open);
    overlay.style.cursor = session && path.includes(session.element) ? "text" : next ? "move" : "default", next !== hovered && (hovered = next, draw());
  });
  overlay.addEventListener("pointerleave", () => {
    hovered = null, pictures.hover(null), draw();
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
    element.isConnected || (selected = []), history.commit("Edit text", before, selected), refresh(), resume();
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
    canGroup(parts) && change("Group", () => {
      let top = parts.at(-1);
      if (!isSvg(top)) {
        let box = doc.createElement("div");
        box.setAttribute("data-group", ""), box.setAttribute("style", "position:absolute;inset:0"), top.after(box), box.append(...parts), selected = [box];
        return;
      }
      let wrapper = doc.createElementNS(SVG3, "g");
      wrapper.setAttribute("data-name", "Group"), top.parentNode.insertBefore(wrapper, top.nextSibling), reparent(parts, wrapper, null), selected = [wrapper];
    });
  }
  function canGroup(parts) {
    return parts.length < 2 ? !1 : parts.every(isSvg) ? !0 : parts.every((p) => !isSvg(p) && p.parentElement === parts[0].parentElement && doc.defaultView.getComputedStyle(p).position === "absolute");
  }
  function canUngroup(element) {
    if (isHtmlGroup(element)) return !0;
    if (element.localName !== "g" || !childParts(element).length) return !1;
    let style = doc.defaultView.getComputedStyle(element);
    return style.opacity === "1" && ["clip-path", "mask", "filter"].every((p) => ["none", ""].includes(style.getPropertyValue(p))) && style.mixBlendMode === "normal";
  }
  function ungroup() {
    let groups = editable().filter(canUngroup);
    groups.length && change("Ungroup", () => {
      selected = groups.flatMap((g) => {
        let parts = [...g.children];
        if (isHtmlGroup(g)) {
          let { x, y } = grip(g).translate;
          return g.replaceWith(...parts), (x || y) && parts.forEach((p) => moveFrom(grip(p), x, y)), parts;
        }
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
        !isText(part) && !isImage(part) && copy.setAttribute("data-name", nameOf(part));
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
    let element = document.createElementNS(SVG3, tag);
    for (let [name, value] of Object.entries(attributes)) element.setAttribute(name, String(value));
    return element;
  }
  var outline = (box, kind) => shape("rect", { class: kind, x: box.left, y: box.top, width: box.right - box.left, height: box.bottom - box.top });
  function draw() {
    if (!doc) return;
    let marks = [];
    if (pictures.mode) return overlay.replaceChildren(...pictures.marks());
    let over = hovered && !selected.includes(hovered) && hovered.isConnected ? boxOf(hovered) : null;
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
      let box = selectionBox(), parts = editable(), picture2 = selected.length === 1 && isImage(selected[0]) ? frameOf(selected[0]) : null;
      if (picture2) {
        let corners = cornersOf(picture2);
        if (marks.push(shape("polygon", { class: "selected", points: corners.map((p) => `${p.x},${p.y}`).join(" ") })), parts.length) {
          let middle = middleOf(picture2), top = { x: (corners[0].x + corners[1].x) / 2, y: (corners[0].y + corners[1].y) / 2 }, far = Math.hypot(top.x - middle.x, top.y - middle.y) || 1, knob = { x: top.x + (top.x - middle.x) / far * (26 / scale), y: top.y + (top.y - middle.y) / far * (26 / scale) };
          marks.push(shape("line", { class: "selected", x1: top.x, y1: top.y, x2: knob.x, y2: knob.y })), marks.push(shape("circle", { class: "handle turn", "data-turn": "", cx: knob.x, cy: knob.y, r: 6 / scale }), ...handlesOf(picture2, scale, shape));
        }
      } else if (box) {
        marks.push(outline(box, "selected"));
        let scales = (p) => isSvg(p) || isImage(p) || isHtmlGroup(p) && [...p.children].every(isImage);
        if (parts.length === outermost(selected).length && parts.every(scales)) {
          let middle = { x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2 }, sides = !parts.some((p) => isText(p) || isImage(p) || p.querySelector("text, [data-asset]")), at = [["nw", box.left, box.top], ["ne", box.right, box.top], ["sw", box.left, box.bottom], ["se", box.right, box.bottom]];
          sides && (box.right - box.left) * scale > 36 && at.push(["n", middle.x, box.top], ["s", middle.x, box.bottom]), sides && (box.bottom - box.top) * scale > 36 && at.push(["w", box.left, middle.y], ["e", box.right, middle.y]);
          let size = 10 / scale;
          for (let [handle, x, y] of at)
            marks.push(shape("rect", { class: `handle ${handle}`, "data-handle": handle, x: x - size / 2, y: y - size / 2, width: size, height: size }));
        }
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
    let button2 = document.createElement("button");
    return button2.type = "button", button2.title = title, button2.setAttribute("aria-label", title), button2.append(icon(name)), button2.addEventListener("click", act), button2;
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
      if (!carried.length || carried.some((c) => c.contains(element) || isSvg(c) !== isSvg(element)) || !isSvg(element) && carried.some((c) => c.parentElement !== element.parentElement)) return null;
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
  var swatch = null, colorBox = $2("#colors");
  function listColors() {
    let scope = selected.length ? selected : allParts(doc).filter((e) => !childParts(e).length), colors = session ? [] : colorsIn(scope, doc);
    if ($2("#colors-title").textContent = session ? "Letter color" : selected.length ? "Colors in this part" : "Poster colors", session) {
      let style = doc.defaultView.getComputedStyle(session.styledElement());
      colors.push({ hex: toHex(isSvg(session.element) ? style.fill : style.color) ?? "#000000", uses: [] });
    }
    colorBox.replaceChildren(...colors.slice(0, 12).map((color) => {
      let label2 = document.createElement("label"), input = document.createElement("input"), code = document.createElement("span");
      return input.type = "color", input.value = color.hex, code.textContent = color.hex.toUpperCase(), input.setAttribute("aria-label", `Change ${color.hex.toUpperCase()}`), input.addEventListener("input", () => {
        swatch = color, code.textContent = input.value.toUpperCase(), session ? session.style({ [isSvg(session.element) ? "fill" : "color"]: input.value }) : recolor(color, input.value);
      }), input.addEventListener("change", () => {
        swatch = null, session ? typing.focus({ preventScroll: !0 }) : commit("Change color"), resume();
      }), label2.append(input, code), label2;
    }));
  }
  var fontSelect = $2("#font"), sizeInput = $2("#size"), family = (value) => value.split(",")[0].trim().replace(/^["']|["']$/g, ""), WEIGHTS = { 100: "Thin", 200: "Extra light", 300: "Light", 400: "Regular", 500: "Medium", 600: "Semibold", 700: "Bold", 800: "Extra bold", 900: "Black" };
  function inspect() {
    if (swatch) return;
    listColors(), $2("#coloring").hidden = selected.length > 0 && !colorBox.childElementCount, pictures.sync();
    let texts = session ? [session.styledElement()] : selected.filter(isText);
    if ($2("#type").hidden = !texts.length, !texts.length) return;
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
    return marked.forEach((e) => e.removeAttribute("data-part")), copy.querySelectorAll("[data-editor-ui]").forEach((node) => node.remove()), pictures.canonical(`<!doctype html>
${copy.outerHTML}
`);
  }
  function serializeMarked(parts) {
    let html = serialize(parts);
    return history.commit("", selected, selected), html;
  }
  function showAsk() {
    let parts = working?.parts ?? outermost(selected);
    $2("#ask-tag").hidden = !parts.length, $2("#ask-parts").textContent = parts.length ? label(parts) : "", $2("#ask-clear").hidden = !!working, askInput.disabled = !!working || !parts.length, askInput.placeholder = parts.length ? "What should change?" : "Select a part first", $2("#ask-send").disabled = !!working || !parts.length || !askInput.value.trim(), $2("#ask-stop").hidden = !working;
  }
  async function failure(response) {
    let detail = await response.json().then((data) => data.detail, () => null);
    return new Error(typeof detail == "string" ? detail : `The request failed (${response.status}).`);
  }
  function say(text, done) {
    reply.hidden = !1, $2("#reply-text").textContent = text;
    let back = $2("#reply-undo");
    back.hidden = !done, back.onclick = () => {
      if (history.current !== done) return say("You made other changes after this one. Undo those first.");
      undo(), say("Back to how it was.");
    };
  }
  async function ask(note) {
    endText(), await pictures.settle();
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
        let drawn = parse(pictures.live(markup), isSvg(old));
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
    let inert = new DOMParser().parseFromString(svg ? `<svg xmlns="${SVG3}">${markup}</svg>` : markup, "text/html"), root = svg ? inert.querySelector("svg") : inert.body, element = root?.firstElementChild;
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
  $2("#ask-clear").addEventListener("click", () => select([]));
  $2("#ask-stop").addEventListener("click", () => working?.abort.abort());
  async function save() {
    if (endText(), saving || (await pictures.settle(), saving || !history.dirty)) return;
    saving = !0, history.seal();
    let edit = history.current, html = serialize();
    errorBox.hidden = !0, refresh();
    try {
      let response = await fetch(api, { method: "PUT", headers, body: JSON.stringify({ html }) });
      if (!response.ok) throw await failure(response);
      let result = await response.json();
      history.markSaved(edit), $2("#issues").hidden = !result.issues.length, $2("#issues ul").replaceChildren(...result.issues.map((issue) => {
        let item = document.createElement("li");
        return item.textContent = issue, item;
      }));
      for (let [link, url] of [["#png-link", result.png], ["#pdf-link", result.pdf]]) $2(link).href = `${url}?v=${Date.now()}`;
    } catch (error) {
      fail(`${error.message} Your changes are still here. Try to save again.`);
    } finally {
      saving = !1, refresh();
    }
  }
  function fail(text) {
    errorBox.textContent = text, errorBox.hidden = !1;
  }
  errorBox.addEventListener("click", () => {
    errorBox.hidden = !0;
  });
  function refresh() {
    if (!doc) return;
    hovered && !hovered.isConnected && (hovered = null);
    let parts = editable();
    buttons.undo.disabled = !history.canUndo && !pictures.canUndo, buttons.redo.disabled = !history.canRedo, buttons.save.disabled = saving || !history.dirty, buttons.save.textContent = saving ? "Saving" : "Save", buttons.group.disabled = !canGroup(parts), buttons.ungroup.disabled = !parts.some(canUngroup);
    for (let b of [buttons.forward, buttons.backward, buttons.copy, buttons.remove]) b.disabled = !parts.length;
    statusLabel.textContent = saving ? "Saving and exporting" : history.dirty ? "Not saved" : "Saved", listLayers(), inspect(), showAsk(), draw();
  }
  function fit() {
    let room = Math.min((workspace.clientWidth - 64) / 1080, (workspace.clientHeight - 64) / 1350);
    scale = zoom ?? Math.max(room, 0.15), stage.style.setProperty("--scale", String(scale)), $2("#zoom-now").textContent = `${Math.round(scale * 100)}%`, draw();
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
  $2("#zoom-in").addEventListener("click", () => zoomTo(scale * 1.25));
  $2("#zoom-out").addEventListener("click", () => zoomTo(scale / 1.25));
  $2("#zoom-now").addEventListener("click", () => zoomTo(null));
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
    if (!doc || $2("#library").open) return;
    if (pictures.key(event)) return event.preventDefault();
    let command = event.metaKey || event.ctrlKey, key = event.key.toLowerCase(), field = event.target.matches("input:not([type=range], [type=color]), select, textarea") && event.target !== typing, control = event.target.matches("[type=range], [type=color]"), act = (run) => {
      event.preventDefault(), run();
    };
    if (command && key === "s") return act(() => {
      save();
    });
    if (field) return;
    if (command && key === "z") return act(event.shiftKey ? redo : undo);
    if (command && key === "y") return act(redo);
    if (session || pictures.mode) return;
    if (command && key === "g") return act(event.shiftKey ? ungroup : group);
    if (command && key === "d") return act(duplicate);
    if (command && (key === "=" || key === "+")) return act(() => zoomTo(scale * 1.25));
    if (command && key === "-") return act(() => zoomTo(scale / 1.25));
    if (command && key === "0") return act(() => zoomTo(null));
    if (command || control) return;
    if (key === "]") return act(() => reorder(1));
    if (key === "[") return act(() => reorder(-1));
    if (key === "delete" || key === "backspace") return act(remove);
    if (key === "escape") return act(() => select(open ? [open] : []));
    let button2 = event.target.closest("button, a, summary");
    if (key === "enter" && (!button2 || button2.matches(".row.is-selected .name")) && selected.length === 1) {
      if (isText(selected[0])) return act(() => beginText(selected[0]));
      if (isImage(selected[0])) return act(() => {
        pictures.crop();
      });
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
  var pictures = new Pictures({
    doc: () => doc,
    headers,
    project,
    selected: () => selected,
    editable: (element) => editable().some((part) => part.contains(element)) && !isLocked(pathTo(element, doc)),
    palette: () => colorsIn(allParts(doc).filter((e) => !childParts(e).length), doc).map((c) => c.hex.toUpperCase()),
    commit(name, into) {
      return history.commit(name, selected, selected, into), refresh(), history.current;
    },
    change: (name, act) => {
      change(name, () => {
        selected = act();
      }), select(selected);
    },
    whenIdle,
    endText,
    refresh,
    draw,
    scale: () => scale,
    fail,
    failure,
    drag,
    shape
  });
  async function load() {
    try {
      let response = await fetch(api);
      if (!response.ok) throw await failure(response);
      let html = pictures.live(await response.text()), ready = new Promise((resolve) => frame.addEventListener("load", resolve, { once: !0 }));
      frame.srcdoc = `<meta data-editor-ui http-equiv="Content-Security-Policy" content="${POSTER_CSP}">${html}`, await ready;
      let loaded = frame.contentDocument;
      await loaded.fonts.ready, measureWith(loaded), history = new History(loaded.documentElement), doc = loaded, fit(), refresh(), page.dataset.ready = "", await pictures.load().then(refresh, (error) => {
        doc.querySelector("[data-asset]") && fail(`The pictures did not load. ${error.message}`);
      });
    } catch (error) {
      statusLabel.textContent = "", fail(`The poster did not open. ${error.message}`);
    }
  }
  load();
})();
