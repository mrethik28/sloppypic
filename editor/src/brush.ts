/** Painting by hand which parts of a picture can be seen. Works on the untouched original. */
import type { Point } from "./geometry";

const LONGEST = 2048; // px. Phones cannot make much larger canvases, and the server enlarges the mask.
interface Stroke { erase: boolean; width: number; points: Point[] }

function layer(width: number, height: number): CanvasRenderingContext2D {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  return canvas.getContext("2d")!;
}

export class Brush {
  readonly width: number;
  readonly height: number;
  private readonly first: CanvasRenderingContext2D; // what could be seen at the start
  private readonly mask: CanvasRenderingContext2D; // its alpha is what can be seen now
  private readonly lit: CanvasRenderingContext2D;
  private readonly strokes: Stroke[] = [];
  private waiting = 0;

  /** `visible` holds the alpha to start from, or its brightness when it is a painted mask. */
  constructor(private readonly canvas: HTMLCanvasElement, private readonly image: HTMLImageElement, size: { width: number; height: number }, visible: HTMLImageElement | null, painted: boolean) {
    const scale = Math.min(1, LONGEST / Math.max(size.width, size.height));
    this.width = canvas.width = Math.max(1, Math.round(size.width * scale));
    this.height = canvas.height = Math.max(1, Math.round(size.height * scale));
    [this.first, this.mask, this.lit] = [0, 0, 0].map(() => layer(this.width, this.height));
    if (visible) this.first.drawImage(visible, 0, 0, this.width, this.height);
    if (visible && painted) {
      const pixels = this.first.getImageData(0, 0, this.width, this.height);
      for (let i = 0; i < pixels.data.length; i += 4) pixels.data[i + 3] = pixels.data[i];
      this.first.putImageData(pixels, 0, 0);
    }
    this.first.globalCompositeOperation = visible ? "source-in" : "source-over";
    this.first.fillStyle = "#fff";
    this.first.fillRect(0, 0, this.width, this.height);
    this.mask.drawImage(this.first.canvas, 0, 0);
    this.show();
  }

  get touched(): boolean { return this.strokes.length > 0; }

  start(point: Point, width: number, erase: boolean): void {
    this.strokes.push({ erase, width, points: [point] });
    this.paint(this.strokes.at(-1)!, 0);
    this.show();
  }

  extend(point: Point): void {
    const stroke = this.strokes.at(-1)!;
    stroke.points.push(point);
    this.paint(stroke, stroke.points.length - 2);
    this.show();
  }

  undo(): void {
    if (!this.strokes.pop()) return;
    this.mask.globalCompositeOperation = "copy";
    this.mask.drawImage(this.first.canvas, 0, 0);
    for (const stroke of this.strokes) this.paint(stroke, 0);
    this.show();
  }

  private paint({ erase, width, points }: Stroke, from: number): void {
    const pen = this.mask;
    pen.globalCompositeOperation = erase ? "destination-out" : "source-over";
    pen.strokeStyle = "#fff";
    pen.lineCap = pen.lineJoin = "round";
    pen.lineWidth = width;
    pen.beginPath();
    pen.moveTo(points[from].x, points[from].y);
    // A line to where it starts draws a dot.
    for (const p of points.slice(points.length > 1 ? from + 1 : from)) pen.lineTo(p.x, p.y);
    pen.stroke();
  }

  /** The visible part, over a pale copy of all that can be brought back. */
  private show(): void {
    this.waiting ||= requestAnimationFrame(() => {
      this.waiting = 0;
      this.lit.globalCompositeOperation = "copy";
      this.lit.drawImage(this.mask.canvas, 0, 0);
      this.lit.globalCompositeOperation = "source-in";
      this.lit.drawImage(this.image, 0, 0, this.width, this.height);
      const pen = this.canvas.getContext("2d")!;
      pen.clearRect(0, 0, this.width, this.height);
      pen.globalAlpha = 0.25;
      pen.drawImage(this.image, 0, 0, this.width, this.height);
      pen.globalAlpha = 1;
      pen.drawImage(this.lit.canvas, 0, 0);
    });
  }

  /** White is visible, black is not. */
  file(): Promise<Blob> {
    const pen = layer(this.width, this.height);
    pen.fillStyle = "#000";
    pen.fillRect(0, 0, this.width, this.height);
    pen.drawImage(this.mask.canvas, 0, 0);
    return new Promise((resolve, reject) => pen.canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("The mask could not be saved."))), "image/png"));
  }
}
