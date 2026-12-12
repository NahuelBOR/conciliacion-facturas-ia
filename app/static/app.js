"use strict";

for (const row of document.querySelectorAll("tr[data-href]")) {
  row.addEventListener("click", (event) => {
    if (!event.target.closest("a, button, input") && !window.getSelection().toString()) {
      window.location.assign(row.dataset.href);
    }
  });
}

for (const zone of document.querySelectorAll("[data-drop]")) {
  const input = zone.querySelector("input");
  const selection = zone.querySelector("[data-selection]");
  const refresh = () => {
    const file = input.files[0];
    input.setCustomValidity(file?.size > 5 * 1024 * 1024 ? "El PDF supera los 5 MB." : "");
    const size = file && new Intl.NumberFormat("es-AR", { maximumFractionDigits: 1 }).format(file.size / 1024);
    selection.textContent = file ? file.name + " · " + size + " KB" : "Arrastrá el PDF acá";
  };
  input.addEventListener("change", refresh);
  for (const event of ["dragenter", "dragover"]) {
    zone.addEventListener(event, (e) => {
      e.preventDefault();
      zone.classList.add("is-dragging");
    });
  }
  zone.addEventListener("dragleave", (e) => {
    if (!zone.contains(e.relatedTarget)) zone.classList.remove("is-dragging");
  });
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("is-dragging");
    if (e.dataTransfer.files.length === 1) {
      input.files = e.dataTransfer.files;
      refresh();
      input.reportValidity();
    }
  });
}

const addRow = document.querySelector("[data-add-row]");
if (addRow) {
  const list = document.querySelector("[data-rows]");
  const template = document.querySelector("#line-template");
  addRow.hidden = false;
  addRow.disabled = list.children.length >= 120;
  addRow.addEventListener("click", () => {
    const index = list.children.length;
    const row = template.content.cloneNode(true);
    row.querySelector("legend").textContent = "Renglón " + (index + 1);
    for (const input of row.querySelectorAll("input")) {
      input.name = input.name.replace("INDEX", index);
    }
    list.append(row);
    list.lastElementChild.querySelector("input").focus();
    addRow.disabled = list.children.length >= 120;
  });
}

const detail = document.querySelector("[data-detail]");
if (detail) {
  const info = new Map(Array.from(detail.querySelectorAll("[data-doc-meta]"), (element) => [
    element.dataset.docMeta, element.dataset,
  ]));
  const query = new URLSearchParams(location.search);
  let kind = detail.dataset.initialKind;
  let page = Number(query.get("page")) || 1;
  const selection = Object.fromEntries(Array.from(info, ([key]) => [key, 1]));
  const base = location.pathname;
  const tabs = document.querySelector("[data-mobile-tabs]");
  const steps = detail.querySelectorAll("[data-step]");
  const controls = detail.querySelectorAll("[data-document]");
  const frame = detail.querySelector("[data-preview]");
  const filename = detail.querySelector("[data-filename]");
  const message = detail.querySelector("[data-preview-message]");
  const excerpt = detail.querySelector("[data-page-text]");
  const viewer = detail.querySelector("#documento");

  function choosePane(pane) {
    detail.dataset.pane = pane;
    for (const tab of tabs.querySelectorAll("button")) {
      tab.setAttribute("aria-pressed", String(tab.dataset.pane === pane));
    }
  }

  function href(doc, current) {
    return base + "?doc=" + doc + "&page=" + current + "#documento";
  }

  function select(doc, number, jump = false, update = true) {
    const meta = info.get(doc);
    if (!meta || !frame) return;
    kind = doc;
    const count = Number(meta.pages);
    page = Math.min(Math.max(number, 1), count);
    selection[kind] = page;
    detail.querySelector("[data-page-count]").textContent = page + " / " + count;
    detail.querySelector("[data-download]").href = base + "/documentos/" + kind + "/original";
    filename.textContent = meta.name + " · " + meta.size;
    const src = base + "/documentos/" + kind + "/paginas/" + page + ".png?rev=" + meta.rev;
    frame.alt = (kind === "order" ? "Orden" : "Factura") + ", página " + page;
    frame.hidden = Boolean(meta.error && !meta.error.includes("texto seleccionable"));
    message.hidden = !frame.hidden;
    message.textContent = meta.error || "No se pudo mostrar esta página.";
    if (!frame.hidden && frame.getAttribute("src") !== src) frame.src = src;
    const text = detail.querySelector("[data-text='" + kind + "-" + page + "']");
    excerpt.hidden = !text;
    excerpt.querySelector("pre").textContent = text?.content.textContent || "";
    for (const control of controls) {
      const active = control.dataset.document === kind;
      control.classList.toggle("selected", active);
      control.toggleAttribute("aria-current", active);
      if (active) control.setAttribute("aria-current", "true");
    }
    for (const step of steps) {
      const next = page + Number(step.dataset.step);
      if (next > 0 && next <= count) {
        step.href = href(kind, next);
        step.removeAttribute("aria-disabled");
      } else {
        step.removeAttribute("href");
        step.setAttribute("aria-disabled", "true");
      }
    }
    if (update) history.replaceState(null, "", href(kind, page));
    choosePane("documento");
    if (jump) {
      detail.querySelector("[data-pdf-canvas]").scrollTop = 0;
      viewer.scrollIntoView({ block: "nearest" });
      viewer.setAttribute("tabindex", "-1");
      viewer.focus({ preventScroll: true });
    }
  }

  if (frame) {
    frame.addEventListener("error", () => {
      frame.hidden = true;
      message.hidden = false;
    });
    select(kind, page, false, false);
    if (frame.complete && !frame.naturalWidth && frame.hasAttribute("src")) {
      frame.dispatchEvent(new Event("error"));
    }
  }
  tabs.hidden = false;
  choosePane(location.hash === "#documento" ? "documento" : "revision");
  for (const tab of tabs.querySelectorAll("button")) {
    tab.addEventListener("click", () => choosePane(tab.dataset.pane));
  }
  detail.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest("[data-evidence], [data-document], [data-step]");
    if (!link || link.getAttribute("aria-disabled") === "true") return;
    event.preventDefault();
    if (link.dataset.evidence !== undefined) {
      select(link.dataset.doc, Number(link.dataset.page), true);
    } else if (link.dataset.document) {
      select(link.dataset.document, selection[link.dataset.document]);
    } else {
      select(kind, page + Number(link.dataset.step));
    }
  });
}

const processing = document.querySelector("[data-processing]");
if (processing) {
  const poll = async () => {
    try {
      const response = await fetch(processing.dataset.processing);
      if (response.ok) {
        const data = await response.json();
        if (data.status !== "pending" && data.status !== "running") {
          window.location.reload();
          return;
        }
        processing.querySelector("[data-status]").textContent = data.label;
        processing.querySelector("[data-stage]").textContent = data.stage || "Esperando al trabajador local";
      }
    } catch {
      processing.querySelector("[data-stage]").textContent = "Reconectando con el trabajador local…";
    }
    window.setTimeout(poll, 900);
  };
  window.setTimeout(poll, 500);
}
