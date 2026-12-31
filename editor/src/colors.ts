import { isSvg } from "./geometry";
import { isText } from "./parts";

type Property = "fill" | "stroke" | "stop-color" | "color" | "background-color";
interface Use { element: SVGElement | HTMLElement; property: Property }
export interface PosterColor { hex: string; uses: Use[] }

const DRAWN = new Set(["path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "textPath"]);

export function toHex(value: string): string | null {
  const parts = /^rgba?\(([^)]+)\)$/.exec(value)?.[1].split(/[\s,/]+/).filter(Boolean).map(Number);
  if (!parts || parts.length < 3 || parts[3] === 0) return null;
  return `#${parts.slice(0, 3).map((n) => Math.round(n).toString(16).padStart(2, "0")).join("")}`;
}

/** Every flat color inside these elements, most used first. */
export function colorsIn(roots: Element[], doc: Document): PosterColor[] {
  const view = doc.defaultView!;
  const found = new Map<string, Use[]>();
  const visited = new Set<Element>();
  /** Lines have a black fill by default. It covers no area, so nobody sees it. */
  const onlyLine = (element: Element) => {
    const style = view.getComputedStyle(element);
    return element.localName === "line"
      || (style.stroke !== "none" && style.fill === "rgb(0, 0, 0)" && !element.closest("[fill], [style*='fill:']"));
  };
  const add = (element: Element, property: Property) => {
    const hex = toHex(view.getComputedStyle(element).getPropertyValue(property));
    if (!hex) return;
    const uses = found.get(hex) ?? [];
    uses.push({ element: element as SVGElement, property });
    found.set(hex, uses);
  };
  const visit = (element: Element) => {
    if (visited.has(element) || /^(defs|symbol|mask|clipPath|style|title|desc)$/.test(element.localName)) return;
    visited.add(element);
    if (element.localName === "stop") add(element, "stop-color");
    else if (!isSvg(element)) {
      add(element, "background-color");
      if (isText(element)) add(element, "color");
    } else if (DRAWN.has(element.localName)) {
      // A text whose words all sit in spans has no color of its own to show.
      const own = !/^t/.test(element.localName) || [...element.childNodes].some((n) => n.nodeType === 3 && (n as Text).data.trim());
      if (own) {
        if (!onlyLine(element)) add(element, "fill");
        add(element, "stroke");
      }
    } else if (element.localName === "use") {
      visitCopy(element);
      return;
    }
    for (const property of ["fill", "stroke"]) {
      const paint = /url\("?#([^")]+)"?\)/.exec(view.getComputedStyle(element).getPropertyValue(property));
      const gradient = paint && doc.getElementById(paint[1]);
      if (gradient) visit(gradient);
    }
    for (const child of element.children) visit(child);
  };
  /** A copy shows the original's own colors, and lends its colors to shapes that have none. */
  const visitCopy = (copy: Element) => {
    const source = doc.querySelector((copy.getAttribute("href") ?? copy.getAttribute("xlink:href")) || "none");
    if (!source) return;
    const lent = new Set<Property>();
    for (const shape of [source, ...source.querySelectorAll("*")]) {
      if (shape.localName === "use") visitCopy(shape);
      if (!DRAWN.has(shape.localName)) continue;
      for (const property of ["fill", "stroke"] as const) {
        const given = shape.closest(`[${property}]`);
        if (given?.getAttribute(property) === "currentColor" && source.contains(given)) {
          lent.add("color");
          continue;
        }
        if (property === "fill" && onlyLine(shape)) continue;
        const value = view.getComputedStyle(shape).getPropertyValue(property);
        const owns = value !== view.getComputedStyle(source.parentElement!).getPropertyValue(property)
          || (shape.closest(`[${property}], [style*="${property}:"]`) && source.contains(shape.closest(`[${property}], [style*="${property}:"]`)));
        if (!owns) lent.add(property);
        else if (!shown.get(shape)?.has(property)) {
          shown.set(shape, (shown.get(shape) ?? new Set()).add(property));
          add(shape, property);
        }
      }
    }
    for (const property of lent) add(copy, property);
  };
  const shown = new Map<Element, Set<Property>>();
  roots.forEach(visit);
  return [...found].map(([hex, uses]) => ({ hex, uses })).sort((a, b) => b.uses.length - a.uses.length);
}

export function recolor(color: PosterColor, hex: string): void {
  for (const { element, property } of color.uses) element.style.setProperty(property, hex);
}
