/** Positions and transforms. "Canvas" means poster pixels, from 0,0 to 1080,1350. */
export const WIDTH = 1080;
export const HEIGHT = 1350;

export interface Box { left: number; top: number; right: number; bottom: number }
export interface Point { x: number; y: number }

export const isSvg = (node: Node): node is SVGGraphicsElement =>
  (node as Element).namespaceURI === "http://www.w3.org/2000/svg";
export const isSvgText = (element: Element): element is SVGTextElement =>
  isSvg(element) && element.localName === "text";

const round = (value: number, digits = 3) => Number(value.toFixed(digits));

export function matrixOf(element: SVGGraphicsElement): DOMMatrix {
  const m = element.getScreenCTM();
  return m ? new DOMMatrix([m.a, m.b, m.c, m.d, m.e, m.f]) : new DOMMatrix();
}

/** From the space in which the element's own transform applies, to the canvas. */
function parentMatrix(element: Element): DOMMatrix {
  const parent = element.parentNode;
  return parent && isSvg(parent) ? matrixOf(parent) : new DOMMatrix();
}

export function toCanvas(matrix: DOMMatrix, x: number, y: number): Point {
  const p = matrix.transformPoint({ x, y });
  return { x: p.x, y: p.y };
}

const NUMBER = "(-?[\\d.]+(?:e-?\\d+)?)";
const LEADING_TRANSLATE = new RegExp(`^translate\\(\\s*${NUMBER}(?:[\\s,]+${NUMBER})?\\s*\\)\\s*`);

/** Put `matrix` before an existing transform, and keep the result readable. */
export function prepend(matrix: DOMMatrix, existing: string): string {
  let { a, b, c, d, e, f } = matrix;
  let rest = existing.trim();
  const close = (x: number, y: number) => Math.abs(x - y) < 1e-6;
  if (close(a, 1) && close(b, 0) && close(c, 0) && close(d, 1)) {
    const first = LEADING_TRANSLATE.exec(rest);
    if (first) {
      e += Number(first[1]);
      f += Number(first[2] ?? 0);
      rest = rest.slice(first[0].length);
    }
    const move = close(e, 0) && close(f, 0) ? "" : `translate(${round(e)} ${round(f)})`;
    return [move, rest].filter(Boolean).join(" ");
  }
  const old = /^matrix\(([^)]*)\)\s*/.exec(rest);
  if (old) {
    const m = matrix.multiply(new DOMMatrix(old[1].trim().split(/[\s,]+/).map(Number)));
    ({ a, b, c, d, e, f } = m);
    rest = rest.slice(old[0].length);
  }
  const values = [a, b, c, d].map((v) => round(v, 6)).concat(round(e), round(f));
  return [`matrix(${values.join(" ")})`, rest].filter(Boolean).join(" ");
}

function setTransform(element: Element, value: string): void {
  if (value) element.setAttribute("transform", value);
  else element.removeAttribute("transform");
}

/** The state of an element when a drag starts. Each move is measured from here. */
export interface Grip { element: Element; parent: DOMMatrix; transform: string; translate: Point }

export function grip(element: Element): Grip {
  const parent = parentMatrix(element);
  if (isSvg(element) && (element as SVGElement).style.transform) {
    // A CSS transform hides the attribute, so turn it into an attribute first.
    const own = parent.inverse().multiply(matrixOf(element));
    (element as SVGElement).style.removeProperty("transform");
    (element as SVGElement).style.removeProperty("transform-origin");
    element.setAttribute("transform", prepend(own, ""));
  }
  const [x = 0, y = 0] = isSvg(element)
    ? []
    : ((element as HTMLElement).style.translate.match(/-?[\d.]+/g) ?? []).map(Number);
  return { element, parent, transform: element.getAttribute("transform") ?? "", translate: { x, y } };
}

export function moveFrom({ element, parent, transform, translate }: Grip, dx: number, dy: number): void {
  if (!isSvg(element)) {
    (element as HTMLElement).style.translate = `${round(translate.x + dx)}px ${round(translate.y + dy)}px`;
    return;
  }
  // The same distance on the canvas is a different one inside a scaled or rotated group.
  const back = parent.inverse();
  const x = back.a * dx + back.c * dy;
  const y = back.b * dx + back.d * dy;
  setTransform(element, prepend(new DOMMatrix([1, 0, 0, 1, x, y]), transform));
}

export function scaleFrom({ element, parent, transform }: Grip, anchor: Point, sx: number, sy: number): void {
  const onCanvas = new DOMMatrix()
    .translate(anchor.x, anchor.y)
    .scale(sx, sy)
    .translate(-anchor.x, -anchor.y);
  setTransform(element, prepend(parent.inverse().multiply(onCanvas).multiply(parent), transform));
}

/** Styles an element takes from its parents, and would lose in another group. */
const INHERITED = [
  "color", "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-linecap",
  "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "stroke-opacity",
  "font-family", "font-size", "font-weight", "font-style", "letter-spacing", "word-spacing",
  "text-anchor", "text-transform", "dominant-baseline", "visibility", "paint-order", "shape-rendering",
  "text-rendering", "clip-rule", "font-stretch", "font-feature-settings", "font-variation-settings",
];

/** Move elements to another place in the tree without changing how they look. */
export function reparent(elements: Element[], parent: Element, next: Node | null): void {
  const view = parent.ownerDocument.defaultView!;
  const read = (e: Element) => {
    const style = view.getComputedStyle(e);
    return INHERITED.map((name) => style.getPropertyValue(name));
  };
  const target = isSvg(parent) ? matrixOf(parent) : new DOMMatrix();
  for (const element of elements) {
    const all = [element, ...element.querySelectorAll("*")] as (SVGElement | HTMLElement)[];
    const looks = all.map(read);
    if (isSvg(element) && element.parentNode !== parent) {
      const { transform, parent: old } = grip(element);
      setTransform(element, prepend(target.inverse().multiply(old), transform));
    }
    parent.insertBefore(element, next);
    // Parents come first, so children that inherit a repaired style need nothing.
    all.forEach((e, i) => {
      const now = read(e);
      INHERITED.forEach((name, k) => {
        if (now[k] !== looks[i][k]) e.style.setProperty(name, looks[i][k]);
      });
    });
  }
}

export function union(boxes: Box[]): Box | null {
  if (!boxes.length) return null;
  return {
    left: Math.min(...boxes.map((b) => b.left)),
    top: Math.min(...boxes.map((b) => b.top)),
    right: Math.max(...boxes.map((b) => b.right)),
    bottom: Math.max(...boxes.map((b) => b.bottom)),
  };
}

let pen: CanvasRenderingContext2D | null = null;
/** Measuring needs a canvas in the poster, because only the poster has its fonts. */
export function measureWith(doc: Document): void {
  pen = doc.createElement("canvas").getContext("2d");
}

/** Line boxes are taller than the letters. Align to the letters people see. */
function letterBox(text: SVGTextElement): Box | null {
  const count = text.getNumberOfChars();
  if (!pen || !count || !text.textContent?.trim()) return null;
  const view = text.ownerDocument.defaultView!;
  const matrix = matrixOf(text);
  if (Math.abs(matrix.b) > 1e-6 || Math.abs(matrix.c) > 1e-6) return null;
  const walker = text.ownerDocument.createTreeWalker(text, NodeFilter.SHOW_TEXT);
  const baseline = text.getStartPositionOfChar(0).y;
  if (Math.abs(text.getEndPositionOfChar(count - 1).y - baseline) > 0.5 || text.getRotationOfChar(0)) return null;
  let up = -Infinity;
  let down = -Infinity;
  while (walker.nextNode()) {
    const run = walker.currentNode as Text;
    if (!run.data.trim()) continue;
    const style = view.getComputedStyle(run.parentElement!);
    pen.font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const shown = style.textTransform === "uppercase" ? run.data.toUpperCase() : run.data;
    const size = pen.measureText(shown.trim());
    up = Math.max(up, size.actualBoundingBoxAscent);
    down = Math.max(down, size.actualBoundingBoxDescent);
  }
  const box = text.getBBox();
  const a = toCanvas(matrix, box.x, baseline - up);
  const b = toCanvas(matrix, box.x + box.width, baseline + down);
  return union([{ left: a.x, top: a.y, right: b.x, bottom: b.y }, { left: b.x, top: b.y, right: a.x, bottom: a.y }]);
}

/** The browser boxes the box of a turned shape, which is far too big. Follow its outline instead. */
function turnedBox(shape: SVGGeometryElement): Box | null {
  const matrix = matrixOf(shape);
  if (Math.abs(matrix.b * matrix.a) < 1e-6 && Math.abs(matrix.c * matrix.d) < 1e-6) return null;
  const length = shape.getTotalLength();
  if (!length) return null;
  const style = shape.ownerDocument.defaultView!.getComputedStyle(shape);
  const line = style.stroke === "none" ? 0 : (parseFloat(style.strokeWidth) / 2) * Math.sqrt(Math.abs(matrix.a * matrix.d - matrix.b * matrix.c));
  const points = Array.from({ length: 65 }, (_, i) => {
    const p = shape.getPointAtLength((length * i) / 64);
    return toCanvas(matrix, p.x, p.y);
  });
  return union(points.map((p) => ({ left: p.x - line, top: p.y - line, right: p.x + line, bottom: p.y + line })));
}

export function boxOf(element: Element): Box | null {
  if (isSvgText(element)) {
    const letters = letterBox(element);
    if (letters) return letters;
  } else if (isSvg(element) && element.localName === "g") {
    return union([...element.children].map(boxOf).filter((b) => b !== null));
  } else if ("getTotalLength" in element) {
    const turned = turnedBox(element as SVGGeometryElement);
    if (turned) return turned;
  }
  const r = element.getBoundingClientRect();
  if (!r.width && !r.height) return null;
  return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
}

/** A background covers the poster. Selecting it by accident would be a nuisance. */
export function coversPoster(box: Box): boolean {
  const width = Math.min(box.right, WIDTH) - Math.max(box.left, 0);
  const height = Math.min(box.bottom, HEIGHT) - Math.max(box.top, 0);
  return width > 0 && height > 0 && width * height > 0.95 * WIDTH * HEIGHT;
}
