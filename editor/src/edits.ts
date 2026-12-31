/**
 * What an edit does to the size and place of a picture. The server bakes the edit into a file.
 * Here we only work out where that file must go, so that what people see stays where it is.
 */
import { type Frame, type Picture, type Rect, frameOf, isSvg, setFrame } from "./geometry";

export type Effect = "gray" | "duotone" | "halftone" | "posterize" | "stamp" | "grain";
export type Adjustment = "brightness" | "contrast" | "saturation" | "warmth" | "sharpness" | "blur";
export interface Edit extends Partial<Record<Adjustment, number>> {
  crop?: [number, number, number, number];
  turn?: 90 | 180 | 270;
  flip?: "h" | "v" | "hv";
  cutout?: boolean;
  mask?: string;
  effect?: Effect;
  colors?: string[];
  scale?: number;
  outline?: { width: number; color: string };
}
export interface Card { id: string; name: string; subject: string; width: number; height: number; alpha: boolean; description: string; url: string; thumb: string }

const WHOLE: Rect = { x: 0, y: 0, width: 1, height: 1 };

export function editOf(element: Element): Edit {
  try {
    return JSON.parse(element.getAttribute("data-edit") || "{}");
  } catch {
    return {};
  }
}

/** Orders keys and drops empty ones, so two equal edits read the same. */
export const sameEdit = (a: Edit, b: Edit) => {
  const text = (edit: Edit) => JSON.stringify(Object.entries(edit).filter(([, v]) => v !== undefined && v !== false).sort(([x], [y]) => x.localeCompare(y)));
  return text(a) === text(b);
};

/** From a point of the original to the same point after turn and flip. Both run from 0 to 1. */
export function orientation(edit: Edit): DOMMatrix {
  const flip = edit.flip ?? "";
  return new DOMMatrix()
    .translate(0.5, 0.5)
    .scale(flip.includes("h") ? -1 : 1, flip.includes("v") ? -1 : 1)
    .rotate(edit.turn ?? 0)
    .translate(-0.5, -0.5);
}

function through(matrix: DOMMatrix, r: Rect): Rect {
  const a = matrix.transformPoint({ x: r.x, y: r.y });
  const b = matrix.transformPoint({ x: r.x + r.width, y: r.y + r.height });
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) };
}

const inside = (outer: Rect, part: Rect): Rect => ({
  x: outer.x + part.x * outer.width, y: outer.y + part.y * outer.height,
  width: part.width * outer.width, height: part.height * outer.height,
});

const cropRect = ({ crop }: Edit): Rect => (crop ? { x: crop[0], y: crop[1], width: crop[2], height: crop[3] } : WHOLE);

/** The whole picture, when `shown` is the part of it that the edit leaves. */
export function wholeOf(shown: Rect, edit: Edit): Rect {
  const part = through(orientation(edit), cropRect(edit));
  const width = shown.width / part.width;
  const height = shown.height / part.height;
  return { x: shown.x - part.x * width, y: shown.y - part.y * height, width, height };
}

/** The crop that shows only `shown` of the whole picture. */
export function cropFor(whole: Rect, shown: Rect, edit: Edit): Edit["crop"] {
  const part = through(orientation(edit).inverse(), {
    x: (shown.x - whole.x) / whole.width, y: (shown.y - whole.y) / whole.height,
    width: shown.width / whole.width, height: shown.height / whole.height,
  });
  const digits = (value: number) => Math.round(value * 1e4) / 1e4;
  const x = digits(Math.min(Math.max(part.x, 0), 0.99));
  const y = digits(Math.min(Math.max(part.y, 0), 0.99));
  const width = digits(Math.min(Math.max(part.width, 0.01), 1 - x));
  const height = digits(Math.min(Math.max(part.height, 0.01), 1 - y));
  return x === 0 && y === 0 && width === 1 && height === 1 ? undefined : [x, y, width, height];
}

/** The size in pixels after crop and turn, before the outline. */
export function sizeOf(card: Card, edit: Edit): { width: number; height: number } {
  const part = cropRect(edit);
  const [width, height] = [part.width * card.width, part.height * card.height];
  return edit.turn === 90 || edit.turn === 270 ? { width: height, height: width } : { width, height };
}

/** The outline adds the same margin on all sides, in thousandths of the longest side. */
function marginOf(card: Card, edit: Edit): { x: number; y: number } {
  const { width, height } = sizeOf(card, edit);
  const margin = ((edit.outline?.width ?? 0) / 1000) * Math.max(width, height);
  return { x: margin / width, y: margin / height };
}

const position = (value: string, room: number) => (value.endsWith("%") ? (parseFloat(value) / 100) * room : parseFloat(value) || 0);

/** Where the file is drawn for its rectangle. A picture may fit inside it, or cover it. */
function drawnIn(element: Picture, rect: Rect, ratio: number): { rect: Rect; covers: boolean } {
  let fit: string;
  let at: (width: number, height: number) => [number, number];
  if (isSvg(element)) {
    const { align, meetOrSlice } = (element as SVGImageElement).preserveAspectRatio.baseVal;
    fit = align === 1 ? "fill" : meetOrSlice === 2 ? "cover" : "contain";
    at = (width, height) => [(((align - 2) % 3) / 2) * width, (Math.floor((align - 2) / 3) / 2) * height];
  } else {
    const style = element.ownerDocument.defaultView!.getComputedStyle(element);
    fit = style.objectFit === "scale-down" ? "contain" : style.objectFit === "none" ? "cover" : style.objectFit;
    const [x = "50%", y = "50%"] = style.objectPosition.split(" ");
    at = (width, height) => [position(x, width), position(y, height)];
  }
  if (fit === "fill") return { rect, covers: false };
  const wide = rect.width / rect.height > ratio;
  const width = wide === (fit === "cover") ? rect.width : rect.height * ratio;
  const height = width / ratio;
  const [x, y] = at(rect.width - width, rect.height - height);
  return { rect: { x: rect.x + x, y: rect.y + y, width, height }, covers: fit === "cover" && Math.abs(rect.width / rect.height / ratio - 1) > 0.002 };
}

/** What people see of a picture: the edit, and the place of what it leaves without its outline. */
export interface View { frame: Frame; edit: Edit; shown: Rect }

/** A picture that covers its rectangle hides its sides. Here that counts as a crop like any other. */
export function viewOf(element: Picture, card: Card): View | null {
  const frame = frameOf(element);
  if (!frame) return null;
  const edit = editOf(element);
  const size = sizeOf(card, edit);
  const margin = marginOf(card, edit);
  const ratio = (size.width * (1 + 2 * margin.x)) / (size.height * (1 + 2 * margin.y));
  const drawn = drawnIn(element, frame.rect, ratio);
  const width = drawn.rect.width / (1 + 2 * margin.x);
  const height = drawn.rect.height / (1 + 2 * margin.y);
  const shown = { x: drawn.rect.x + margin.x * width, y: drawn.rect.y + margin.y * height, width, height };
  if (!drawn.covers) return { frame, edit, shown };
  const box = frame.rect;
  const left = Math.max(shown.x, box.x);
  const top = Math.max(shown.y, box.y);
  const seen = {
    x: left, y: top,
    width: Math.min(shown.x + shown.width, box.x + box.width) - left,
    height: Math.min(shown.y + shown.height, box.y + box.height) - top,
  };
  return { frame, edit: { ...edit, crop: cropFor(wholeOf(shown, edit), seen, edit) }, shown: seen };
}

/** Where the next edit must be drawn, so that the subject stays where it is. */
export function follow({ edit, shown }: View, next: Edit): Rect {
  let place = shown;
  if (((next.turn ?? 0) - (edit.turn ?? 0)) % 180) {
    place = {
      x: shown.x + (shown.width - shown.height) / 2, y: shown.y + (shown.height - shown.width) / 2,
      width: shown.height, height: shown.width,
    };
  }
  const whole = wholeOf(place, { ...next, crop: edit.crop });
  return inside(whole, through(orientation(next), cropRect(next)));
}

/** Give the element the rectangle for its new file, including the outline. */
export function setShown(element: Picture, frame: Frame, shown: Rect, card: Card, edit: Edit): void {
  const margin = marginOf(card, edit);
  setFrame(element, frame, {
    x: shown.x - margin.x * shown.width, y: shown.y - margin.y * shown.height,
    width: shown.width * (1 + 2 * margin.x), height: shown.height * (1 + 2 * margin.y),
  });
  stretch(element);
}

/** The rectangle now has the proportions of the file, or people chose to change them. */
export function stretch(element: Picture): void {
  if (isSvg(element)) element.setAttribute("preserveAspectRatio", "none");
  else if (element.ownerDocument.defaultView!.getComputedStyle(element).objectFit !== "fill") (element as HTMLElement).style.objectFit = "fill";
}

/** Before a free resize: the empty room round a picture that fits inside its rectangle goes away. */
export function loosen(element: Picture, card: Card): void {
  const view = viewOf(element, card);
  if (view && sameEdit(view.edit, editOf(element))) setShown(element, view.frame, view.shown, card, view.edit);
}

/* Cropping */

export type Side = "n" | "e" | "s" | "w" | "nw" | "ne" | "sw" | "se";
const clamp = (value: number, low: number, high: number) => Math.min(Math.max(value, low), Math.max(low, high));

/** Pull a side or corner of the crop. It stays inside the picture, and keeps `ratio` if there is one. */
export function pull(start: Rect, side: Side, to: { x: number; y: number }, ratio: number | null, whole: Rect): Rect {
  const west = side.includes("w");
  const north = side.includes("n");
  const across = west || side.includes("e");
  const down = north || side.includes("s");
  const [right, bottom] = [whole.x + whole.width, whole.y + whole.height];
  const fixed = { x: west ? start.x + start.width : start.x, y: north ? start.y + start.height : start.y };
  const least = { width: whole.width * 0.03, height: whole.height * 0.03 };
  let { width, height } = start;
  if (across) width = clamp(west ? fixed.x - to.x : to.x - fixed.x, least.width, west ? fixed.x - whole.x : right - fixed.x);
  if (down) height = clamp(north ? fixed.y - to.y : to.y - fixed.y, least.height, north ? fixed.y - whole.y : bottom - fixed.y);
  const middle = { x: start.x + start.width / 2, y: start.y + start.height / 2 };
  if (ratio) {
    // A side that is not pulled grows from its middle.
    const roomX = across ? (west ? fixed.x - whole.x : right - fixed.x) : 2 * Math.min(middle.x - whole.x, right - middle.x);
    const roomY = down ? (north ? fixed.y - whole.y : bottom - fixed.y) : 2 * Math.min(middle.y - whole.y, bottom - middle.y);
    width = across && down ? Math.max(width, height * ratio) : across ? width : height * ratio;
    width = Math.min(Math.max(width, least.width, least.height * ratio), roomX, roomY * ratio);
    height = width / ratio;
  }
  return {
    x: across ? (west ? fixed.x - width : fixed.x) : middle.x - width / 2,
    y: down ? (north ? fixed.y - height : fixed.y) : middle.y - height / 2,
    width, height,
  };
}

/** A crop with these proportions, about as large as the one before and inside the picture. */
export function reshape(shown: Rect, ratio: number, whole: Rect): Rect {
  const width = Math.min(Math.sqrt(shown.width * shown.height * ratio), whole.width, whole.height * ratio);
  const height = width / ratio;
  return {
    x: clamp(shown.x + (shown.width - width) / 2, whole.x, whole.x + whole.width - width),
    y: clamp(shown.y + (shown.height - height) / 2, whole.y, whole.y + whole.height - height),
    width, height,
  };
}

/** Move or enlarge the picture under a crop that stays. It must always fill the crop. */
export function cover(whole: Rect, shown: Rect): Rect {
  return {
    ...whole,
    x: clamp(whole.x, shown.x + shown.width - whole.width, shown.x),
    y: clamp(whole.y, shown.y + shown.height - whole.height, shown.y),
  };
}
