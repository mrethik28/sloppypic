/**
 * The tools for one picture. Changes to its pixels go to the server as a new edit, and the picture
 * on the poster stays until the new file has loaded. Changes to its place are plain CSS or SVG.
 */
import { Brush } from "./brush";
import { type Gesture, button, colorRow, make, slider } from "./controls";
import {
  type Adjustment, type Card, type Edit, type Effect, type Side, type View, cover, cropFor, editOf, follow, orientation,
  pull, reshape, sameEdit, setShown, sizeOf, viewOf, wholeOf,
} from "./edits";
import { SIDE, luminance, preview, rgb, sample } from "./effects";
import {
  type Picture, type Point, type Rect, HEIGHT, WIDTH, angleOf, boxOf, cornersOf, coversPoster, frameOf, grip, isImage,
  isSvg, matrixOf, middleOf, setFrame, toCanvas, turnFrom,
} from "./geometry";
import type { Edit as Step } from "./history";
import { assetNames, nameOf } from "./parts";

export interface Host {
  doc(): Document;
  headers: Record<string, string>;
  project: string;
  selected(): Element[];
  editable(element: Element): boolean;
  palette(): string[];
  /** Records what changed as one step. With `into`, it joins that step if nothing came after it. */
  commit(label: string, into: Step | null): Step | null;
  change(label: string, act: () => Element[]): void;
  /** Runs now, or when the person has let go of what they are dragging or typing. */
  whenIdle(act: () => void): void;
  endText(): void;
  refresh(): void;
  draw(): void;
  scale(): number;
  fail(text: string): void;
  failure(response: Response): Promise<Error>;
  drag(event: PointerEvent, move: (p: Point) => void, finish: (moved: boolean) => void): void;
  shape(tag: string, attributes: Record<string, string | number>): SVGElement;
}

interface Rendered { src: string; url: string; width: number; height: number; edit: Edit }
interface Job {
  asset: string; label: string; next: Edit; gesture: Gesture;
  shown: Rect | null; // the place of the new picture, if the edit alone doesn't tell
  also: (() => void) | null;
  abort: AbortController; go: () => void; done: Promise<void>;
}
type Mode =
  | { kind: "crop"; element: Picture; view: View; whole: Rect; shown: Rect; ratio: number | null; close(): void }
  | { kind: "brush"; element: Picture; brush: Brush; toOriginal: DOMMatrix; toPoster: number; at: Point | null; close(): void };

const $ = <T extends Element = HTMLElement>(selector: string) => document.querySelector(selector) as T;
const SVG = "http://www.w3.org/2000/svg";
const XLINK = "http://www.w3.org/1999/xlink";
/** These change the size of the file, so the picture needs a new rectangle. */
const RESHAPING = ["crop", "turn", "flip", "outline"] as const;
const ADJUSTMENTS: [Adjustment, string, number][] = [
  ["brightness", "Brightness", -100], ["contrast", "Contrast", -100], ["saturation", "Color", -100],
  ["warmth", "Warmth", -100], ["sharpness", "Sharpness", -100], ["blur", "Blur", 0],
];
/** The colors the server uses when an edit names none. */
const PLAIN_COLORS: Partial<Record<Effect, string[]>> = { duotone: ["#1B1F3B", "#F6EBD9"], halftone: ["#111111"], stamp: ["#111111"] };
/** What each effect is called, what its slider does, and where that slider starts on the server. */
const EFFECTS: [Effect | null, string, string, number][] = [
  [null, "None", "", 0], ["gray", "Gray", "", 0], ["duotone", "Two colors", "", 0], ["halftone", "Dots", "Dot size", 30],
  ["posterize", "Few colors", "Steps", 30], ["stamp", "Stamp", "Ink", 50], ["grain", "Grain", "Strength", 30],
];
const RATIOS: [string, number | "free" | "original"][] = [["Free", "free"], ["Original", "original"], ["1:1", 1], ["4:5", 4 / 5], ["16:9", 16 / 9]];
type Shape = "none" | "rounded" | "circle" | "oval" | "arch" | "other";
const SHAPES: [Shape, string, string][] = [
  ["none", "Plain", "none"], ["rounded", "Rounded", "inset(0 round 48px)"], ["circle", "Circle", "circle(closest-side)"],
  ["oval", "Oval", "ellipse(50% 50%)"], ["arch", "Arch", "inset(0 round 9999px 9999px 0 0)"],
];

const styleOf = (element: Element) => element.ownerDocument.defaultView!.getComputedStyle(element);

function shapeOf(element: Picture): { kind: Shape; radius: number } {
  const style = styleOf(element);
  const clip = style.clipPath;
  const radius = parseFloat(/round (-?[\d.]+)px/.exec(clip)?.[1] ?? "0");
  if (clip === "none") {
    const corner = parseFloat(style.borderRadius) || 0;
    return corner ? { kind: "rounded", radius: corner } : { kind: "none", radius: 0 };
  }
  if (clip.startsWith("circle(")) return { kind: "circle", radius: 0 };
  if (clip.startsWith("ellipse(")) return { kind: "oval", radius: 0 };
  if (/^inset\(0(px)? round/.test(clip)) return radius > 9000 ? { kind: "arch", radius: 0 } : { kind: "rounded", radius };
  return { kind: "other", radius: 0 };
}

function setShape(element: Picture, clip: string): void {
  element.style.removeProperty("clip-path");
  // A shape from the designer's style sheet or attribute must give way too.
  if (clip !== "none" || styleOf(element).clipPath !== "none") element.style.clipPath = clip;
  if (!isSvg(element) && parseFloat(styleOf(element).borderRadius)) (element as HTMLElement).style.borderRadius = "0";
}

const picture = (url: string, doc: Document = document): Promise<HTMLImageElement> => {
  const image = doc.createElement("img");
  image.src = url;
  return image.decode().then(() => image, () => { throw new Error("The picture did not load."); });
};

export class Pictures {
  mode: Mode | null = null;
  readonly cards = new Map<string, Card>();
  private readonly jobs = new Map<Element, Job>();
  private closing: Promise<void> = Promise.resolve();
  private readonly files: string;
  private readonly panel = this.build();
  private pick: (card: Card) => void = () => {};
  private sampled = "";

  constructor(private readonly host: Host) {
    this.files = `${host.project}/files/assets/`;
    this.listen();
  }

  /* Files. A saved poster holds ../assets/…, which this page cannot load. */

  live(html: string): string { return this.relink(html, "../assets/", this.files); }
  canonical(html: string): string { return this.relink(html, this.files, "../assets/"); }

  /** Works on text, because a picture element would start to load any address it is given. */
  private relink(html: string, from: string, to: string): string {
    return html.replace(/<(?:img|image)\b(?:[^>"']|"[^"]*"|'[^']*')*>/gi, (tag) =>
      tag.replace(/(\s(?:src|href|xlink:href)\s*=\s*["'])([^"']*)/gi, (all, name: string, link: string) => (link.startsWith(from) ? name + to + link.slice(from.length) : all)));
  }

  async load(): Promise<void> {
    const response = await fetch(`${this.host.project}/assets`);
    if (!response.ok) throw await this.host.failure(response);
    for (const card of ((await response.json()) as { assets: Card[] }).assets) this.know(card);
  }

  private know(card: Card): void {
    this.cards.set(card.id, card);
    assetNames.set(card.id, card.subject || card.name.replace(/\.\w{2,4}$/, "") || "Picture");
  }

  private async render(asset: string, edit: Edit, signal?: AbortSignal): Promise<Rendered> {
    const response = await fetch(`${this.host.project}/assets/${asset}/render`, { method: "POST", headers: this.host.headers, signal, body: JSON.stringify({ edit }) });
    if (!response.ok) throw await this.host.failure(response);
    return response.json();
  }

  /** Slow work shows what it is and how long it takes. Quick work shows nothing. */
  private busy(text: string): () => void {
    const label = $("#busy");
    const started = Date.now();
    const mine = String(started);
    const timer = setInterval(() => {
      const seconds = Math.round((Date.now() - started) / 1000);
      label.hidden = false;
      label.dataset.of = mine;
      label.textContent = seconds > 1 ? `${text}, ${seconds} s` : text;
    }, 500);
    return () => {
      clearInterval(timer);
      if (label.dataset.of === mine) label.hidden = true;
    };
  }

  /* Edits */

  private cardOf(element: Element): Card | undefined { return this.cards.get(element.getAttribute("data-asset") ?? ""); }
  private current(): Picture | null {
    const [element, more] = this.host.selected();
    if (!element || more) return null;
    if (isImage(element)) return element;
    // A click picks the whole group. If one picture is all the group shows, people mean that picture.
    const inside = [...element.querySelectorAll("[data-asset]")].filter(isImage);
    return inside.length === 1 && !element.querySelector("text") ? inside[0] : null;
  }
  /** The edit people asked for last, even if its picture is not here yet. */
  private wanted(element: Element): Edit { return this.jobs.get(element)?.next ?? editOf(element); }

  private request(element: Picture, label: string, edit: (now: Edit) => Edit, more: { wait?: number; gesture?: Gesture; shown?: Rect; asset?: string; also?: () => void } = {}): Promise<void> {
    const card = this.cardOf(element);
    if (!card) return Promise.resolve();
    const old = this.jobs.get(element);
    old?.abort.abort();
    old?.go();
    const own = editOf(element);
    let next = edit(this.wanted(element));
    if (!more.asset && !more.shown && !old?.shown && RESHAPING.some((key) => JSON.stringify(own[key]) !== JSON.stringify(next[key]))) {
      const seen = viewOf(element, card)?.edit.crop;
      if (seen && JSON.stringify(next.crop) === JSON.stringify(own.crop) && !("crop" in next && next.crop === undefined)) next = { ...next, crop: seen };
    }
    const job: Job = {
      asset: more.asset ?? old?.asset ?? card.id, label, next, gesture: more.gesture ?? { step: null },
      shown: more.shown ?? old?.shown ?? null, also: more.also ?? old?.also ?? null,
      abort: new AbortController(), go: () => {}, done: Promise.resolve(),
    };
    const start = new Promise<void>((resolve) => { job.go = resolve; if (more.wait) setTimeout(resolve, more.wait); else resolve(); });
    this.jobs.set(element, job);
    job.done = this.run(element, job, start);
    this.sync();
    return job.done;
  }

  private async run(element: Picture, job: Job, start: Promise<void>): Promise<void> {
    await start;
    const { signal } = job.abort;
    if (signal.aborted) return;
    const fresh = job.next.cutout && !editOf(element).cutout;
    const stop = this.busy(fresh ? "Removing the background" : "Changing the picture");
    $("#error").hidden = true;
    try {
      const result = await this.render(job.asset, job.next, signal);
      await picture(result.url, this.host.doc());
      await new Promise<void>((resolve) => this.host.whenIdle(() => {
        if (!signal.aborted && element.isConnected) this.write(element, job, result);
        resolve();
      }));
    } catch (error) {
      if (!signal.aborted) this.host.fail((error as Error).message);
    } finally {
      stop();
      if (this.jobs.get(element) === job) {
        this.jobs.delete(element);
        this.host.refresh();
      }
    }
  }

  private write(element: Picture, job: Job, { url, edit }: Rendered): void {
    const view = viewOf(element, this.cardOf(element)!);
    const own = editOf(element);
    const moves = job.shown || RESHAPING.some((key) => JSON.stringify(own[key]) !== JSON.stringify(edit[key]));
    this.jobs.delete(element);
    element.setAttribute("data-asset", job.asset);
    element.setAttribute("data-edit", JSON.stringify(edit));
    if (isSvg(element)) element.removeAttributeNS(XLINK, "href");
    element.setAttribute(isSvg(element) ? "href" : "src", url);
    if (view && moves) setShown(element, view.frame, job.shown ?? follow(view, edit), this.cards.get(job.asset)!, edit);
    job.also?.();
    job.gesture.step = this.host.commit(job.label, job.gesture.step);
  }

  /** Changes that need no new file. */
  private restyle(label: string, gesture: Gesture, act: (element: Picture) => void): void {
    const element = this.current();
    if (!element || !this.host.editable(element)) return;
    act(element);
    gesture.step = this.host.commit(label, gesture.step);
  }

  private edit(label: string, change: (now: Edit) => Edit, more: { wait?: number; gesture?: Gesture } = {}): void {
    const element = this.current();
    if (element && this.host.editable(element)) void this.request(element, label, change, more);
  }

  /** Everything people asked for is on the poster after this. */
  async settle(): Promise<void> {
    this.finish(true);
    await this.closing;
    for (const job of this.jobs.values()) job.go();
    await Promise.all([...this.jobs.values()].map((job) => job.done));
  }

  /** Takes back something that is not on the poster yet. */
  undo(): boolean {
    if (this.mode?.kind === "brush" && this.mode.brush.touched) this.mode.brush.undo();
    else if (this.mode) this.finish(false);
    else if (this.jobs.size) {
      for (const job of this.jobs.values()) { job.abort.abort(); job.go(); }
      this.jobs.clear();
      this.host.refresh();
    } else return false;
    return true;
  }
  get canUndo(): boolean { return !!this.mode || this.jobs.size > 0; }

  /* Working on the picture itself: the poster's own copy is out of sight, and a copy lies on top. */

  private bench(element: Picture, ...content: HTMLElement[]): () => void {
    const bench = $("#bench");
    bench.replaceChildren(...content);
    // An animation hides the element without touching the file or the edit list.
    const away = element.animate([{ opacity: 0 }, { opacity: 0 }], { duration: 1, fill: "both" });
    return () => {
      away.cancel();
      for (const node of content) node.remove();
    };
  }

  private open(mode: Mode): void {
    this.mode = mode;
    document.body.dataset.mode = mode.kind;
    $(`#${mode.kind}-done`).focus({ preventScroll: true });
    this.sync();
    this.host.refresh();
  }

  async crop(element = this.current()): Promise<void> {
    if (!element || this.mode || !this.host.editable(element)) return;
    this.host.endText();
    await this.settle();
    const card = this.cardOf(element);
    const view = card && viewOf(element, card);
    if (!view) return;
    const stop = this.busy("Opening the picture");
    try {
      const { crop: _, outline: __, ...rest } = view.edit;
      const { url } = await this.render(card.id, rest);
      const [pale, clear] = await Promise.all([picture(url), picture(url)]);
      if (this.mode || this.current() !== element) return;
      pale.className = "pale";
      this.open({ kind: "crop", element, view, whole: wholeOf(view.shown, view.edit), shown: view.shown, ratio: null, close: this.bench(element, pale, clear) });
    } catch (error) {
      this.host.fail((error as Error).message);
    } finally {
      stop();
    }
  }

  async paint(element = this.current()): Promise<void> {
    if (!element || this.mode || !this.host.editable(element)) return;
    await this.settle();
    const card = this.cardOf(element);
    const view = card && viewOf(element, card);
    if (!view) return;
    const stop = this.busy("Opening the picture");
    try {
      const { mask, cutout, crop } = view.edit;
      const start = mask ? `${this.files}${card.id}/mask-${mask}.png` : cutout ? `${this.files}${card.id}/cutout.png` : card.alpha ? card.url : null;
      const [image, visible] = await Promise.all([picture(card.url), start ? picture(start) : null]);
      if (this.mode || this.current() !== element) return;
      const canvas = make("canvas");
      const brush = new Brush(canvas, image, card, visible, !!mask);
      if (crop) {
        const [x, y, width, height] = crop;
        canvas.style.clipPath = `inset(${y * 100}% ${(1 - x - width) * 100}% ${(1 - y - height) * 100}% ${x * 100}%)`;
      }
      const whole = wholeOf(view.shown, view.edit);
      const place = view.frame.matrix
        .translate(whole.x, whole.y).scale(whole.width, whole.height)
        .multiply(orientation(view.edit)).scale(1 / brush.width, 1 / brush.height);
      canvas.style.transform = `scale(var(--scale)) ${place}`;
      this.open({
        kind: "brush", element, brush, at: null, toOriginal: place.inverse(),
        toPoster: Math.sqrt(Math.abs(place.a * place.d - place.b * place.c)), close: this.bench(element, canvas),
      });
    } catch (error) {
      this.host.fail((error as Error).message);
    } finally {
      stop();
    }
  }

  finish(keep: boolean): void {
    const { mode } = this;
    if (!mode) return;
    this.mode = null;
    delete document.body.dataset.mode;
    const { element } = mode;
    let work: Promise<void> | null = null;
    if (keep && mode.kind === "crop") {
      const crop = cropFor(mode.whole, mode.shown, mode.view.edit);
      if (mode.shown !== mode.view.shown || !sameEdit({ ...mode.view.edit, crop }, mode.view.edit)) {
        work = this.request(element, "Crop", (now) => ({ ...now, crop }), { shown: mode.shown });
      }
    } else if (keep && mode.kind === "brush" && mode.brush.touched) work = this.sendMask(element, mode.brush);
    // The copy stays on top until the poster has the new picture.
    if (work) this.closing = work.finally(() => mode.close());
    else mode.close();
    this.host.refresh();
  }

  private async sendMask(element: Picture, brush: Brush): Promise<void> {
    const stop = this.busy("Saving what you painted");
    try {
      const asset = element.getAttribute("data-asset");
      const response = await fetch(`${this.host.project}/assets/${asset}/mask`, { method: "POST", headers: { ...this.host.headers, "Content-Type": "image/png" }, body: await brush.file() });
      if (!response.ok) throw await this.host.failure(response);
      const { mask } = (await response.json()) as { mask: string };
      await this.request(element, "Erase or restore", (now) => ({ ...now, mask }));
    } catch (error) {
      this.host.fail((error as Error).message);
    } finally {
      stop();
    }
  }

  /* The pointer and the keyboard while cropping or painting */

  pointerdown(event: PointerEvent, point: Point): void {
    const { mode } = this;
    if (mode?.kind === "crop") {
      const { whole, shown, ratio } = mode;
      const back = mode.view.frame.matrix.inverse();
      const from = back.transformPoint(point);
      const side = (event.target as Element).getAttribute("data-handle") as Side | null;
      const over = from.x > whole.x && from.y > whole.y && from.x < whole.x + whole.width && from.y < whole.y + whole.height;
      if (!side && !over) return this.finish(true);
      this.host.drag(event, (p) => {
        const to = back.transformPoint(p);
        if (side) mode.shown = pull(shown, side, to, ratio, whole);
        else mode.whole = cover({ ...whole, x: whole.x + to.x - from.x, y: whole.y + to.y - from.y }, shown);
        this.host.draw();
      }, (kept) => {
        if (!kept) Object.assign(mode, { whole, shown });
        this.sync();
      });
    } else if (mode) {
      const size = Number(this.panel.brush.input.value) / mode.toPoster;
      mode.brush.start(mode.toOriginal.transformPoint(point), size, this.panel.erase.getAttribute("aria-pressed") === "true");
      this.host.drag(event, (p) => {
        mode.at = p;
        mode.brush.extend(mode.toOriginal.transformPoint(p));
        this.host.draw();
      }, () => this.sync());
    }
  }

  hover(point: Point | null): void {
    if (this.mode?.kind !== "brush") return;
    this.mode.at = point;
    this.host.draw();
  }

  /** Whether the key belongs to cropping or painting. */
  key(event: KeyboardEvent): boolean {
    const { mode } = this;
    if (!mode || event.metaKey || event.ctrlKey) return false;
    const { key } = event;
    const target = event.target as Element;
    if (key === "Escape" || (key === "Enter" && !target.matches("#crop-cancel, #brush-cancel"))) this.finish(key === "Enter");
    else if (target.matches("input")) return false;
    else if (mode.kind === "brush" && (key === "[" || key === "]")) {
      this.panel.brush.set(Number(this.panel.brush.input.value) + (key === "]" ? 10 : -10));
      this.host.draw();
    } else if (mode.kind === "crop" && key.startsWith("Arrow")) {
      const far = event.shiftKey ? 10 : 1;
      const dx = key === "ArrowLeft" ? -far : key === "ArrowRight" ? far : 0;
      const dy = key === "ArrowUp" ? -far : key === "ArrowDown" ? far : 0;
      mode.whole = cover({ ...mode.whole, x: mode.whole.x + dx, y: mode.whole.y + dy }, mode.shown);
      this.host.draw();
    } else return false;
    return true;
  }

  marks(): SVGElement[] {
    const { mode } = this;
    const { shape } = this.host;
    const scale = this.host.scale();
    if (mode?.kind === "brush") {
      return mode.at ? ["ring dark", "ring"].map((name) => shape("circle", { class: name, cx: mode.at!.x, cy: mode.at!.y, r: Number(this.panel.brush.input.value) / 2 })) : [];
    }
    if (!mode) return [];
    const { whole, shown } = mode;
    const { matrix } = mode.view.frame;
    const [pale, clear] = $("#bench").children as unknown as [HTMLElement, HTMLElement];
    for (const image of [pale, clear]) {
      image.style.width = `${whole.width}px`;
      image.style.height = `${whole.height}px`;
      image.style.transform = `scale(var(--scale)) ${matrix.translate(whole.x, whole.y)}`;
    }
    const left = shown.x - whole.x;
    const top = shown.y - whole.y;
    clear.style.clipPath = `inset(${top}px ${whole.width - left - shown.width}px ${whole.height - top - shown.height}px ${left}px)`;
    const line = (name: string, from: [number, number], to: [number, number]) => {
      const [a, b] = [from, to].map(([x, y]) => toCanvas(matrix, shown.x + x * shown.width, shown.y + y * shown.height));
      return shape("line", { class: name, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
    };
    return [
      ...[1 / 3, 2 / 3].flatMap((t) => [line("third", [t, 0], [t, 1]), line("third", [0, t], [1, t])]),
      shape("polygon", { class: "crop", points: cornersOf({ matrix, rect: shown }).map((p) => `${p.x},${p.y}`).join(" ") }),
      ...handlesOf({ matrix, rect: shown }, scale, shape, 12),
    ];
  }

  private setRatio(ratio: number | "free" | "original"): void {
    const { mode } = this;
    if (mode?.kind !== "crop") return;
    const { matrix: m } = mode.view.frame;
    if (ratio === "original") mode.shown = { ...mode.whole };
    if (typeof ratio === "number") mode.shown = reshape(mode.shown, (ratio * Math.hypot(m.c, m.d)) / Math.hypot(m.a, m.b), mode.whole);
    mode.ratio = ratio === "free" ? null : mode.shown.width / mode.shown.height;
    for (const choice of this.panel.ratios.children) choice.setAttribute("aria-pressed", String((choice as HTMLElement).dataset.ratio === String(ratio)));
    this.sync();
    this.host.draw();
  }

  private zoom(to: number): void {
    const { mode } = this;
    if (mode?.kind !== "crop") return;
    const { whole, shown } = mode;
    const k = to / 100 / Math.min(whole.width / shown.width, whole.height / shown.height);
    const x = shown.x + shown.width / 2;
    const y = shown.y + shown.height / 2;
    mode.whole = cover({ x: x + (whole.x - x) * k, y: y + (whole.y - y) * k, width: whole.width * k, height: whole.height * k }, shown);
    this.host.draw();
  }

  /* Adding and replacing */

  private choose(title: string, pick: (card: Card) => void): void {
    this.pick = pick;
    $("#library h2").textContent = title;
    this.listLibrary();
    $<HTMLDialogElement>("#library").showModal();
  }

  private listLibrary(): void {
    $("#library-list").replaceChildren(...[...this.cards.values()].map((card) => {
      const tile = button("", () => { $<HTMLDialogElement>("#library").close(); this.pick(card); });
      const image = make("img");
      image.src = card.thumb;
      image.alt = "";
      image.loading = "lazy";
      tile.append(image, make("span", "", assetNames.get(card.id)));
      return tile;
    }));
    $("#library-empty").hidden = this.cards.size > 0;
  }

  private async upload(files: File[], use: (card: Card, index: number) => void): Promise<void> {
    for (const [index, file] of files.entries()) {
      const stop = this.busy(`Uploading ${file.name}`);
      $("#error").hidden = true;
      try {
        const body = new FormData();
        body.append("file", file, file.name);
        body.append("role", "use");
        const { "Content-Type": _, ...headers } = this.host.headers; // the browser adds its own, with a boundary
        const response = await fetch(`${this.host.project}/assets`, { method: "POST", headers, body });
        if (!response.ok) throw await this.host.failure(response);
        const card = (await response.json()) as Card;
        this.know(card);
        use(card, index);
      } catch (error) {
        this.host.fail((error as Error).message);
      } finally {
        stop();
      }
    }
  }

  private async add(card: Card, middle: Point = { x: WIDTH / 2, y: HEIGHT / 2 }): Promise<void> {
    const doc = this.host.doc();
    try {
      await picture(card.url, doc);
    } catch (error) {
      return this.host.fail((error as Error).message);
    }
    // Half the poster at most, and never so large that a small file looks blurred.
    const size = Math.min(WIDTH / 2 / card.width, HEIGHT / 2 / card.height, 2);
    const width = card.width * size;
    const height = card.height * size;
    const rect = { x: middle.x - width / 2, y: middle.y - height / 2, width, height };
    this.host.whenIdle(() => this.host.change(`Add ${assetNames.get(card.id)}`, () => {
      const drawing = [...doc.body.children].findLast((e) => !/^(script|style|link)$/.test(e.localName));
      const box = drawing && boxOf(drawing);
      const inside = drawing && isSvg(drawing) && box && coversPoster(box) ? drawing : null;
      const element = (inside ? doc.createElementNS(SVG, "image") : doc.createElement("img")) as Picture;
      element.setAttribute("data-asset", card.id);
      element.setAttribute("data-edit", "{}");
      element.setAttribute(inside ? "href" : "src", card.url);
      if (inside) {
        const back = matrixOf(inside).inverse();
        const a = back.transformPoint(rect);
        const b = back.transformPoint({ x: rect.x + width, y: rect.y + height });
        for (const [name, value] of Object.entries({ x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y })) element.setAttribute(name, String(Math.round(value * 1000) / 1000));
        element.setAttribute("preserveAspectRatio", "none");
        inside.append(element);
      } else {
        const front = Math.max(0, ...[...doc.body.children].map((e) => Number(styleOf(e).zIndex) || 0));
        element.setAttribute("alt", card.description || assetNames.get(card.id)!);
        element.setAttribute("style", `position:absolute;left:${rect.x}px;top:${rect.y}px;margin:0;width:${width}px;height:${height}px${front ? `;z-index:${front + 1}` : ""}`);
        doc.body.append(element);
        const frame = frameOf(element);
        if (frame) {
          const now = middleOf(frame);
          const back = frame.matrix.inverse();
          const a = back.transformPoint(now);
          const b = back.transformPoint(middle);
          setFrame(element, frame, { x: b.x - a.x - width / 2, y: b.y - a.y - height / 2, width, height });
        }
      }
      return [element];
    }));
  }

  /** The new picture gets the same place and the same treatment. */
  private replace(element: Picture, card: Card): void {
    const old = this.cardOf(element);
    const view = old && viewOf(element, old);
    if (!view || !element.isConnected) return;
    const { crop: _, turn: __, flip: ___, mask, cutout, ...look } = this.wanted(element);
    const { shown } = view;
    const { matrix: m } = view.frame;
    const { width, height } = sizeOf(card, {});
    const ratio = ((width / height) * Math.hypot(m.c, m.d)) / Math.hypot(m.a, m.b);
    const middle = { x: shown.x + shown.width / 2, y: shown.y + shown.height / 2 };
    const wide = shown.width / shown.height > ratio;
    // Cutting off a photo is fine. A logo or a cut-out must stay whole.
    const whole = card.alpha || old.alpha || cutout || mask;
    const w = wide === !whole ? shown.width : shown.height * ratio;
    const drawn = { x: middle.x - w / 2, y: middle.y - w / ratio / 2, width: w, height: w / ratio };
    const next: Edit = whole ? { ...look } : { ...look, crop: cropFor(drawn, shown, {}) };
    if ((cutout || mask) && !card.alpha) next.cutout = true;
    void this.request(element, `Replace ${nameOf(element)}`, () => next, {
      asset: card.id, shown: whole ? drawn : shown,
      also: () => { if (!isSvg(element)) element.setAttribute("alt", card.description || assetNames.get(card.id)!); },
    });
  }

  /* The panel */

  private build() {
    const adjust = $("#adjust");
    const adjustments = ADJUSTMENTS.map(([key, name, min]) => {
      const control = slider(name, [min, 100, 0], "", (value, gesture) => this.edit(`Change ${name.toLowerCase()}`, (now) => ({ ...now, [key]: value || undefined }), { wait: 120, gesture }));
      adjust.append(control.row);
      return [key, control] as const;
    });

    const effects = EFFECTS.map(([effect, name]) => {
      const choice = button("", () => this.setEffect(effect));
      const canvas = make("canvas");
      canvas.width = canvas.height = SIDE;
      choice.append(canvas, make("span", "", name));
      $("#effects").append(choice);
      return { effect, choice, canvas };
    });
    const ink = (index: number) => (hex: string | null, gesture: Gesture) => this.edit("Change effect color", (now) => {
      const colors = [...(now.colors ?? PLAIN_COLORS[now.effect!] ?? [])];
      if (hex) colors[index] = hex;
      else colors.length = index;
      return { ...now, colors };
    }, { wait: 120, gesture });
    const first = colorRow("Ink", null, ink(0));
    const second = colorRow("Paper", "No color", ink(1));
    const lightest = colorRow("Light", null, ink(1));
    const own = button("Use the poster's colors", () => this.edit("Change effect color", ({ colors, ...now }) => (colors ? now : { ...now, colors: this.host.palette().slice(0, 6) })), "wide");
    const strength = slider("Strength", [1, 100, 30], "", (value, gesture) => this.edit("Change effect", (now) => ({ ...now, scale: value }), { wait: 120, gesture }));
    $("#effect-options").append(first.row, second.row, lightest.row, own, strength.row);

    const rotation = slider("Rotate", [-180, 180, 0], "°", (value, gesture) => this.restyle("Rotate", gesture, (element) => {
      const frame = frameOf(element);
      if (frame) turnFrom(grip(element), middleOf(frame), value - angleOf(frame));
    }));
    const opacity = slider("Opacity", [0, 100, 100], "%", (value, gesture) => this.restyle("Change opacity", gesture, (element) => { element.style.opacity = String(value / 100); }));
    $("#turning").append(rotation.row, opacity.row);

    const shapes = SHAPES.map(([kind, name, clip]) => {
      const choice = button(name, () => this.restyle("Change shape", { step: null }, (element) => setShape(element, clip)));
      $("#shapes").append(choice);
      return { kind, choice };
    });
    const corners = slider("Corners", [1, 300, 48], "", (value, gesture) => this.restyle("Change corners", gesture, (element) => setShape(element, `inset(0 round ${value}px)`)));
    $("#shapes").after(corners.row);
    const outline = slider("Width", [0, 60, 0], "", (width, gesture) => this.edit("Change outline", (now) => ({
      ...now, outline: width ? { width, color: now.outline?.color ?? this.lightest() } : undefined,
    }), { wait: 120, gesture }));
    const outlineColor = colorRow("Color", null, (color, gesture) => this.edit("Change outline", (now) => ({
      ...now, outline: { width: now.outline?.width ?? 12, color: color! },
    }), { wait: 120, gesture }));
    $("#outline").append(outline.row, outlineColor.row);

    const ratios = $("#ratios");
    for (const [name, ratio] of RATIOS) {
      const choice = button(name, () => this.setRatio(ratio));
      choice.dataset.ratio = String(ratio);
      ratios.append(choice);
    }
    const zoom = slider("Zoom", [100, 600, 100], "%", (value) => this.zoom(value));
    ratios.after(zoom.row);

    const erase = $("#brush-erase");
    const brush = slider("Size", [4, 300, 50], "", () => this.host.draw());
    brush.set(50);
    $("#brush-kinds").after(brush.row);
    return { adjustments, effects, first, second, lightest, own, strength, rotation, opacity, shapes, corners, outline, outlineColor, ratios, zoom, erase, brush };
  }

  private listen(): void {
    const click = (id: string, act: () => void) => $(id).addEventListener("click", act);
    click("#crop", () => void this.crop());
    click("#paint", () => void this.paint());
    click("#cutout", () => this.edit("Change background", ({ cutout, mask, ...now }) => (cutout || mask ? now : { ...now, cutout: true })));
    click("#turn", () => this.edit("Turn", ({ turn = 0, flip, ...now }) => {
      const next = (turn + 90) % 360;
      // Flips come after turns, so a turn swaps their direction.
      return { ...now, turn: (next || undefined) as Edit["turn"], flip: flip === "h" ? "v" : flip === "v" ? "h" : flip };
    }));
    const flip = (way: "h" | "v") => () => this.edit("Flip", (now) => {
      const has = now.flip ?? "";
      const both = (["h", "v"] as const).filter((w) => (w === way) !== has.includes(w)).join("");
      return { ...now, flip: (both || undefined) as Edit["flip"] };
    });
    click("#flip-h", flip("h"));
    click("#flip-v", flip("v"));
    click("#original", () => {
      const element = this.current();
      if (!element || !this.host.editable(element)) return;
      void this.request(element, "Back to the original", () => ({ crop: undefined }), {
        also: () => {
          setShape(element, "none");
          element.style.removeProperty("opacity");
          if (styleOf(element).opacity !== "1") element.style.opacity = "1";
        },
      });
    });
    click("#replace", () => {
      const element = this.current();
      if (element) this.choose("Replace with", (card) => this.replace(element, card));
    });
    click("#add", () => { this.finish(true); this.choose("Add a picture", (card) => void this.add(card)); });
    for (const kind of ["crop", "brush"]) {
      click(`#${kind}-cancel`, () => this.finish(false));
      click(`#${kind}-done`, () => this.finish(true));
    }
    const kinds = [$("#brush-erase"), $("#brush-restore")];
    for (const kind of kinds) kind.addEventListener("click", () => kinds.forEach((k) => k.setAttribute("aria-pressed", String(k === kind))));
    $("#effects").closest("details")!.addEventListener("toggle", () => this.sync());

    const input = $<HTMLInputElement>("#library-file");
    const dialog = $<HTMLDialogElement>("#library");
    click("#library-upload", () => input.click());
    click("#library-close", () => dialog.close());
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
    input.addEventListener("change", () => {
      const files = [...(input.files ?? [])];
      input.value = "";
      dialog.close();
      const { pick } = this;
      void this.upload(files.slice(0, 1), (card) => pick(card));
    });

    const carries = (event: DragEvent) => event.dataTransfer?.types.includes("Files") && !dialog.open;
    const workspace = $("#workspace");
    window.addEventListener("dragover", (event) => {
      if (!carries(event)) return;
      event.preventDefault(); // or the browser would leave this page and open the file
      workspace.classList.toggle("is-target", workspace.contains(event.target as Node));
    });
    window.addEventListener("dragleave", (event) => { if (!event.relatedTarget) workspace.classList.remove("is-target"); });
    window.addEventListener("drop", (event) => {
      if (!carries(event)) return;
      event.preventDefault();
      workspace.classList.remove("is-target");
      if (!workspace.contains(event.target as Node)) return;
      const r = $("#stage").getBoundingClientRect();
      const inside = (value: number, size: number) => Math.min(Math.max(value / this.host.scale(), 0), size);
      this.addFiles(event.dataTransfer!.files, { x: inside(event.clientX - r.left, WIDTH), y: inside(event.clientY - r.top, HEIGHT) });
    });
    document.addEventListener("paste", (event) => {
      const files = event.clipboardData?.files;
      if (!files?.length || dialog.open) return;
      event.preventDefault();
      this.addFiles(files);
    });
  }

  private addFiles(files: FileList, at: Point = { x: WIDTH / 2, y: HEIGHT / 2 }): void {
    const pictures = [...files].filter((file) => file.type.startsWith("image/"));
    if (!pictures.length) return this.host.fail("Only pictures can go on the poster.");
    this.finish(true);
    void this.upload(pictures, (card, i) => void this.add(card, { x: at.x + i * 40, y: at.y + i * 40 }));
  }

  private byLight(): string[] { return this.host.palette().toSorted((a, b) => luminance(rgb(a)) - luminance(rgb(b))); }
  private lightest(): string { return this.byLight().at(-1) ?? "#FFFFFF"; }
  private usualColors(effect: Effect | null): string[] {
    const colors = this.byLight();
    const plain = (effect && PLAIN_COLORS[effect]) ?? [];
    return colors.length < plain.length ? plain : plain.length === 2 ? [colors[0], colors.at(-1)!] : colors.slice(0, plain.length);
  }

  private setEffect(effect: Effect | null): void {
    this.edit("Change effect", ({ effect: _, colors: __, scale: ___, ...now }) => {
      const colors = this.usualColors(effect);
      return { ...now, ...(effect ? { effect } : {}), ...(colors.length ? { colors } : {}) };
    });
  }

  /** Show the values of the selected picture. */
  sync(): void {
    const { mode, panel } = this;
    $("#cropping").hidden = mode?.kind !== "crop";
    $("#painting").hidden = mode?.kind !== "brush";
    if (mode?.kind === "crop") {
      const { whole, shown } = mode;
      panel.zoom.set(Math.min(whole.width / shown.width, whole.height / shown.height) * 100);
      if (!mode.ratio) for (const choice of panel.ratios.children) choice.setAttribute("aria-pressed", String((choice as HTMLElement).dataset.ratio === "free"));
      return;
    }
    if (mode) return;
    const element = this.current();
    $("#picture").hidden = !element;
    if (!element) return;
    const card = this.cardOf(element);
    $<HTMLFieldSetElement>("#picture fieldset").disabled = !card || !this.host.editable(element);
    const edit = this.wanted(element);
    const frame = frameOf(element);
    const palette = this.host.palette().slice(0, 7);

    const removed = !!(edit.cutout || edit.mask);
    $("#cutout").setAttribute("aria-pressed", String(removed));
    $("#cutout span").textContent = removed ? "Bring back all" : "Remove background";
    for (const [key, control] of panel.adjustments) control.set(edit[key] ?? 0);
    if (frame) panel.rotation.set(angleOf(frame));
    panel.opacity.set(Number(styleOf(element).opacity) * 100);

    const { kind, radius } = shapeOf(element);
    for (const { kind: k, choice } of panel.shapes) choice.setAttribute("aria-pressed", String(k === kind));
    panel.corners.row.hidden = kind !== "rounded";
    panel.corners.set(radius);
    const covered = kind !== "none" && !edit.outline;
    panel.outline.input.disabled = covered;
    $("#outline-note").hidden = !covered;
    panel.outline.set(edit.outline?.width ?? 0);
    panel.outlineColor.row.hidden = !edit.outline;
    panel.outlineColor.set(edit.outline?.color ?? null, palette);

    const effect = edit.effect ?? null;
    const [, , name, usual] = EFFECTS.find(([e]) => e === effect)!;
    const colors = edit.colors ?? (effect && PLAIN_COLORS[effect]) ?? [];
    const inked = effect === "halftone" || effect === "stamp";
    for (const { effect: e, choice } of panel.effects) choice.setAttribute("aria-pressed", String(e === effect));
    panel.first.row.hidden = !inked && effect !== "duotone";
    panel.first.name.textContent = effect === "duotone" ? "Dark" : "Ink";
    panel.first.set(colors[0] ?? null, palette);
    panel.second.row.hidden = !inked;
    panel.second.set(colors[1] ?? null, palette);
    panel.lightest.row.hidden = effect !== "duotone";
    panel.lightest.set(colors[1] ?? null, palette);
    panel.own.hidden = effect !== "posterize" || palette.length < 2;
    panel.own.setAttribute("aria-pressed", String(!!edit.colors));
    panel.strength.row.hidden = !name || (effect === "posterize" && !!edit.colors);
    panel.strength.name.textContent = name;
    panel.strength.set(edit.scale ?? usual);
    if (card && $("#effects").closest("details")!.open) void this.showEffects(card, edit, effect);
  }

  private async showEffects(card: Card, edit: Edit, active: Effect | null): Promise<void> {
    const { crop, turn, flip, cutout, mask, colors, scale } = edit;
    const key = JSON.stringify([card.id, crop, turn, flip, cutout, mask, active, colors, scale, this.byLight()]);
    if (key === this.sampled) return;
    this.sampled = key;
    const cut = cutout && !mask ? picture(`${this.files}${card.id}/cutout.png`) : Promise.reject();
    const image = await cut.catch(() => picture(card.thumb)).catch(() => null);
    if (!image || key !== this.sampled) return;
    const source = sample(image, edit);
    for (const { effect, canvas } of this.panel.effects) {
      const usual = EFFECTS.find(([e]) => e === effect)![3];
      const own = effect === active;
      canvas.getContext("2d")!.putImageData(preview(source, effect, own ? colors ?? (effect && PLAIN_COLORS[effect]) ?? [] : this.usualColors(effect), (own && scale) || usual), 0, 0);
    }
  }
}

/** Handles that follow a turned picture. */
export function handlesOf(frame: { matrix: DOMMatrix; rect: Rect }, scale: number, shape: Host["shape"], size = 10): SVGElement[] {
  const [nw, ne, se, sw] = cornersOf(frame);
  const middle = (a: Point, b: Point) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
  const at: [Side, Point][] = [["nw", nw], ["ne", ne], ["se", se], ["sw", sw]];
  if (Math.hypot(ne.x - nw.x, ne.y - nw.y) * scale > 36) at.push(["n", middle(nw, ne)], ["s", middle(sw, se)]);
  if (Math.hypot(sw.x - nw.x, sw.y - nw.y) * scale > 36) at.push(["w", middle(nw, sw)], ["e", middle(ne, se)]);
  const side = size / scale;
  const turn = angleOf(frame);
  return at.map(([name, p]) => shape("rect", {
    class: `handle ${name}`, "data-handle": name, x: p.x - side / 2, y: p.y - side / 2, width: side, height: side,
    ...(Math.abs(turn) > 0.01 && { transform: `rotate(${turn} ${p.x} ${p.y})` }),
  }));
}
