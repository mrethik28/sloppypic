/**
 * Typing on the poster. The browser cannot edit SVG text, so a hidden textarea takes the keys and
 * each change goes into the same text nodes. Words therefore keep their own size, font and color.
 */
import { type Point, isSvg, isSvgText, matrixOf, toCanvas } from "./geometry";

interface Glyph { start: Point; end: Point; up: Point }
const XML = "http://www.w3.org/XML/1998/namespace";
const SVG = "http://www.w3.org/2000/svg";

export class TextSession {
  /** Whether the person changed anything. Opening a text must leave the file alone. */
  touched = false;
  private value: string;
  private readonly stretched: { element: SVGTextContentElement; ratio: number }[] = [];
  private readonly keptSpaces: boolean;

  constructor(readonly element: Element, private readonly input: HTMLTextAreaElement, private readonly changed: () => void) {
    this.keptSpaces = element.getAttributeNS(XML, "space") === "preserve";
    // Measure stretched text before anything moves. New words get the same stretch.
    for (const e of [element, ...element.querySelectorAll("[textLength]")]) {
      if (!isSvg(e) || !e.hasAttribute("textLength")) continue;
      const text = e as unknown as SVGTextContentElement;
      const wanted = text.textLength.baseVal.value;
      const natural = this.natural(text);
      if (natural) this.stretched.push({ element: text, ratio: wanted / natural });
    }
    this.collapseSpaces();
    // A space at the end must show while typing. SVG would drop it.
    if (isSvg(element)) element.setAttributeNS(XML, "xml:space", "preserve");
    else (element as HTMLElement).style.whiteSpace = "pre-wrap";
    this.value = this.runs().map((run) => run.data).join("");
    input.value = this.value;
    input.addEventListener("input", this.onInput);
  }

  private natural(text: SVGTextContentElement): number {
    const value = text.getAttribute("textLength")!;
    text.removeAttribute("textLength");
    const length = text.getComputedTextLength();
    text.setAttribute("textLength", value);
    return length;
  }

  private runs(): Text[] {
    const walker = this.element.ownerDocument.createTreeWalker(this.element, NodeFilter.SHOW_TEXT);
    const runs: Text[] = [];
    while (walker.nextNode()) {
      if ((walker.currentNode.parentElement as Element).localName !== "title") runs.push(walker.currentNode as Text);
    }
    if (!runs.length) runs.push(this.element.appendChild(this.element.ownerDocument.createTextNode("")));
    return runs;
  }

  /** Line breaks in the file are not part of the text, so remove them as the browser does. */
  private collapseSpaces(): void {
    if (this.keptSpaces) return;
    let afterSpace = true;
    const runs = this.runs();
    for (const run of runs) {
      let text = run.data.replace(/\s+/g, " ");
      if (afterSpace) text = text.replace(/^ /, "");
      if (text) afterSpace = text.endsWith(" ");
      if (text !== run.data) run.data = text;
    }
    for (const run of runs.reverse()) {
      if (!run.data) continue;
      if (run.data.endsWith(" ")) run.data = run.data.slice(0, -1);
      if (run.data) break;
    }
  }

  private readonly onInput = (): void => {
    const next = this.input.value.replace(/[\r\n]+/g, " ");
    if (next !== this.input.value) {
      const at = this.input.selectionStart;
      this.input.value = next;
      this.input.setSelectionRange(at, at);
    }
    const old = this.value;
    // The caret tells where the change ended. Comparing alone cannot place a doubled letter.
    const limit = Math.min(old.length, next.length - this.input.selectionStart);
    let tail = 0;
    while (tail < limit && old[old.length - 1 - tail] === next[next.length - 1 - tail]) tail += 1;
    let head = 0;
    while (head < Math.min(old.length, next.length) - tail && old[head] === next[head]) head += 1;
    this.replace(head, old.length - tail, next.slice(head, next.length - tail));
    this.value = next;
    this.touched = true;
    this.changed();
  };

  private replace(from: number, to: number, text: string): void {
    let offset = 0;
    let placed = false;
    for (const run of this.runs()) {
      const start = offset;
      const end = (offset += run.data.length);
      const a = Math.max(from, start) - start;
      const b = Math.min(to, end) - start;
      // New letters look like the ones they replace, or like the letter before them.
      const here: boolean = !placed && (to > from ? b > a : from <= end);
      if (b > a || here) {
        run.data = run.data.slice(0, a) + (here ? text : "") + run.data.slice(Math.max(a, b));
        placed ||= here;
      }
    }
    for (const { element, ratio } of this.stretched) {
      const length = this.natural(element) * ratio;
      if (length) element.setAttribute("textLength", String(Number(length.toFixed(1))));
    }
  }

  /** Style the selected letters, or the whole text when nothing or everything is selected. */
  style(styles: Record<string, string>): void {
    const [from, to] = [this.input.selectionStart, this.input.selectionEnd];
    if (from === to || (from === 0 && to === this.value.length)) {
      styleText(this.element, styles);
    } else {
      let offset = 0;
      for (const run of this.runs()) {
        const start = offset;
        const end = (offset += run.data.length);
        const a = Math.max(from, start) - start;
        const b = Math.min(to, end) - start;
        if (b <= a) continue;
        let part = run;
        if (b < run.data.length) run.splitText(b);
        if (a > 0) part = run.splitText(a);
        let span = part.parentElement as HTMLElement;
        if (span === this.element || span.childNodes.length > 1) {
          const doc = this.element.ownerDocument;
          span = (isSvg(this.element) ? doc.createElementNS(SVG, "tspan") : doc.createElement("span")) as HTMLElement;
          part.replaceWith(span);
          span.append(part);
        }
        for (const [name, value] of Object.entries(styles)) span.style.setProperty(name, value);
      }
    }
    this.replace(0, 0, "");
    this.touched = true;
    this.changed();
  }

  /** The element whose style applies at the caret. */
  styledElement(): Element {
    const at = this.input.selectionStart + (this.input.selectionStart < this.input.selectionEnd ? 1 : 0);
    let offset = 0;
    for (const run of this.runs()) {
      offset += run.data.length;
      if (at <= offset) return run.parentElement!;
    }
    return this.element;
  }

  private glyphs(): Glyph[] {
    const doc = this.element.ownerDocument;
    const view = doc.defaultView!;
    const glyphs: Glyph[] = [];
    if (isSvgText(this.element)) {
      const text = this.element;
      const matrix = matrixOf(text);
      const count = text.getNumberOfChars();
      let index = 0;
      for (const run of this.runs()) {
        const size = parseFloat(view.getComputedStyle(run.parentElement!).fontSize);
        for (let i = 0; i < run.data.length && index < count; i += 1, index += 1) {
          const s = text.getStartPositionOfChar(index);
          const e = text.getEndPositionOfChar(index);
          const turn = (text.getRotationOfChar(index) * Math.PI) / 180;
          const top = toCanvas(matrix, s.x + Math.sin(turn) * size * 0.8, s.y - Math.cos(turn) * size * 0.8);
          const low = { x: -Math.sin(turn) * size * 0.2, y: Math.cos(turn) * size * 0.2 };
          const start = toCanvas(matrix, s.x + low.x, s.y + low.y);
          glyphs.push({ start, end: toCanvas(matrix, e.x + low.x, e.y + low.y), up: { x: top.x - start.x, y: top.y - start.y } });
        }
      }
      return glyphs;
    }
    const range = doc.createRange();
    for (const run of this.runs()) {
      for (let i = 0; i < run.data.length; i += 1) {
        range.setStart(run, i);
        range.setEnd(run, i + 1);
        const r = range.getBoundingClientRect();
        glyphs.push({ start: { x: r.left, y: r.bottom }, end: { x: r.right, y: r.bottom }, up: { x: 0, y: -r.height } });
      }
    }
    return glyphs;
  }

  /** The caret as a line, and the selected letters as shapes, in canvas pixels. */
  marks(): { caret: [Point, Point] | null; letters: Point[][] } {
    const glyphs = this.glyphs();
    const { selectionStart: from, selectionEnd: to } = this.input;
    const raise = (p: Point, up: Point) => ({ x: p.x + up.x, y: p.y + up.y });
    if (from !== to) {
      return {
        caret: null,
        letters: glyphs.slice(from, to).map((g) => [g.start, g.end, raise(g.end, g.up), raise(g.start, g.up)]),
      };
    }
    const glyph = glyphs[Math.max(0, from - 1)];
    if (!glyph) {
      const box = this.element.getBoundingClientRect();
      const x = Number(this.element.getAttribute("x") ?? box.left);
      const y = Number(this.element.getAttribute("y") ?? box.bottom);
      const size = parseFloat(this.element.ownerDocument.defaultView!.getComputedStyle(this.element).fontSize);
      if (!isSvg(this.element)) return { caret: [{ x, y }, { x, y: y - size }], letters: [] };
      const matrix = matrixOf(this.element);
      return { caret: [toCanvas(matrix, x, y + size * 0.2), toCanvas(matrix, x, y - size * 0.8)], letters: [] };
    }
    const at = from === 0 ? glyph.start : glyph.end;
    return { caret: [at, raise(at, glyph.up)], letters: [] };
  }

  /** The place between two letters that is closest to a point. */
  indexAt(point: Point): number {
    let best = this.value.length;
    let distance = Infinity;
    this.glyphs().forEach((g, i) => {
      for (const [edge, index] of [[g.start, i], [g.end, i + 1]] as const) {
        const d = Math.hypot(edge.x + g.up.x / 2 - point.x, edge.y + g.up.y / 2 - point.y);
        if (d < distance) [distance, best] = [d, index];
      }
    });
    return best;
  }

  /** The word around an index, for a double click. */
  wordAt(index: number): [number, number] {
    const before = /\S*$/.exec(this.value.slice(0, index))![0].length;
    const after = /^\S*/.exec(this.value.slice(index))![0].length;
    return [index - before, index + after];
  }

  end(): void {
    this.input.removeEventListener("input", this.onInput);
    this.collapseSpaces();
    if (isSvg(this.element)) {
      if (!this.keptSpaces) this.element.removeAttributeNS(XML, "space");
    } else (this.element as HTMLElement).style.removeProperty("white-space");
    for (const span of [...this.element.querySelectorAll("tspan, span")].reverse()) {
      if (!span.textContent) span.remove();
    }
    if (this.element.getAttribute("style") === "") this.element.removeAttribute("style");
    if (!this.element.textContent!.trim()) this.element.remove();
  }
}

/** Style a whole text. Styles of single words would hide the change, so clear them. */
export function styleText(element: Element, styles: Record<string, string>): void {
  for (const [name, value] of Object.entries(styles)) {
    for (const span of element.querySelectorAll<HTMLElement>("*")) {
      span.style.removeProperty(name);
      span.removeAttribute(name);
      if (span.getAttribute("style") === "") span.removeAttribute("style");
    }
    (element as HTMLElement).style.setProperty(name, value);
  }
}
