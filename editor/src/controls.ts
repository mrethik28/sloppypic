/** Controls the picture panel uses several times. They stay in the page, and only their values change. */
import type { Edit as Step } from "./history";

/** All steps of one pull on a slider become one entry in the edit list. */
export interface Gesture { step: Step | null }

/** Joins what a control reports between the first `input` and its `change`. */
function gestures(input: HTMLInputElement, use: (gesture: Gesture) => void): () => boolean {
  let gesture: Gesture | null = null;
  input.addEventListener("input", () => use((gesture ??= { step: null })));
  input.addEventListener("change", () => { gesture = null; });
  return () => gesture !== null;
}

export function make<K extends keyof HTMLElementTagNameMap>(tag: K, className = "", text = ""): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text) element.textContent = text;
  return element;
}

export function button(text: string, act: () => void, className = ""): HTMLButtonElement {
  const element = make("button", className, text);
  element.type = "button";
  element.addEventListener("click", act);
  return element;
}

export interface Slider { row: HTMLElement; name: HTMLElement; input: HTMLInputElement; set(value: number): void }
export function slider(name: string, [min, max, usual]: [number, number, number], unit: string, use: (value: number, gesture: Gesture) => void): Slider {
  const row = make("label", "slider");
  const title = make("span", "", name);
  const input = make("input");
  const shown = make("output");
  Object.assign(input, { type: "range", min: String(min), max: String(max), step: "1", title: "Double-click to reset" });
  const show = () => {
    shown.textContent = `${input.value}${unit}`;
    // Fills the track from the usual value, so a changed setting stands out.
    const part = (value: number) => ((value - min) / (max - min)) * 100;
    const ends = [part(usual), part(Number(input.value))].sort((a, b) => a - b);
    input.style.setProperty("--from", `${ends[0]}%`);
    input.style.setProperty("--to", `${ends[1]}%`);
  };
  const busy = gestures(input, (gesture) => { show(); use(Number(input.value), gesture); });
  input.addEventListener("dblclick", () => {
    input.value = String(usual);
    show();
    use(usual, { step: null });
  });
  row.append(title, input, shown);
  return { row, name: title, input, set(value) { if (!busy()) { input.value = String(Math.round(value)); show(); } } };
}

export interface ColorRow { row: HTMLElement; name: HTMLElement; set(value: string | null, palette: string[]): void }
/** The poster's own colors first, then any other color. */
export function colorRow(name: string, none: string | null, use: (hex: string | null, gesture: Gesture) => void): ColorRow {
  const row = make("div", "color-row");
  const title = make("span", "", name);
  const list = make("div", "swatches");
  row.setAttribute("role", "group");
  const input = make("input");
  input.type = "color";
  const busy = gestures(input, (gesture) => use(input.value.toUpperCase(), gesture));
  let known = "";
  row.append(title, list);
  return {
    row, name: title,
    set(value, palette) {
      row.setAttribute("aria-label", title.textContent!);
      input.setAttribute("aria-label", `${title.textContent}: another color`);
      input.title = "Another color";
      const key = palette.join();
      if (key !== known || !list.childElementCount) {
        known = key;
        list.replaceChildren(...(none ? [null, ...palette] : palette).map((hex) => {
          const swatch = button("", () => use(hex, { step: null }), hex ? "swatch" : "swatch none");
          if (hex) swatch.style.background = hex;
          swatch.title = hex ?? none!;
          swatch.dataset.color = hex ?? "";
          swatch.setAttribute("aria-label", `${title.textContent}: ${hex ?? none}`);
          return swatch;
        }), input);
      }
      for (const swatch of list.querySelectorAll<HTMLElement>(".swatch")) swatch.setAttribute("aria-pressed", String(swatch.dataset.color === (value ?? "").toUpperCase()));
      if (value && !busy()) input.value = value.toLowerCase();
    },
  };
}
