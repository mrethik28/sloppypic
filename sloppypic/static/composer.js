(() => {
  "use strict";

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
    for (const control of $("previews").querySelectorAll("button, select")) {
      control.disabled = sending;
    }
  }

  // Images

  function addFiles(files) {
    say("");
    if (sending) return;
    for (const file of files) {
      const problem = Images.problem(file);
      if (images.length >= Images.MAX) {
        say(`You can add ${Images.MAX} images at most.`);
        break;
      }
      if (problem) say(problem);
      else addImage(file);
    }
  }

  function addImage(file, role = "auto") {
    const item = { file, id: null, role: Images.roleSelect(file.name, role, true) };
    const element = Images.preview(file, () => {
      images = images.filter((other) => other !== item);
      Images.discard(element);
      if (item.id) {
        fetch(`/api/uploads/${item.id}`, { method: "DELETE", headers: { "X-CSRF-Token": csrf } });
      }
      request.focus();
    });
    element.append(item.role);
    $("previews").append(element);
    images.push(item);
  }

  Images.receive(form, addFiles);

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

  async function saveDraft() {
    // Safari's private windows can't keep a File, but they can keep its bytes.
    const files = await Promise.all(
      images.map(async ({ file, role }) => ({
        name: file.name,
        type: file.type,
        role: role.value,
        bytes: await file.arrayBuffer(),
      })),
    );
    await drafts("readwrite", (store) =>
      store.put(
        {
          text: request.value,
          style: chosen().value,
          audience: audience.value,
          files,
        },
        "waiting",
      ),
    );
  }

  async function restoreDraft() {
    const draft = await drafts("readonly", (store) => store.get("waiting"));
    if (!draft || request.value) return;
    request.value = draft.text;
    for (const one of draft.files) {
      const older = one instanceof File; // saved before images had roles
      addImage(older ? one : new File([one.bytes], one.name, { type: one.type }), one.role);
    }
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
          roles: Object.fromEntries(images.map((item) => [item.id, item.role.value])),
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
