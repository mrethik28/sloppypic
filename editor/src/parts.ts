import { boxOf, coversPoster, isHtmlGroup, isImage, isSvg, isSvgText } from "./geometry";

/** Elements that define things but draw nothing themselves. */
const UNSEEN = new Set([
  "defs", "style", "title", "desc", "metadata", "symbol", "clippath", "mask", "pattern",
  "lineargradient", "radialgradient", "filter", "marker", "script", "link", "meta", "br",
]);
const SHAPES: Record<string, string> = {
  g: "Group", rect: "Rectangle", circle: "Circle", ellipse: "Ellipse", line: "Line", polyline: "Line",
  polygon: "Shape", path: "Shape", use: "Copy", svg: "Drawing",
};

/** What the client calls each picture, by asset id. */
export const assetNames = new Map<string, string>();

const seen = (element: Element) => !UNSEEN.has(element.localName.toLowerCase());
const isCanvas = (element: Element) => element.localName === "svg" && element.parentElement?.localName === "body";

export const isText = (element: Element): boolean =>
  isSvgText(element) ||
  (!isSvg(element) && [...element.childNodes].some((n) => n.nodeType === 3 && (n as Text).data.trim() !== ""));

/** The parts at the top of the layer list, from back to front. */
export function rootParts(doc: Document): Element[] {
  return [...doc.body.children].filter(seen).flatMap((e) => (isCanvas(e) ? [...e.children].filter(seen) : [e]));
}

export function childParts(element: Element): Element[] {
  return isText(element) || element.localName === "use" ? [] : [...element.children].filter(seen);
}

export function allParts(doc: Document): Element[] {
  const walk = (e: Element): Element[] => [e, ...childParts(e).flatMap(walk)];
  return rootParts(doc).flatMap(walk);
}

const readable = (id: string) => {
  const words = id.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[-_]+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

export function nameOf(element: Element): string {
  const given = element.getAttribute("data-name");
  if (given) return given;
  if (isImage(element)) return assetNames.get(element.getAttribute("data-asset")!) ?? "Picture";
  if (isText(element)) return element.textContent!.replace(/\s+/g, " ").trim() || "Empty text";
  if (element.id) return readable(element.id);
  if (element.localName === "use") {
    const link = element.getAttribute("href") ?? element.getAttribute("xlink:href") ?? "";
    return link.length > 1 ? `${readable(link.slice(1))} copy` : "Copy";
  }
  return isHtmlGroup(element) ? "Group" : SHAPES[element.localName] ?? "Part";
}

/** From the top part down to `element`, or an empty list if it is not a part. */
export function pathTo(element: Element, doc: Document): Element[] {
  const roots = new Set(rootParts(doc));
  const path: Element[] = [];
  for (let e: Element | null = element; e; e = e.parentElement) {
    path.unshift(e);
    if (roots.has(e)) {
      const text = path.findIndex(isText); // spans inside a text are not parts
      return text < 0 ? path : path.slice(0, text + 1);
    }
  }
  return [];
}

export const isLocked = (path: Element[]) => path.some((e) => e.hasAttribute("data-locked"));

/** The path to whatever is drawn at this point, ignoring locked parts and backgrounds. */
export function pathAt(doc: Document, x: number, y: number): Element[] {
  for (const found of doc.elementsFromPoint(x, y)) {
    const path = pathTo(found, doc);
    if (!path.length || isLocked(path)) continue;
    const box = boxOf(path.at(-1)!);
    if (box && !coversPoster(box)) return path;
  }
  return [];
}

/** A picture that fills the poster. A click finds it when nothing else is there. */
export function backdropAt(doc: Document, x: number, y: number): Element | null {
  return doc.elementsFromPoint(x, y).find((e) => isImage(e) && !isLocked(pathTo(e, doc))) ?? null;
}

/** What a click selects: a part of the open group, or else the largest part that is no background. */
export function pick(path: Element[], open: Element | null): Element | null {
  const inside = open ? path.indexOf(open) : -1;
  if (inside >= 0 && path[inside + 1]) return path[inside + 1];
  return path.find((e) => { const box = boxOf(e); return box && !coversPoster(box); }) ?? null;
}
