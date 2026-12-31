// What both chat bars share: which images they take, how these arrive, and what an image is for.
window.Images = (() => {
  "use strict";

  const TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/svg+xml"]);
  const ROLES = { auto: "Host decides", use: "In the poster", inspire: "Only inspiration" };
  const MAX = 12;
  const CROSS =
    '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 7 10 10M17 7 7 17"/></svg>';

  /** Why this file can't be used, or nothing. */
  function problem(file) {
    if (!TYPES.has(file.type)) return `${file.name}: use a PNG, JPEG, WebP or SVG image.`;
    if (file.size > 20 * 1024 * 1024) return `${file.name}: the image must be smaller than 20 MB.`;
    return "";
  }

  /** Takes images from the button, the clipboard, and files dropped anywhere on the page. */
  function receive(bar, add) {
    const button = document.getElementById("attach");
    const input = document.getElementById("files");
    let ours = false; // a picture dragged from this page also counts as a file
    const files = (event) => !ours && !bar.hidden && event.dataTransfer.types.includes("Files");
    button.addEventListener("click", () => input.click());
    input.addEventListener("change", () => {
      add([...input.files]);
      input.value = "";
    });
    document.addEventListener("paste", (event) => {
      if (bar.hidden || !event.clipboardData.files.length) return;
      event.preventDefault();
      add([...event.clipboardData.files]);
    });
    document.addEventListener("dragstart", () => (ours = true));
    document.addEventListener("dragend", () => (ours = false));
    document.addEventListener("dragover", (event) => {
      if (!files(event)) return;
      event.preventDefault();
      bar.classList.add("dropping");
    });
    document.addEventListener("dragleave", (event) => {
      if (!event.relatedTarget) bar.classList.remove("dropping");
    });
    document.addEventListener("drop", (event) => {
      if (!files(event)) return;
      event.preventDefault();
      bar.classList.remove("dropping");
      add([...event.dataTransfer.files]);
    });
  }

  /** A thumbnail with a button to take it away. */
  function preview(file, remove) {
    const element = document.createElement("li");
    const picture = document.createElement("img");
    picture.src = URL.createObjectURL(file);
    picture.alt = file.name;
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-label", `Remove ${file.name}`);
    button.innerHTML = CROSS;
    button.addEventListener("click", remove);
    element.append(picture, button);
    return element;
  }

  function discard(element) {
    URL.revokeObjectURL(element.querySelector("img").src);
    element.remove();
  }

  /** The choice what an image is for. The Host can decide only before the work starts. */
  function roleSelect(name, role, hostDecides = role === "auto") {
    const select = document.createElement("select");
    select.className = "role";
    select.setAttribute("aria-label", `What ${name} is for`);
    for (const [value, label] of Object.entries(ROLES)) {
      if (value === "auto" && !hostDecides) continue;
      select.add(new Option(label, value, value === role, value === role));
    }
    return select;
  }

  return { MAX, problem, receive, preview, discard, roleSelect };
})();
