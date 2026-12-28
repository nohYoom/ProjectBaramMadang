// Minimal rich-text editor: contenteditable + execCommand (prototype-grade,
// no build step, works offline). The server sanitizes everything on save.
const editor = document.getElementById("editor");
const status = document.getElementById("save-status");
const imageInput = document.getElementById("image-input");
const CSRF = document.querySelector('meta[name="csrf-token"]').content;
let savedRange = null;
let pendingPlacement = "img-full";
let saveTimer = null;

document.execCommand("defaultParagraphSeparator", false, "p");

function rememberSelection() {
  const sel = window.getSelection();
  if (sel.rangeCount && editor.contains(sel.anchorNode)) {
    savedRange = sel.getRangeAt(0).cloneRange();
  }
}
editor.addEventListener("keyup", rememberSelection);
editor.addEventListener("mouseup", rememberSelection);

function restoreSelection() {
  editor.focus();
  if (savedRange) {
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(savedRange);
  }
}

document.querySelectorAll("#toolbar button").forEach((btn) => {
  btn.addEventListener("mousedown", (e) => e.preventDefault()); // keep selection
  btn.addEventListener("click", () => {
    if (btn.dataset.cmd) {
      restoreSelection();
      document.execCommand(btn.dataset.cmd, false, null);
    } else if (btn.dataset.block) {
      restoreSelection();
      document.execCommand("formatBlock", false, btn.dataset.block);
    } else if (btn.dataset.image) {
      rememberSelection();
      pendingPlacement = btn.dataset.image;
      imageInput.click();
    }
    queueSave();
  });
});

document.getElementById("link-btn").addEventListener("click", () => {
  const url = prompt("Link URL:");
  if (url) {
    restoreSelection();
    document.execCommand("createLink", false, url);
    queueSave();
  }
});

imageInput.addEventListener("change", async () => {
  const file = imageInput.files[0];
  imageInput.value = "";
  if (!file) return;
  status.textContent = "Uploading image…";
  const form = new FormData();
  form.append("image", file);
  const res = await fetch(`/upload-image/${window.MEDIA_ID}`, { method: "POST", body: form, headers: { "X-CSRFToken": CSRF } });
  const data = await res.json();
  if (!res.ok) {
    status.textContent = "Upload failed: " + (data.error || res.status);
    return;
  }
  const caption = prompt("Caption (optional):") || "";
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
  restoreSelection();
  document.execCommand("insertHTML", false,
    `<figure class="${pendingPlacement}"><img src="${data.url}" alt="${esc(caption)}">` +
    (caption ? `<figcaption>${esc(caption)}</figcaption>` : "") +
    `</figure><p><br></p>`);
  queueSave();
});

async function save() {
  status.textContent = "Saving…";
  const res = await fetch(`/save/${window.MEDIA_ID}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRFToken": CSRF },
    body: JSON.stringify({
      title: document.getElementById("title").value,
      author: document.getElementById("author").value,
      category: document.getElementById("category").value,
      publication_date: document.getElementById("date").value,
      status: document.getElementById("published").checked ? "published" : "draft",
      body: editor.innerHTML,
    }),
  });
  const data = await res.json();
  status.textContent = res.ok ? `Saved ${data.saved_at}` : "Save failed";
}

function queueSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 1200);
}

editor.addEventListener("input", queueSave);
document.querySelectorAll(".editor-meta input").forEach((el) =>
  el.addEventListener("input", queueSave));
