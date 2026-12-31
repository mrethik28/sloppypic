import { type PosterColor, colorsIn, recolor, toHex } from "./colors";
import {
  type Box, type Picture, type Point, type Rect, HEIGHT, WIDTH, angleOf, boxOf, cornersOf, coversPoster, frameOf, grip,
  isHtmlGroup, isImage, isSvg, measureWith, middleOf, moveFrom, reparent, scaleFrom, setFrame, toCanvas, turnFrom, union,
} from "./geometry";
import { type Edit, History } from "./history";
import { loosen } from "./edits";
import { allParts, backdropAt, childParts, isLocked, isText, nameOf, pathAt, pathTo, pick, rootParts } from "./parts";
import { Pictures, handlesOf } from "./pictures";
import { type Guide, type Targets, guidesFor, nearest, snapMove, targets } from "./snap";
import { TextSession, styleText } from "./text";

const $ = <T extends Element = HTMLElement>(selector: string) => document.querySelector(selector) as T;
const SVG = "http://www.w3.org/2000/svg";
const page = document.body;
const api = page.dataset.api!;
const designer = page.dataset.designer!;
const csrf = $<HTMLMetaElement>('meta[name="csrf-token"]').content;
const headers = { "Content-Type": "application/json", "X-CSRF-Token": csrf };
const project = page.dataset.project!;
/** Of this site, a poster may load its pictures and nothing else. */
const POSTER_CSP = `img-src ${location.origin}${project}/files/assets/; default-src 'none'; script-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com`;

const frame = $<HTMLIFrameElement>("#poster-frame");
const workspace = $("#workspace");
const stage = $("#stage");
const overlay = $<SVGSVGElement>("#overlay");
const typing = $<HTMLTextAreaElement>("#typing");
const layers = $("#layers");
const buttons = {
  undo: $<HTMLButtonElement>("#undo"), redo: $<HTMLButtonElement>("#redo"), save: $<HTMLButtonElement>("#save"),
  group: $<HTMLButtonElement>("#group"), ungroup: $<HTMLButtonElement>("#ungroup"),
  forward: $<HTMLButtonElement>("#forward"), backward: $<HTMLButtonElement>("#backward"),
  copy: $<HTMLButtonElement>("#duplicate"), remove: $<HTMLButtonElement>("#remove"),
};
const statusLabel = $("#save-status");
const errorBox = $("#error");
const askForm = $<HTMLFormElement>("#ask");
const askInput = $<HTMLTextAreaElement>("#ask-text");
const reply = $("#reply");

let doc: Document;
let history: History;
let selected: Element[] = [];
let open: Element | null = null; // the group whose parts a click selects
let hovered: Element | null = null;
let session: TextSession | null = null;
let guides: Guide[] = [];
let scale = 1;
let zoom: number | null = null; // null fits the poster to the window
let saving = false;
let working: { parts: Element[]; started: number; abort: AbortController } | null = null;
const unfolded = new WeakSet<Element>();
let dragging = false;
const waiting: (() => void)[] = [];

/** A new picture can arrive at any time. It must not mix with a drag or with typing. */
const idle = () => !dragging && !session && !swatch;
function whenIdle(act: () => void): void { if (idle()) act(); else waiting.push(act); }
function resume(): void { while (waiting.length && idle()) waiting.shift()!(); }

/* Edits */

function commit(label: string, before: Element[] = selected): void {
  history.commit(label, before, selected);
  refresh();
}

function change(label: string, act: () => void): void {
  endText();
  const before = selected;
  act();
  commit(label, before);
}

function step(edit: Edit | null, back: boolean): void {
  if (!edit) return;
  select((back ? edit.selectedBefore : edit.selectedAfter).filter((e) => e.isConnected));
}

function undo(): void { endText(); if (pictures.undo()) return; step(history.undo(), true); refresh(); }
function redo(): void { endText(); if (pictures.canUndo) return; step(history.redo(), false); refresh(); }

/* Selection */

function select(elements: Element[]): void {
  if (pictures.mode && (elements.length !== 1 || elements[0] !== pictures.mode.element)) pictures.finish(true);
  selected = elements;
  const path = elements[0] ? pathTo(elements[0], doc) : [];
  open = path.at(-2) ?? null;
  for (const element of elements) for (const parent of pathTo(element, doc).slice(0, -1)) unfolded.add(parent);
  refresh();
}

/** A selected group already holds its parts, so never move a part twice. */
const outermost = (elements: Element[]) => elements.filter((e) => !elements.some((other) => other !== e && other.contains(e)));
const inOrder = (elements: Element[]) => {
  const order = new Map(allParts(doc).map((e, i) => [e, i]));
  return [...elements].sort((a, b) => order.get(a)! - order.get(b)!);
};
const editable = () => outermost(selected).filter((e) => !isLocked(pathTo(e, doc)) && !working?.parts.some((p) => p.contains(e) || e.contains(p)));
const selectionBox = (elements = selected) => union(elements.map(boxOf).filter((b) => b !== null));

/* Pointer */

function pointAt(event: PointerEvent | MouseEvent): Point {
  const r = overlay.getBoundingClientRect();
  return { x: (event.clientX - r.left) / scale, y: (event.clientY - r.top) / scale };
}

function drag(event: PointerEvent, move: (p: Point, e: PointerEvent) => void, finish: (moved: boolean) => void): void {
  const start = { x: event.clientX, y: event.clientY };
  let moved = false;
  dragging = true;
  const onMove = (e: PointerEvent) => {
    if (e.pointerId !== event.pointerId) return;
    moved ||= Math.hypot(e.clientX - start.x, e.clientY - start.y) > 3;
    if (moved) move(pointAt(e), e);
  };
  const stop = (keep: boolean) => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    window.removeEventListener("pointercancel", onCancel);
    window.removeEventListener("keydown", onKey, true);
    if (!keep) history.revert();
    guides = [];
    finish(moved && keep);
    dragging = false;
    draw();
    resume();
  };
  const onUp = (e: PointerEvent) => { if (e.pointerId === event.pointerId) stop(true); };
  const onCancel = () => stop(false);
  const onKey = (e: KeyboardEvent) => {
    if (e.key !== "Escape") return;
    e.stopPropagation();
    e.preventDefault();
    stop(false);
  };
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onCancel);
  window.addEventListener("keydown", onKey, true);
}

function snapTargets(moving: Element[]): Targets {
  const parts = allParts(doc);
  const free = (e: Element) => !moving.some((m) => m.contains(e) || e.contains(m));
  const near = new Set([...rootParts(doc), ...moving.flatMap((m) => (m.parentElement ? childParts(m.parentElement) : []))]);
  const visible = (boxes: (Box | null)[]) => boxes.filter((b) => b !== null).filter((b) => !coversPoster(b));
  return targets(visible([...near].filter(free).map(boxOf)), visible(parts.filter(isText).filter(free).map(boxOf)));
}

function beginMove(event: PointerEvent, from: Point): void {
  const moving = editable();
  const box = selectionBox(moving);
  if (!moving.length || !box) return;
  const grips = moving.map(grip);
  const goals = snapTargets(moving);
  drag(event, (p, e) => {
    let dx = p.x - from.x;
    let dy = p.y - from.y;
    if (e.shiftKey) Math.abs(dx) > Math.abs(dy) ? (dy = 0) : (dx = 0);
    guides = [];
    if (!e.metaKey && !e.ctrlKey) {
      const snap = snapMove({ left: box.left + dx, right: box.right + dx, top: box.top + dy, bottom: box.bottom + dy }, goals, 7 / scale);
      if (!e.shiftKey || dx) dx += snap.dx;
      if (!e.shiftKey || dy) dy += snap.dy;
      guides = snap.guides.filter((g) => !e.shiftKey || (g.axis === "x" ? dx : dy));
    }
    grips.forEach((g) => moveFrom(g, dx, dy));
    draw();
  }, (moved) => { if (moved) commit(`Move ${label(moving)}`); });
}

type Handle = "nw" | "ne" | "sw" | "se" | "n" | "e" | "s" | "w";

function beginScale(event: PointerEvent, handle: Handle): void {
  const parts = editable();
  const box = selectionBox(parts);
  if (!box) return;
  if (parts.length === 1 && isImage(parts[0])) return beginImageScale(event, handle, parts[0]);
  const grips = parts.flatMap((p) => (isHtmlGroup(p) ? [...p.children] : [p])).map(grip);
  const goals = snapTargets(parts);
  const anchor = { x: handle.includes("w") ? box.right : box.left, y: handle.includes("n") ? box.bottom : box.top };
  const corner = { x: handle.includes("w") ? box.left : box.right, y: handle.includes("n") ? box.top : box.bottom };
  const width = corner.x - anchor.x;
  const height = corner.y - anchor.y;
  const least = (size: number) => 4 / Math.max(Math.abs(size), 4);
  drag(event, (p, e) => {
    const snapping = !e.metaKey && !e.ctrlKey;
    const reach = snapping ? 7 / scale : 0;
    const x = p.x + (nearest([p.x], [...goals.x, ...goals.marginX], reach) ?? 0);
    const y = p.y + (nearest([p.y], [...goals.y, ...goals.marginY], reach) ?? 0);
    let sx = Math.max((x - anchor.x) / width, least(width));
    let sy = Math.max((y - anchor.y) / height, least(height));
    if (handle.length === 2) {
      // Corners keep the proportions. Follow the side that snapped, or else the pointer.
      const along = ((p.x - anchor.x) * width + (p.y - anchor.y) * height) / (width * width + height * height);
      const size = x !== p.x && (y === p.y || Math.abs(x - p.x) < Math.abs(y - p.y)) ? sx : y !== p.y ? sy : along;
      sx = sy = Math.max(size, least(width), least(height));
    } else if (/[ns]/.test(handle)) sx = 1;
    else sy = 1;
    grips.forEach((g) => scaleFrom(g, anchor, sx, sy));
    const edges = { x: anchor.x + width * sx, y: anchor.y + height * sy };
    guides = snapping ? guidesFor(/[ew]/.test(handle) ? [edges.x] : [], /[ns]/.test(handle) ? [edges.y] : [], goals) : [];
    draw();
  }, (moved) => { if (moved) commit(`Resize ${label(parts)}`); });
}

/** One picture is resized along its own sides, also when it is turned. Only Shift may distort it. */
function beginImageScale(event: PointerEvent, handle: Handle, element: Picture): void {
  const start = frameOf(element);
  const card = pictures.cards.get(element.getAttribute("data-asset")!);
  if (!start) return;
  const { matrix } = start;
  const back = matrix.inverse();
  const straight = Math.abs(matrix.b) < 1e-6 && Math.abs(matrix.c) < 1e-6;
  const goals = snapTargets([element]);
  const west = handle.includes("w");
  const north = handle.includes("n");
  const across = west || handle.includes("e");
  const down = north || handle.includes("s");
  let free = false;
  let { rect } = start;
  drag(event, (p, e) => {
    if (e.shiftKey && !free) {
      free = true;
      if (card) loosen(element, card);
      rect = frameOf(element)?.rect ?? rect;
    }
    const reach = straight && !e.metaKey && !e.ctrlKey ? 7 / scale : 0;
    const dx = across && reach ? nearest([p.x], [...goals.x, ...goals.marginX], reach) ?? 0 : 0;
    const dy = down && reach ? nearest([p.y], [...goals.y, ...goals.marginY], reach) ?? 0 : 0;
    const anchor = { x: west ? rect.x + rect.width : rect.x, y: north ? rect.y + rect.height : rect.y };
    const sizeAt = (at: Point) => {
      const q = back.transformPoint(at);
      return { x: ((q.x - anchor.x) * (west ? -1 : 1)) / rect.width, y: ((q.y - anchor.y) * (north ? -1 : 1)) / rect.height };
    };
    const to = sizeAt({ x: p.x + dx, y: p.y + dy });
    let sx = across ? to.x : 1;
    let sy = down ? to.y : 1;
    if (!e.shiftKey) {
      const raw = sizeAt(p);
      const [w2, h2] = [rect.width ** 2, rect.height ** 2];
      const along = across && down ? (raw.x * w2 + raw.y * h2) / (w2 + h2) : across ? to.x : to.y;
      const snapped = across && down && (dx || dy) ? (dx && (!dy || Math.abs(dx) < Math.abs(dy)) ? to.x : to.y) : along;
      sx = sy = snapped;
    }
    const least = 8 / Math.min(rect.width * Math.hypot(matrix.a, matrix.b), rect.height * Math.hypot(matrix.c, matrix.d));
    if (sx === sy) sx = sy = Math.max(sx, least);
    const width = rect.width * Math.max(sx, 0.01);
    const height = rect.height * Math.max(sy, 0.01);
    // A side that is not pulled grows from its middle.
    const next: Rect = {
      x: across ? (west ? anchor.x - width : anchor.x) : rect.x + (rect.width - width) / 2,
      y: down ? (north ? anchor.y - height : anchor.y) : rect.y + (rect.height - height) / 2,
      width, height,
    };
    // The space of an HTML picture starts in its middle, so go back to where the drag began.
    setFrame(element, start, next);
    const a = toCanvas(matrix, west ? next.x : next.x + width, north ? next.y : next.y + height);
    guides = reach ? guidesFor(across ? [a.x] : [], down ? [a.y] : [], goals) : [];
    draw();
  }, (moved) => { if (moved) commit(`Resize ${label([element])}`); });
}

function beginTurn(event: PointerEvent, element: Picture): void {
  const start = frameOf(element);
  if (!start) return;
  const held = grip(element);
  const middle = middleOf(start);
  const first = angleOf(start);
  const angle = (p: Point) => (Math.atan2(p.y - middle.y, p.x - middle.x) * 180) / Math.PI;
  const from = angle(pointAt(event));
  drag(event, (p, e) => {
    const free = first + angle(p) - from;
    const grid = e.shiftKey ? 15 : 45;
    const near = Math.round(free / grid) * grid;
    turnFrom(held, middle, (e.shiftKey || Math.abs(near - free) < 3 ? near : free) - first);
    draw();
    pictures.sync();
  }, (moved) => { if (moved) commit(`Rotate ${label([element])}`); else pictures.sync(); });
}

overlay.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  event.preventDefault();
  const point = pointAt(event);
  if (pictures.mode) return pictures.pointerdown(event, point);
  if ((event.target as Element).hasAttribute("data-turn")) return beginTurn(event, selected[0] as Picture);
  const handle = (event.target as Element).getAttribute("data-handle") as Handle | null;
  if (handle) return beginScale(event, handle);
  const path = pathAt(doc, point.x, point.y);
  if (session) {
    if (path.includes(session.element)) return selectLetters(event, point);
    endText();
  }
  (document.activeElement as HTMLElement | null)?.blur?.();
  const leaf = path.at(-1) ?? null;
  const target = event.metaKey || event.ctrlKey ? leaf : pick(path, open);
  if (event.shiftKey) {
    if (target) select(selected.includes(target) ? selected.filter((e) => e !== target) : [...selected, target]);
    return;
  }
  if (!target) {
    const backdrop = backdropAt(doc, point.x, point.y);
    if (backdrop && selected.includes(backdrop)) return beginMove(event, point);
    open = null;
    select(backdrop ? [backdrop] : []);
    return;
  }
  // Dragging anything that is already selected moves the whole selection.
  if (!path.some((e) => selected.includes(e)) || event.metaKey || event.ctrlKey) select([target]);
  beginMove(event, point);
});

overlay.addEventListener("dblclick", (event) => {
  if (pictures.mode) return;
  const point = pointAt(event);
  const path = pathAt(doc, point.x, point.y);
  const leaf = path.at(-1) ?? backdropAt(doc, point.x, point.y);
  if (session) {
    typing.setSelectionRange(...session.wordAt(session.indexAt(point)));
    draw();
  } else if (leaf && isText(leaf)) {
    beginText(leaf, point);
  } else if (leaf && isImage(leaf) && selected.includes(leaf)) {
    void pictures.crop();
  } else if (leaf) {
    const at = path.findIndex((e) => selected.includes(e));
    select([path[at + 1] ?? leaf]);
  }
});

overlay.addEventListener("pointermove", (event) => {
  if (event.buttons) return;
  const point = pointAt(event);
  if (pictures.mode) {
    overlay.style.cursor = pictures.mode.kind === "crop" ? "move" : "none";
    return pictures.hover(point);
  }
  const path = pathAt(doc, point.x, point.y);
  const next = session ? null : pick(path, open);
  overlay.style.cursor = session && path.includes(session.element) ? "text" : next ? "move" : "default";
  if (next !== hovered) { hovered = next; draw(); }
});
overlay.addEventListener("pointerleave", () => { hovered = null; pictures.hover(null); draw(); });

/* Text */

function beginText(element: Element, point?: Point): void {
  endText();
  if (isLocked(pathTo(element, doc)) || working?.parts.some((p) => p.contains(element))) return;
  select([element]);
  session = new TextSession(element, typing, () => { draw(); inspect(); });
  typing.focus({ preventScroll: true });
  if (point) typing.setSelectionRange(...session.wordAt(session.indexAt(point)));
  else typing.select();
  draw();
  inspect();
}

function selectLetters(event: PointerEvent, point: Point): void {
  const from = event.shiftKey ? typing.selectionStart : session!.indexAt(point);
  const extend = (p: Point) => {
    if (!session) return;
    const to = session.indexAt(p);
    typing.setSelectionRange(Math.min(from, to), Math.max(from, to), to < from ? "backward" : "forward");
    draw();
  };
  typing.focus({ preventScroll: true });
  extend(point);
  drag(event, extend, () => inspect());
}

function endText(): void {
  if (!session) return;
  const { element, touched } = session;
  session.end();
  if (!touched) history.revert();
  session = null;
  typing.value = "";
  typing.blur();
  const before = selected;
  if (!element.isConnected) selected = [];
  history.commit("Edit text", before, selected);
  refresh();
  resume();
}

for (const kind of ["keyup", "select", "input", "focus", "blur"]) typing.addEventListener(kind, () => { if (session) { draw(); inspect(); } });
typing.addEventListener("keydown", (event) => {
  if ((event.key === "Enter" || event.key === "Escape") && !event.isComposing) {
    event.preventDefault();
    event.stopPropagation();
    endText();
  } else requestAnimationFrame(() => { if (session) draw(); });
});

/* Changing the tree */

const label = (parts: Element[]) => (parts.length === 1 ? nameOf(parts[0]) : `${parts.length} parts`);

function group(): void {
  const parts = inOrder(editable());
  if (!canGroup(parts)) return;
  change("Group", () => {
    const top = parts.at(-1)!;
    if (!isSvg(top)) {
      // It covers the same area as the parent, so the parts keep their places.
      const box = doc.createElement("div");
      box.setAttribute("data-group", "");
      box.setAttribute("style", "position:absolute;inset:0");
      top.after(box);
      box.append(...parts);
      selected = [box];
      return;
    }
    const wrapper = doc.createElementNS(SVG, "g");
    wrapper.setAttribute("data-name", "Group");
    top.parentNode!.insertBefore(wrapper, top.nextSibling);
    reparent(parts, wrapper, null);
    selected = [wrapper];
  });
}

function canGroup(parts: Element[]): boolean {
  if (parts.length < 2) return false;
  if (parts.every(isSvg)) return true;
  // HTML parts only keep their places if they don't depend on what is around them.
  return parts.every((p) => !isSvg(p) && p.parentElement === parts[0].parentElement && doc.defaultView!.getComputedStyle(p).position === "absolute");
}

/** Effects that belong to the group as a whole cannot be handed to its parts. */
function canUngroup(element: Element): boolean {
  if (isHtmlGroup(element)) return true;
  if (element.localName !== "g" || !childParts(element).length) return false;
  const style = doc.defaultView!.getComputedStyle(element);
  return style.opacity === "1" && ["clip-path", "mask", "filter"].every((p) => ["none", ""].includes(style.getPropertyValue(p)))
    && style.mixBlendMode === "normal";
}

function ungroup(): void {
  const groups = editable().filter(canUngroup);
  if (!groups.length) return;
  change("Ungroup", () => {
    selected = groups.flatMap((g) => {
      const parts = [...g.children];
      if (isHtmlGroup(g)) {
        const { x, y } = grip(g).translate;
        g.replaceWith(...parts);
        if (x || y) parts.forEach((p) => moveFrom(grip(p), x, y));
        return parts;
      }
      reparent(parts, g.parentElement!, g);
      g.remove();
      return parts.filter((p) => pathTo(p, doc).length);
    });
  });
}

function reorder(direction: 1 | -1): void {
  const parts = inOrder(editable());
  if (!parts.length) return;
  change(direction > 0 ? "Bring forward" : "Send backward", () => {
    for (const part of direction > 0 ? parts.toReversed() : parts) {
      const siblings = part.parentElement!.localName === "body" ? rootParts(doc) : childParts(part.parentElement!);
      const next = siblings[siblings.indexOf(part) + direction];
      if (!next || parts.includes(next)) continue;
      part.parentNode!.insertBefore(part, direction > 0 ? next.nextSibling : next);
    }
  });
}

function remove(): void {
  const parts = editable();
  if (!parts.length) return;
  change(`Delete ${label(parts)}`, () => {
    parts.forEach((p) => p.remove());
    selected = [];
  });
}

function duplicate(): void {
  const parts = inOrder(editable());
  if (!parts.length) return;
  change(`Duplicate ${label(parts)}`, () => {
    selected = parts.map((part) => {
      const copy = part.cloneNode(true) as Element;
      if (!isText(part) && !isImage(part)) copy.setAttribute("data-name", nameOf(part));
      // Two elements must not share an id. The original keeps it, so links still work.
      for (const e of [copy, ...copy.querySelectorAll("[id]")]) {
        if (e !== copy && e.id && !e.hasAttribute("data-name")) e.setAttribute("data-name", nameOf(e));
        e.removeAttribute("id");
      }
      part.after(copy);
      moveFrom(grip(copy), 24, 24);
      return copy;
    });
  });
}

function nudge(dx: number, dy: number): void {
  const parts = editable();
  if (parts.length) change(`Move ${label(parts)}`, () => parts.forEach((p) => moveFrom(grip(p), dx, dy)));
}

/* Drawing on top of the poster */

function shape(tag: string, attributes: Record<string, string | number>): SVGElement {
  const element = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, String(value));
  return element;
}
const outline = (box: Box, kind: string) =>
  shape("rect", { class: kind, x: box.left, y: box.top, width: box.right - box.left, height: box.bottom - box.top });

function draw(): void {
  if (!doc) return;
  const marks: SVGElement[] = [];
  if (pictures.mode) return overlay.replaceChildren(...pictures.marks());
  const over = hovered && !selected.includes(hovered) && hovered.isConnected ? boxOf(hovered) : null;
  if (over) marks.push(outline(over, "hover"));
  for (const part of working?.parts ?? []) {
    const box = part.isConnected ? boxOf(part) : null;
    if (box) marks.push(outline(box, "working"));
  }
  for (const g of guides) {
    marks.push(shape("line", g.axis === "x"
      ? { class: g.margin ? "guide margin" : "guide", x1: g.at, x2: g.at, y1: 0, y2: HEIGHT }
      : { class: g.margin ? "guide margin" : "guide", y1: g.at, y2: g.at, x1: 0, x2: WIDTH }));
  }
  if (session) {
    const { caret, letters } = session.marks();
    for (const quad of letters) marks.push(shape("polygon", { class: "letters", points: quad.map((p) => `${p.x},${p.y}`).join(" ") }));
    if (caret) marks.push(shape("line", { class: "caret", x1: caret[0].x, y1: caret[0].y, x2: caret[1].x, y2: caret[1].y }));
  } else if (selected.length) {
    if (selected.length > 1) for (const e of selected) { const box = boxOf(e); if (box) marks.push(outline(box, "hover")); }
    const box = selectionBox();
    const parts = editable();
    const picture = selected.length === 1 && isImage(selected[0]) ? frameOf(selected[0]) : null;
    if (picture) {
      const corners = cornersOf(picture);
      marks.push(shape("polygon", { class: "selected", points: corners.map((p) => `${p.x},${p.y}`).join(" ") }));
      if (parts.length) {
        const middle = middleOf(picture);
        const top = { x: (corners[0].x + corners[1].x) / 2, y: (corners[0].y + corners[1].y) / 2 };
        const far = Math.hypot(top.x - middle.x, top.y - middle.y) || 1;
        const knob = { x: top.x + ((top.x - middle.x) / far) * (26 / scale), y: top.y + ((top.y - middle.y) / far) * (26 / scale) };
        marks.push(shape("line", { class: "selected", x1: top.x, y1: top.y, x2: knob.x, y2: knob.y }));
        marks.push(shape("circle", { class: "handle turn", "data-turn": "", cx: knob.x, cy: knob.y, r: 6 / scale }), ...handlesOf(picture, scale, shape));
      }
    } else if (box) {
      marks.push(outline(box, "selected"));
      const scales = (p: Element): boolean => isSvg(p) || isImage(p) || (isHtmlGroup(p) && [...p.children].every(isImage));
      if (parts.length === outermost(selected).length && parts.every(scales)) {
        const middle = { x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2 };
        // Pulling one side would distort letters and pictures, so they only get corners.
        const sides = !parts.some((p) => isText(p) || isImage(p) || p.querySelector("text, [data-asset]"));
        const at: [Handle, number, number][] = [["nw", box.left, box.top], ["ne", box.right, box.top], ["sw", box.left, box.bottom], ["se", box.right, box.bottom]];
        if (sides && (box.right - box.left) * scale > 36) at.push(["n", middle.x, box.top], ["s", middle.x, box.bottom]);
        if (sides && (box.bottom - box.top) * scale > 36) at.push(["w", box.left, middle.y], ["e", box.right, middle.y]);
        const size = 10 / scale;
        for (const [handle, x, y] of at) {
          marks.push(shape("rect", { class: `handle ${handle}`, "data-handle": handle, x: x - size / 2, y: y - size / 2, width: size, height: size }));
        }
      }
    }
  }
  overlay.replaceChildren(...marks);
}

/* Layers */

const ICONS = {
  fold: "M9 6l6 6-6 6", shown: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  hidden: "M3 3l18 18M10 5.300c7-1 12 6.700 12 6.700s-1 1.800-3 3.700M6 7c-2.600 2-4 5-4 5s4 7 10 7c2 0 3.600-.7 5-1.600",
  locked: "M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3", unlocked: "M6 11h12v9H6zM8 11V7a4 4 0 0 1 7.700-1.500",
};
function icon(name: keyof typeof ICONS): SVGElement {
  const svg = shape("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
  svg.append(shape("path", { d: ICONS[name] }));
  return svg;
}
function toggle(name: keyof typeof ICONS, title: string, act: () => void): HTMLButtonElement {
  const button = document.createElement("button");
  button.type = "button";
  button.title = title;
  button.setAttribute("aria-label", title);
  button.append(icon(name));
  button.addEventListener("click", act);
  return button;
}
const isHidden = (e: Element) => (e as SVGElement).style.display === "none";

let carried: Element[] = [];
function layerRow(element: Element, depth: number): HTMLLIElement {
  const item = document.createElement("li");
  const row = document.createElement("div");
  const parts = childParts(element);
  const name = nameOf(element);
  const locked = element.hasAttribute("data-locked");
  row.className = "row";
  row.style.setProperty("--depth", String(depth));
  row.classList.toggle("is-selected", selected.includes(element));
  row.classList.toggle("is-hidden", isHidden(element));
  if (parts.length) {
    const fold = toggle("fold", `${unfolded.has(element) ? "Close" : "Open"} ${name}`, () => {
      unfolded.has(element) ? unfolded.delete(element) : unfolded.add(element);
      listLayers();
    });
    fold.classList.add("fold");
    fold.setAttribute("aria-expanded", String(unfolded.has(element)));
    row.append(fold);
  }
  const main = document.createElement("button");
  main.type = "button";
  main.className = "name";
  main.textContent = name;
  main.setAttribute("aria-pressed", String(selected.includes(element)));
  main.addEventListener("click", (event) => {
    endText();
    if (event.shiftKey || event.metaKey || event.ctrlKey) select(selected.includes(element) ? selected.filter((e) => e !== element) : [...selected, element]);
    else select([element]);
  });
  main.addEventListener("dblclick", () => (isText(element) ? beginText(element) : rename(element)));
  main.addEventListener("pointerenter", () => { hovered = element; draw(); });
  main.addEventListener("pointerleave", () => { hovered = null; draw(); });
  row.append(main);
  const lock = toggle(locked ? "locked" : "unlocked", `${locked ? "Unlock" : "Lock"} ${name}`, () =>
    change(locked ? "Unlock" : "Lock", () => (locked ? element.removeAttribute("data-locked") : element.setAttribute("data-locked", ""))));
  const eye = toggle(isHidden(element) ? "hidden" : "shown", `${isHidden(element) ? "Show" : "Hide"} ${name}`, () =>
    change(isHidden(element) ? "Show" : "Hide", () => {
      const { style } = element as SVGElement;
      isHidden(element) ? style.removeProperty("display") : style.setProperty("display", "none");
      if (!element.getAttribute("style")) element.removeAttribute("style");
    }));
  lock.classList.toggle("is-on", locked);
  eye.classList.toggle("is-on", isHidden(element));
  row.append(lock, eye);

  row.draggable = true;
  row.addEventListener("dragstart", (event) => {
    endText();
    carried = selected.includes(element) ? inOrder(outermost(selected)) : [element];
    event.dataTransfer!.effectAllowed = "move";
    event.dataTransfer!.setData("text/plain", name);
  });
  const place = (event: DragEvent) => {
    if (!carried.length || carried.some((c) => c.contains(element) || isSvg(c) !== isSvg(element))) return null;
    if (!isSvg(element) && carried.some((c) => c.parentElement !== element.parentElement)) return null;
    const r = row.getBoundingClientRect();
    const y = (event.clientY - r.top) / r.height;
    if (element.localName === "g" && y > 0.28 && y < 0.72) return "into";
    return y < 0.5 ? "above" : "below";
  };
  row.addEventListener("dragover", (event) => {
    const where = place(event);
    if (!where) return;
    event.preventDefault();
    row.dataset.drop = where;
  });
  row.addEventListener("dragleave", () => { delete row.dataset.drop; });
  row.addEventListener("dragend", () => { carried = []; });
  row.addEventListener("drop", (event) => {
    const where = place(event);
    if (!where) return;
    event.preventDefault();
    const moving = carried;
    carried = [];
    change(`Reorder ${label(moving)}`, () => {
      // The list shows the front first, so "above" in the list is later in the file.
      let next: Node | null = null;
      if (where !== "into") {
        next = where === "above" ? element.nextSibling : element;
        while (next && moving.includes(next as Element)) next = next.nextSibling;
      }
      reparent(moving, where === "into" ? element : element.parentElement!, next);
      selected = moving;
    });
    select(selected);
  });
  item.append(row);
  if (parts.length && unfolded.has(element)) {
    const list = document.createElement("ul");
    list.append(...parts.toReversed().map((p) => layerRow(p, depth + 1)));
    item.append(list);
  }
  return item;
}

function listLayers(): void {
  const focused = document.activeElement?.closest("#layers") ? document.activeElement.getAttribute("aria-label") ?? document.activeElement.textContent : null;
  const list = document.createElement("ul");
  list.append(...rootParts(doc).toReversed().map((p) => layerRow(p, 0)));
  const top = layers.scrollTop;
  layers.replaceChildren(list);
  layers.scrollTop = top;
  if (focused) [...layers.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === focused)?.focus({ preventScroll: true });
  layers.querySelector(".is-selected")?.scrollIntoView({ block: "nearest" });
}

function rename(element: Element): void {
  const row = [...layers.querySelectorAll<HTMLElement>(".row.is-selected .name")][0];
  if (!row) return;
  const input = document.createElement("input");
  input.className = "name";
  input.value = nameOf(element);
  input.setAttribute("aria-label", "Layer name");
  row.replaceWith(input);
  input.select();
  let done = false;
  const finish = (keep: boolean) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    if (keep && name && name !== nameOf(element)) change("Rename", () => element.setAttribute("data-name", name));
    else listLayers();
  };
  input.addEventListener("keydown", (event) => {
    event.stopPropagation();
    if (event.key === "Enter") finish(true);
    if (event.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

/* Colors and type */

let swatch: PosterColor | null = null;
const colorBox = $("#colors");
function listColors(): void {
  const scope = selected.length ? selected : allParts(doc).filter((e) => !childParts(e).length);
  const colors = session ? [] : colorsIn(scope, doc);
  $("#colors-title").textContent = session ? "Letter color" : selected.length ? "Colors in this part" : "Poster colors";
  if (session) {
    const style = doc.defaultView!.getComputedStyle(session.styledElement());
    colors.push({ hex: toHex(isSvg(session.element) ? style.fill : style.color) ?? "#000000", uses: [] });
  }
  colorBox.replaceChildren(...colors.slice(0, 12).map((color) => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    const code = document.createElement("span");
    input.type = "color";
    input.value = color.hex;
    code.textContent = color.hex.toUpperCase();
    input.setAttribute("aria-label", `Change ${color.hex.toUpperCase()}`);
    input.addEventListener("input", () => {
      swatch = color;
      code.textContent = input.value.toUpperCase();
      if (session) session.style({ [isSvg(session.element) ? "fill" : "color"]: input.value });
      else recolor(color, input.value);
    });
    input.addEventListener("change", () => {
      swatch = null;
      if (session) typing.focus({ preventScroll: true });
      else commit("Change color");
      resume();
    });
    label.append(input, code);
    return label;
  }));
}

const fontSelect = $<HTMLSelectElement>("#font");
const sizeInput = $<HTMLInputElement>("#size");
const family = (value: string) => value.split(",")[0].trim().replace(/^["']|["']$/g, "");
const WEIGHTS: Record<string, string> = { "100": "Thin", "200": "Extra light", "300": "Light", "400": "Regular", "500": "Medium", "600": "Semibold", "700": "Bold", "800": "Extra bold", "900": "Black" };

function inspect(): void {
  if (swatch) return; // rebuilding the list would close the open color picker
  listColors();
  $("#coloring").hidden = selected.length > 0 && !colorBox.childElementCount;
  pictures.sync();
  const texts = session ? [session.styledElement()] : selected.filter(isText);
  $("#type").hidden = !texts.length;
  if (!texts.length) return;
  const style = doc.defaultView!.getComputedStyle(texts[0]);
  if (document.activeElement !== sizeInput) sizeInput.value = String(Math.round(parseFloat(style.fontSize)));
  const loaded = new Map<string, string>();
  for (const face of doc.fonts) {
    const name = family(face.family);
    const weight = face.weight === "normal" ? "400" : face.weight === "bold" ? "700" : face.weight;
    if (face.style === "normal") loaded.set(`${name}|${weight}`, `${name} ${WEIGHTS[weight] ?? weight}`);
  }
  const now = `${family(style.fontFamily)}|${style.fontWeight}`;
  if (!loaded.has(now)) loaded.set(now, `${family(style.fontFamily)} ${WEIGHTS[style.fontWeight] ?? style.fontWeight}`);
  fontSelect.replaceChildren(...[...loaded].sort((a, b) => a[1].localeCompare(b[1])).map(([value, name]) => new Option(name, value, false, value === now)));
}

function styleLetters(styles: Record<string, string>, name: string): void {
  if (session) {
    session.style(styles);
    typing.focus({ preventScroll: true });
  } else change(name, () => selected.filter(isText).forEach((t) => styleText(t, styles)));
}
fontSelect.addEventListener("change", () => {
  const [name, weight] = fontSelect.value.split("|");
  styleLetters({ "font-family": `'${name}', sans-serif`, "font-weight": weight }, "Change font");
});
sizeInput.addEventListener("change", () => {
  const size = Math.min(1200, Math.max(8, Number(sizeInput.value) || 0));
  styleLetters({ "font-size": `${size}px` }, "Change size");
});

/* Asking the designer */

function serialize(marked: Element[] = []): string {
  marked.forEach((e, i) => e.setAttribute("data-part", String(i + 1)));
  const copy = doc.documentElement.cloneNode(true) as Element;
  marked.forEach((e) => e.removeAttribute("data-part"));
  copy.querySelectorAll("[data-editor-ui]").forEach((node) => node.remove());
  return pictures.canonical(`<!doctype html>\n${copy.outerHTML}\n`);
}

/** Marking parts for the designer must not count as an edit. */
function serializeMarked(parts: Element[]): string {
  const html = serialize(parts);
  history.commit("", selected, selected);
  return html;
}

function showAsk(): void {
  const parts = working?.parts ?? outermost(selected);
  $("#ask-tag").hidden = !parts.length;
  $("#ask-parts").textContent = parts.length ? label(parts) : "";
  $("#ask-clear").hidden = !!working;
  askInput.disabled = !!working || !parts.length;
  askInput.placeholder = parts.length ? "What should change?" : "Select a part first";
  $<HTMLButtonElement>("#ask-send").disabled = !!working || !parts.length || !askInput.value.trim();
  $("#ask-stop").hidden = !working;
}

async function failure(response: Response): Promise<Error> {
  const detail = await response.json().then((data) => data.detail, () => null);
  return new Error(typeof detail === "string" ? detail : `The request failed (${response.status}).`);
}

function say(text: string, done?: Edit | null): void {
  reply.hidden = false;
  $("#reply-text").textContent = text;
  const back = $<HTMLButtonElement>("#reply-undo");
  back.hidden = !done;
  back.onclick = () => {
    if (history.current !== done) return say("You made other changes after this one. Undo those first.");
    undo();
    say("Back to how it was.");
  };
}

async function ask(note: string): Promise<void> {
  endText();
  await pictures.settle();
  const parts = inOrder(editable());
  if (!parts.length || working) return;
  const started = Date.now();
  const abort = new AbortController();
  const html = serializeMarked(parts);
  working = { parts, started, abort };
  askInput.value = "";
  const names = label(parts);
  const tick = () => say(`${designer} is working on ${names}, ${Math.round((Date.now() - started) / 1000)} s`);
  tick();
  const timer = setInterval(tick, 1000);
  refresh();
  try {
    const response = await fetch(`${api}/ask`, { method: "POST", headers, signal: abort.signal, body: JSON.stringify({ html, note, parts: parts.length }) });
    if (!response.ok) throw await failure(response);
    const answer = (await response.json()) as { say: string; parts: { part: number; markup: string }[] };
    clearInterval(timer);
    working = null;
    endText();
    const before = selected;
    const kept = parts.some((p) => selected.includes(p));
    const fresh: Element[] = [];
    for (const { part, markup } of answer.parts) {
      const old = parts[part - 1];
      if (!old?.isConnected) continue;
      const drawn = parse(pictures.live(markup), isSvg(old));
      if (!drawn) continue;
      if (old.id) drawn.id = old.id;
      if (old.hasAttribute("data-name")) drawn.setAttribute("data-name", old.getAttribute("data-name")!);
      if (unfolded.has(old)) unfolded.add(drawn);
      old.replaceWith(drawn);
      fresh.push(drawn);
    }
    if (fresh.length && kept) selected = fresh;
    else selected = selected.filter((e) => e.isConnected);
    const changed = history.commit(`${designer}: ${note}`, before, selected);
    refresh();
    say(answer.say, changed ? history.current : null);
  } catch (error) {
    askInput.value ||= note;
    say(abort.signal.aborted ? "Stopped. Nothing changed." : `${(error as Error).message} Nothing changed.`);
  } finally {
    clearInterval(timer);
    working = null;
    refresh();
  }
}

/** The server already refused anything active, and this document cannot run scripts. */
function parse(markup: string, svg: boolean): Element | null {
  const inert = new DOMParser().parseFromString(svg ? `<svg xmlns="${SVG}">${markup}</svg>` : markup, "text/html");
  const root = svg ? inert.querySelector("svg") : inert.body;
  const element = root?.firstElementChild;
  if (!element || root!.childElementCount !== 1) return null;
  element.removeAttribute("data-part");
  return doc.importNode(element, true);
}

askForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const note = askInput.value.trim();
  if (note) void ask(note);
});
askInput.addEventListener("input", showAsk);
askInput.addEventListener("focus", endText);
askInput.addEventListener("keydown", (event) => {
  event.stopPropagation();
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    askForm.requestSubmit();
  } else if (event.key === "Escape") askInput.blur();
});
$("#ask-clear").addEventListener("click", () => select([]));
$("#ask-stop").addEventListener("click", () => working?.abort.abort());

/* Saving */

async function save(): Promise<void> {
  endText();
  if (saving) return;
  await pictures.settle();
  if (saving || !history.dirty) return;
  saving = true;
  history.seal();
  const edit = history.current;
  const html = serialize();
  errorBox.hidden = true;
  refresh();
  try {
    const response = await fetch(api, { method: "PUT", headers, body: JSON.stringify({ html }) });
    if (!response.ok) throw await failure(response);
    const result = (await response.json()) as { issues: string[]; png: string; pdf: string };
    history.markSaved(edit);
    $("#issues").hidden = !result.issues.length;
    $("#issues ul").replaceChildren(...result.issues.map((issue) => {
      const item = document.createElement("li");
      item.textContent = issue;
      return item;
    }));
    for (const [link, url] of [["#png-link", result.png], ["#pdf-link", result.pdf]]) $<HTMLAnchorElement>(link).href = `${url}?v=${Date.now()}`;
  } catch (error) {
    fail(`${(error as Error).message} Your changes are still here. Try to save again.`);
  } finally {
    saving = false;
    refresh();
  }
}

/* The page */

function fail(text: string): void {
  errorBox.textContent = text;
  errorBox.hidden = false;
}
errorBox.addEventListener("click", () => { errorBox.hidden = true; });

function refresh(): void {
  if (!doc) return;
  if (hovered && !hovered.isConnected) hovered = null;
  const parts = editable();
  buttons.undo.disabled = !history.canUndo && !pictures.canUndo;
  buttons.redo.disabled = !history.canRedo;
  buttons.save.disabled = saving || !history.dirty;
  buttons.save.textContent = saving ? "Saving" : "Save";
  buttons.group.disabled = !canGroup(parts);
  buttons.ungroup.disabled = !parts.some(canUngroup);
  for (const b of [buttons.forward, buttons.backward, buttons.copy, buttons.remove]) b.disabled = !parts.length;
  statusLabel.textContent = saving ? "Saving and exporting" : history.dirty ? "Not saved" : "Saved";
  listLayers();
  inspect();
  showAsk();
  draw();
}

function fit(): void {
  const room = Math.min((workspace.clientWidth - 64) / WIDTH, (workspace.clientHeight - 64) / HEIGHT);
  scale = zoom ?? Math.max(room, 0.15);
  stage.style.setProperty("--scale", String(scale));
  $("#zoom-now").textContent = `${Math.round(scale * 100)}%`;
  draw();
}

function zoomTo(next: number | null, around?: { x: number; y: number }): void {
  const r = stage.getBoundingClientRect();
  const w = workspace.getBoundingClientRect();
  const at = around ?? { x: w.left + w.width / 2, y: w.top + w.height / 2 };
  const point = { x: (at.x - r.left) / scale, y: (at.y - r.top) / scale };
  zoom = next === null ? null : Math.min(8, Math.max(0.15, next));
  fit();
  const now = stage.getBoundingClientRect();
  workspace.scrollBy(now.left + point.x * scale - at.x, now.top + point.y * scale - at.y);
}

workspace.addEventListener("wheel", (event) => {
  if (!event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  zoomTo(scale * Math.exp(-event.deltaY * 0.01), { x: event.clientX, y: event.clientY });
}, { passive: false });
workspace.addEventListener("pointerdown", (event) => {
  if (event.target === workspace) { endText(); select([]); }
});
$("#zoom-in").addEventListener("click", () => zoomTo(scale * 1.25));
$("#zoom-out").addEventListener("click", () => zoomTo(scale / 1.25));
$("#zoom-now").addEventListener("click", () => zoomTo(null));

buttons.undo.addEventListener("click", undo);
buttons.redo.addEventListener("click", redo);
buttons.save.addEventListener("click", () => void save());
buttons.group.addEventListener("click", group);
buttons.ungroup.addEventListener("click", ungroup);
buttons.forward.addEventListener("click", () => reorder(1));
buttons.backward.addEventListener("click", () => reorder(-1));
buttons.copy.addEventListener("click", duplicate);
buttons.remove.addEventListener("click", remove);

document.addEventListener("keydown", (event) => {
  if (!doc || $<HTMLDialogElement>("#library").open) return;
  if (pictures.key(event)) return event.preventDefault();
  const command = event.metaKey || event.ctrlKey;
  const key = event.key.toLowerCase();
  const field = (event.target as Element).matches("input:not([type=range], [type=color]), select, textarea") && event.target !== typing;
  const control = (event.target as Element).matches("[type=range], [type=color]");
  const act = (run: () => void) => { event.preventDefault(); run(); };
  if (command && key === "s") return act(() => void save());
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
  const button = (event.target as Element).closest("button, a, summary");
  if (key === "enter" && (!button || button.matches(".row.is-selected .name")) && selected.length === 1) {
    if (isText(selected[0])) return act(() => beginText(selected[0]));
    if (isImage(selected[0])) return act(() => void pictures.crop());
    const first = childParts(selected[0]).at(-1);
    if (first) return act(() => select([first]));
  }
  const far = event.shiftKey ? 10 : 1;
  const arrows: Record<string, [number, number]> = { arrowleft: [-far, 0], arrowright: [far, 0], arrowup: [0, -far], arrowdown: [0, far] };
  if (arrows[key] && selected.length) act(() => nudge(...arrows[key]));
});
window.addEventListener("beforeunload", (event) => { if (history?.dirty || session) event.preventDefault(); });
new ResizeObserver(fit).observe(workspace);

const pictures = new Pictures({
  doc: () => doc, headers, project, selected: () => selected, 
  editable: (element) => editable().some((part) => part.contains(element)) && !isLocked(pathTo(element, doc)),
  palette: () => colorsIn(allParts(doc).filter((e) => !childParts(e).length), doc).map((c) => c.hex.toUpperCase()),
  commit(name, into) {
    history.commit(name, selected, selected, into);
    refresh();
    return history.current;
  },
  change: (name, act) => { change(name, () => { selected = act(); }); select(selected); },
  whenIdle, endText, refresh, draw, scale: () => scale, fail, failure, drag, shape,
});

async function load(): Promise<void> {
  try {
    const response = await fetch(api);
    if (!response.ok) throw await failure(response);
    const html = pictures.live(await response.text());
    const ready = new Promise((resolve) => frame.addEventListener("load", resolve, { once: true }));
    frame.srcdoc = `<meta data-editor-ui http-equiv="Content-Security-Policy" content="${POSTER_CSP}">${html}`;
    await ready;
    const loaded = frame.contentDocument!;
    await loaded.fonts.ready;
    measureWith(loaded);
    history = new History(loaded.documentElement);
    doc = loaded;
    fit();
    refresh();
    page.dataset.ready = "";
    // The poster can be edited without this list. Only the tools for pictures need it.
    await pictures.load().then(refresh, (error: Error) => { if (doc.querySelector("[data-asset]")) fail(`The pictures did not load. ${error.message}`); });
  } catch (error) {
    statusLabel.textContent = "";
    fail(`The poster did not open. ${(error as Error).message}`);
  }
}
void load();
