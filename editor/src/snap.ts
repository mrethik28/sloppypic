import { type Box, HEIGHT, WIDTH } from "./geometry";

export interface Targets { x: number[]; y: number[]; marginX: number[]; marginY: number[] }
export interface Guide { axis: "x" | "y"; at: number; margin: boolean }
export interface Snap { dx: number; dy: number; guides: Guide[] }

/** Lines worth meeting: the poster's edges and centre, its margins, and the other parts. */
export function targets(others: Box[], texts: Box[]): Targets {
  // The designer already chose a margin. It is where the text starts.
  const inset = Math.min(...texts.map((b) => b.left).filter((x) => x >= 24 && x <= 160));
  const margin = Number.isFinite(inset) ? Math.round(inset) : 72;
  const x = [0, WIDTH / 2, WIDTH];
  const y = [0, HEIGHT / 2, HEIGHT];
  for (const box of others) {
    x.push(box.left, (box.left + box.right) / 2, box.right);
    y.push(box.top, (box.top + box.bottom) / 2, box.bottom);
  }
  return { x, y, marginX: [margin, WIDTH - margin], marginY: [margin, HEIGHT - margin] };
}

/** The shortest move that puts one of `lines` on one of `goals`. */
export function nearest(lines: number[], goals: number[], reach: number): number | null {
  let best: number | null = null;
  for (const line of lines) {
    for (const goal of goals) {
      const move = goal - line;
      if (Math.abs(move) <= reach && (best === null || Math.abs(move) < Math.abs(best))) best = move;
    }
  }
  return best;
}

export function guidesFor(xs: number[], ys: number[], t: Targets): Guide[] {
  const guides: Guide[] = [];
  for (const [axis, lines, goals, margins] of [["x", xs, t.x, t.marginX], ["y", ys, t.y, t.marginY]] as const) {
    const found = new Map<number, boolean>();
    for (const line of lines) {
      for (const goal of margins) if (Math.abs(goal - line) < 0.05) found.set(Math.round(goal * 10) / 10, true);
      for (const goal of goals) if (Math.abs(goal - line) < 0.05) found.set(Math.round(goal * 10) / 10, false);
    }
    for (const [at, margin] of found) guides.push({ axis, at, margin });
  }
  return guides;
}

export function snapMove(box: Box, t: Targets, reach: number): Snap {
  const xs = [box.left, (box.left + box.right) / 2, box.right];
  const ys = [box.top, (box.top + box.bottom) / 2, box.bottom];
  const dx = nearest(xs, [...t.x, ...t.marginX], reach) ?? 0;
  const dy = nearest(ys, [...t.y, ...t.marginY], reach) ?? 0;
  return { dx, dy, guides: guidesFor(xs.map((x) => x + dx), ys.map((y) => y + dy), t) };
}
