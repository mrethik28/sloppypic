(() => {
  "use strict";

  const MAX_FILES = 5;
  const MAX_BYTES = 10 * 1024 * 1024;
  const TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
  const $ = (id) => document.getElementById(id);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const form = $("composer");
  const signedIn = form.dataset.signedIn === "true";
  const request = $("request");
  const send = $("send");
  const message = $("message");
  const menu = $("style-menu");
  const styleButton = $("style-button");
  let images = [];
  let sending = false;

  function say(text) {
    message.hidden = !text;
    message.textContent = text;
    if (text.includes("API key")) {
      const link = document.createElement("a");
      link.href = "/settings";
      link.textContent = "Open Settings";
      message.append(" ", link);
    }
  }

  function refresh() {
    request.style.height = "auto";
    request.style.height = `${request.scrollHeight}px`;
    send.disabled = sending || !request.value.trim();
  }

  // Images

  function addFiles(files) {
    say("");
    for (const file of files) {
      if (images.length >= MAX_FILES) {
        say("You can add 5 images at most.");
        break;
      }
      if (!TYPES.has(file.type)) say(`${file.name}: use a PNG, JPEG or WebP image.`);
      else if (file.size > MAX_BYTES) say(`${file.name}: the image must be smaller than 10 MB.`);
      else addImage(file);
    }
  }

  function addImage(file) {
    const item = { file, id: null };
    const url = URL.createObjectURL(file);
    const element = document.createElement("li");
    const picture = document.createElement("img");
    picture.src = url;
    picture.alt = file.name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.setAttribute("aria-label", `Remove ${file.name}`);
    remove.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m7 7 10 10M17 7 7 17"/></svg>';
    remove.addEventListener("click", () => {
      if (sending) return;
      images = images.filter((other) => other !== item);
      element.remove();
      URL.revokeObjectURL(url);
      if (item.id) {
        fetch(`/api/uploads/${item.id}`, { method: "DELETE", headers: { "X-CSRF-Token": csrf } });
      }
      request.focus();
    });
    element.append(picture, remove);
    $("previews").append(element);
    images.push(item);
  }

  $("attach").addEventListener("click", () => $("files").click());
  $("files").addEventListener("change", (event) => {
    addFiles(event.target.files);
    event.target.value = "";
  });
  document.addEventListener("paste", (event) => {
    if (!event.clipboardData.files.length) return;
    event.preventDefault();
    addFiles(event.clipboardData.files);
  });
  document.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    form.classList.add("dropping");
  });
  document.addEventListener("dragleave", (event) => {
    if (!event.relatedTarget) form.classList.remove("dropping");
  });
  document.addEventListener("drop", (event) => {
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    form.classList.remove("dropping");
    addFiles(event.dataTransfer.files);
  });

  // Audience

  const audience = $("audience");
  const audienceMenu = $("audience-menu");
  const audienceButton = $("audience-button");

  function toggleAudience(open) {
    audienceMenu.hidden = !open;
    audienceButton.setAttribute("aria-expanded", String(open));
    if (open) audience.focus();
  }

  function showAudience() {
    $("audience-label").textContent = audience.value.trim() || "Audience";
  }

  audienceButton.addEventListener("click", () => toggleAudience(audienceMenu.hidden));
  audience.addEventListener("input", showAudience);
  audience.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" && event.key !== "Enter") return;
    event.preventDefault();
    if (event.isComposing || event.keyCode === 229) return;
    toggleAudience(false);
    (event.key === "Enter" ? request : audienceButton).focus();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!event.target.closest(".audience-picker")) toggleAudience(false);
  });
  audienceMenu.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !event.relatedTarget.closest(".audience-picker")) {
      toggleAudience(false);
    }
  });

  // Style menu

  const chosen = () => menu.querySelector("input:checked");

  function toggleMenu(open) {
    menu.hidden = !open;
    styleButton.setAttribute("aria-expanded", String(open));
    if (open) chosen().focus();
  }

  function showStyle() {
    $("style-label").textContent = chosen().dataset.label;
  }

  styleButton.addEventListener("click", () => toggleMenu(menu.hidden));
  menu.addEventListener("change", showStyle);
  // A pointer click chooses and closes. Arrow keys only move, so the menu stays open.
  menu.addEventListener("click", (event) => {
    if (event.target.matches("input") && event.detail > 0) toggleMenu(false);
  });
  menu.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" && event.key !== "Enter") return;
    event.preventDefault();
    toggleMenu(false);
    styleButton.focus();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!menu.hidden && !event.target.closest(".style-picker")) toggleMenu(false);
  });
  menu.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !event.relatedTarget.closest(".style-picker")) toggleMenu(false);
  });

  // A visitor writes first and signs in later. The draft, images included, waits in the browser.

  function drafts(mode, action) {
    return new Promise((resolve, reject) => {
      const opening = indexedDB.open("sloppypic", 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore("drafts");
      opening.onerror = () => reject(opening.error);
      opening.onsuccess = () => {
        const transaction = opening.result.transaction("drafts", mode);
        const result = action(transaction.objectStore("drafts"));
        transaction.oncomplete = () => {
          opening.result.close();
          resolve(result.result);
        };
        transaction.onerror = () => reject(transaction.error);
      };
    });
  }

  const saveDraft = () =>
    drafts("readwrite", (store) =>
      store.put(
        {
          text: request.value,
          style: chosen().value,
          audience: audience.value,
          files: images.map((item) => item.file),
        },
        "waiting",
      ),
    );

  async function restoreDraft() {
    const draft = await drafts("readonly", (store) => store.get("waiting"));
    if (!draft || request.value) return;
    request.value = draft.text;
    draft.files.forEach(addImage);
    const style = [...menu.querySelectorAll("input")].find((input) => input.value === draft.style);
    if (style) style.checked = true;
    showStyle();
    audience.value = draft.audience || "";
    showAudience();
    refresh();
  }

  // Sending

  async function call(url, options) {
    const response = await fetch(url, {
      method: "POST",
      ...options,
      headers: { "X-CSRF-Token": csrf, ...options.headers },
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(
        typeof body.detail === "string" ? body.detail : "Something went wrong. Please try again.",
      );
    }
    return body;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (sending || !request.value.trim()) return;
    sending = true;
    say("");
    refresh();
    try {
      if (!signedIn) {
        await saveDraft();
        location.href = "/register";
        return;
      }
      for (const item of images) {
        if (item.id) continue;
        const body = new FormData();
        body.append("file", item.file);
        item.id = (await call("/api/uploads", { body })).id;
      }
      const project = await call("/api/projects", {
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          request: request.value.trim(),
          style: chosen().value,
          audience: audience.value.trim(),
          upload_ids: images.map((item) => item.id),
        }),
      });
      await drafts("readwrite", (store) => store.delete("waiting")).catch(() => {});
      location.href = `/projects/${project.id}`;
    } catch (error) {
      say(error.message);
      sending = false;
      refresh();
    }
  });

  request.addEventListener("input", refresh);
  request.addEventListener("keydown", (event) => {
    // On a phone, Enter makes a new line. There, the button sends.
    if (event.key !== "Enter" || event.shiftKey || matchMedia("(pointer: coarse)").matches) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) form.requestSubmit();
  });
  // Restores the button when the browser returns to this page from its cache.
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) sending = false;
    showStyle();
    showAudience();
    refresh();
  });

  // The designers read along: their eyes follow the pointer, or the text as it grows.

  const crew = [...form.querySelectorAll(".avatar")];

  function look(x, y) {
    for (const avatar of crew) {
      const box = avatar.getBoundingClientRect();
      const dx = x - (box.left + box.width / 2);
      const dy = y - (box.top + box.height / 2);
      const distance = Math.hypot(dx, dy) || 1;
      const reach = Math.min(4, distance / 30);
      avatar.querySelector(".pupils").style.transform =
        `translate(${(dx / distance) * reach}px, ${(dy / distance) * reach}px)`;
    }
  }

  document.addEventListener("pointermove", (event) => look(event.clientX, event.clientY), {
    passive: true,
  });
  request.addEventListener("input", () => {
    const box = request.getBoundingClientRect();
    const line = request.value.slice(0, request.selectionEnd).split("\n").pop().length;
    look(box.left + ((line * 9) % box.width), box.bottom);
  });

  if (signedIn) restoreDraft().catch(() => {});
  refresh();
})();
