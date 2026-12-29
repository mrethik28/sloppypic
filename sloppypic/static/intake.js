(() => {
  "use strict";

  const MAX_FILES = 5;
  const MAX_BYTES = 10 * 1024 * 1024;
  const TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const form = document.querySelector("#intake-form");
  const picker = document.querySelector("#file-input");
  const dropZone = document.querySelector("#drop-zone");
  const previews = document.querySelector("#previews");
  const submit = document.querySelector("#submit");
  const message = document.querySelector("#message");
  const style = document.querySelector("#style");
  const uploads = [];
  let pending = 0;
  let submitted = false;

  const errorText = async (response, fallback) => {
    try {
      const body = await response.json();
      return body.detail || fallback;
    } catch {
      return fallback;
    }
  };

  function requestText() {
    const parts = [document.querySelector("#request").value.trim()];
    const details = [
      ["Purpose or audience", "purpose"],
      ["Required text", "required-text"],
      ["Date and place", "date-place"],
      ["Tone", "tone"],
    ];
    for (const [label, id] of details) {
      const value = document.getElementById(id).value.trim();
      if (value) parts.push(`${label}: ${value}`);
    }
    return parts.join("\n");
  }

  function review() {
    const text = requestText();
    document.querySelector("#summary").textContent = text || "Your request will appear here as you type.";
    const references = uploads.length ? `${uploads.length} reference image${uploads.length === 1 ? "" : "s"}` : "No reference images";
    const styleName = style.selectedOptions[0].textContent;
    document.querySelector("#review-meta").textContent = `${references} · ${styleName}`;
    const suits = style.selectedOptions[0].dataset.suits;
    document.querySelector("#style-note").textContent = suits ? `Best suited to ${suits}` : "Three posters, three distinct visual approaches.";
    submit.disabled = submitted || pending > 0 || uploads.some((item) => item.error);
  }

  async function removeUpload(item) {
    const index = uploads.indexOf(item);
    if (index !== -1) uploads.splice(index, 1);
    item.element.remove();
    URL.revokeObjectURL(item.url);
    if (item.id) {
      const response = await fetch(`/api/uploads/${item.id}`, {
        method: "DELETE",
        headers: { "X-CSRF-Token": csrf },
      });
      if (!response.ok && response.status !== 404) {
        message.textContent = "The image was removed here, but its temporary upload could not be deleted.";
      }
    }
    review();
  }

  function addPreview(item) {
    const li = document.createElement("li");
    const image = document.createElement("img");
    image.src = item.url;
    image.alt = "Reference image preview";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.setAttribute("aria-label", "Remove reference image");
    remove.textContent = "×";
    remove.addEventListener("click", () => removeUpload(item));
    const state = document.createElement("span");
    state.className = "upload-state";
    state.textContent = "Uploading…";
    li.append(image, remove, state);
    item.element = li;
    item.state = state;
    previews.append(li);
  }

  async function send(item) {
    pending += 1;
    review();
    const body = new FormData();
    body.append("file", item.file);
    try {
      const response = await fetch("/api/uploads", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf },
        body,
      });
      if (!response.ok) throw new Error(await errorText(response, "The image could not be uploaded."));
      if (!uploads.includes(item)) {
        const uploaded = await response.json();
        item.id = uploaded.id;
        await removeUpload(item);
        return;
      }
      item.id = (await response.json()).id;
      item.state.textContent = "Ready";
    } catch (error) {
      item.error = true;
      item.state.textContent = "Failed";
      message.textContent = error.message;
    } finally {
      pending -= 1;
      review();
    }
  }

  function addFiles(files) {
    message.textContent = "";
    for (const file of files) {
      if (uploads.length >= MAX_FILES) {
        message.textContent = "You can attach at most five images.";
        break;
      }
      // Some browsers do not supply a MIME type. The server checks the bytes.
      if ((file.type && !TYPES.has(file.type)) || file.size > MAX_BYTES || file.size === 0) {
        message.textContent = `${file.name}: use a non-empty PNG, JPEG, or WebP no larger than 10 MB.`;
        continue;
      }
      const item = { file, url: URL.createObjectURL(file), element: null, id: null, error: false };
      uploads.push(item);
      addPreview(item);
      send(item);
    }
    picker.value = "";
    review();
  }

  picker.addEventListener("change", () => addFiles(picker.files));
  for (const event of ["dragenter", "dragover"]) {
    dropZone.addEventListener(event, (e) => {
      e.preventDefault();
      dropZone.classList.add("dragging");
    });
  }
  for (const event of ["dragleave", "drop"]) {
    dropZone.addEventListener(event, (e) => {
      e.preventDefault();
      dropZone.classList.remove("dragging");
    });
  }
  dropZone.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));
  form.addEventListener("input", review);
  style.addEventListener("change", review);

  async function watchProject(id) {
    const state = document.querySelector("#job-state");
    const detail = document.querySelector("#job-detail");
    try {
      const response = await fetch(`/api/projects/${id}`);
      if (!response.ok) throw new Error(await errorText(response, "Could not read the job status."));
      const project = await response.json();
      state.textContent = project.status;
      if (project.error) detail.textContent = project.error;
      if (!["done", "complete", "completed", "error", "failed"].includes(project.status)) {
        window.setTimeout(() => watchProject(id), 1500);
      } else if (["done", "complete", "completed"].includes(project.status)) {
        detail.textContent = "Your posters are ready.";
      }
    } catch (error) {
      detail.textContent = `${error.message} Open the project to retry status updates.`;
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submitted || pending) return;
    message.textContent = "";
    const request = requestText();
    if (!request) {
      message.textContent = "Describe the poster first.";
      return;
    }
    submit.disabled = true;
    try {
      const response = await fetch("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ request, style: style.value, upload_ids: uploads.map((item) => item.id) }),
      });
      if (!response.ok) throw new Error(await errorText(response, "The studio could not start this job."));
      const project = await response.json();
      submitted = true;
      document.querySelector("#job").hidden = false;
      document.querySelector("#job-state").textContent = project.status || "queued";
      const link = document.querySelector("#job-link");
      link.href = `/projects/${project.id}`;
      link.textContent = "Open this project →";
      document.querySelector("#job").scrollIntoView({ behavior: "smooth", block: "nearest" });
      watchProject(project.id);
    } catch (error) {
      message.textContent = error.message;
      review();
    }
  });

  review();
})();
