/** Small previews of the effects. The server makes the real ones; these only have to look alike. */
import type { Edit, Effect } from "./edits";
import { orientation } from "./edits";

export const SIDE = 128;

type Rgb = [number, number, number];
export const rgb = (hex: string): Rgb => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb;
export const luminance = ([r, g, b]: Rgb | number[]) => (0.299 * r + 0.587 * g + 0.114 * b) / 255;

/** The picture as it is before effects, cut to a square. */
export function sample(image: HTMLImageElement, edit: Edit): ImageData {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = SIDE;
  const pen = canvas.getContext("2d", { willReadFrequently: true })!;
  const [x, y, w, h] = edit.crop ?? [0, 0, 1, 1];
  const width = w * image.naturalWidth;
  const height = h * image.naturalHeight;
  const side = Math.min(width, height);
  const m = orientation(edit);
  pen.setTransform(SIDE * m.a, SIDE * m.b, SIDE * m.c, SIDE * m.d, SIDE * m.e, SIDE * m.f);
  pen.drawImage(image, x * image.naturalWidth + (width - side) / 2, y * image.naturalHeight + (height - side) / 2, side, side, 0, 0, 1, 1);
  return pen.getImageData(0, 0, SIDE, SIDE);
}

export function preview(source: ImageData, effect: Effect | null, colors: string[], strength: number): ImageData {
  const result = new ImageData(new Uint8ClampedArray(source.data), SIDE, SIDE);
  const { data } = result;
  const inks = colors.map(rgb);
  const put = (i: number, color: Rgb | undefined) => {
    if (color) data.set(color, i);
    else data[i + 3] = 0;
  };
  const light = (i: number) => luminance([source.data[i], source.data[i + 1], source.data[i + 2]]);
  const cell = 5 + strength / 8;
  const steps = 1 + Math.floor(strength / 10);
  for (let i = 0; effect && i < data.length; i += 4) {
    if (effect === "gray") data.fill(light(i) * 255, i, i + 3);
    else if (effect === "duotone") {
      const l = light(i);
      put(i, inks[0].map((c, k) => c + (inks[1][k] - c) * l) as Rgb);
    } else if (effect === "stamp") put(i, light(i) < strength / 100 ? inks[0] : inks[1]);
    else if (effect === "grain") {
      const noise = (Math.random() - 0.5) * strength * 2;
      for (let k = 0; k < 3; k += 1) data[i + k] += noise;
    } else if (effect === "posterize") {
      if (inks.length) {
        const far = (c: Rgb) => c.reduce((sum, v, k) => sum + (v - source.data[i + k]) ** 2, 0);
        put(i, inks.reduce((a, b) => (far(b) < far(a) ? b : a)));
      } else for (let k = 0; k < 3; k += 1) data[i + k] = (Math.round((data[i + k] / 255) * steps) / steps) * 255;
    } else {
      const x = (i / 4) % SIDE;
      const y = Math.floor(i / 4 / SIDE);
      // Dots stand on a grid that is turned by 45 degrees.
      const u = Math.round((x + y) / Math.SQRT2 / cell) * cell;
      const v = Math.round((y - x) / Math.SQRT2 / cell) * cell;
      const cx = (u - v) / Math.SQRT2;
      const cy = (u + v) / Math.SQRT2;
      const at = 4 * (Math.min(SIDE - 1, Math.max(0, Math.round(cy))) * SIDE + Math.min(SIDE - 1, Math.max(0, Math.round(cx))));
      const radius = cell * 0.75 * Math.sqrt(1 - light(at));
      put(i, source.data[at + 3] > 128 && Math.hypot(x - cx, y - cy) < radius ? inks[0] : inks[1]);
    }
  }
  return result;
}
