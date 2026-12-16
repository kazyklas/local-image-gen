import { errorMessage, post } from "./api.js";
import { t } from "./i18n.js";

const SWIPE_PX = 50;

export function initLightbox() {
  const dialog = document.getElementById("lightbox");
  if (!dialog) return;
  const image = document.getElementById("lb-image");
  const caption = document.getElementById("lb-caption");
  const counter = document.getElementById("lb-counter");
  const prev = document.getElementById("lb-prev");
  const next = document.getElementById("lb-next");
  const toggle = document.getElementById("lb-toggle");
  const hold = document.getElementById("lb-hold");
  const download = document.getElementById("lb-download");
  const useForm = document.getElementById("lb-use-form");
  const reuse = document.getElementById("lb-reuse");
  const del = document.getElementById("lb-delete");
  const stage = document.getElementById("lightbox-stage");

  let items = [];
  let index = 0;
  let context = {};
  let opener = null;
  let showOriginal = false;

  function render() {
    const item = items[index];
    const total = items.length;
    image.src = showOriginal ? context.source : item.url;
    image.alt = showOriginal
      ? t("lightbox.alt_original")
      : t("lightbox.alt", { prompt: context.prompt, n: index + 1, total });
    caption.textContent = showOriginal
      ? t("lightbox.showing_original")
      : t("lightbox.showing_result", { n: item.n });
    counter.textContent = t("lightbox.counter", { n: index + 1, total });
    download.href = `${item.url}?download=1`;
    useForm.action = `/jobs/${context.job}/use-as-source/${item.n}`;
    reuse.href = `/?reuse=${context.job}`;
    toggle.setAttribute("aria-pressed", String(showOriginal));
    prev.hidden = next.hidden = total < 2;
  }

  function go(delta) {
    index = (index + delta + items.length) % items.length;
    showOriginal = false;
    render();
  }

  function setOriginal(value) {
    if (showOriginal === value) return;
    showOriginal = value;
    render();
  }

  function open(anchor) {
    const gallery = anchor.closest("[data-gallery]");
    const anchors = [...gallery.querySelectorAll("[data-lightbox]")];
    items = anchors.map((a) => ({ url: a.getAttribute("href"), n: Number(a.dataset.n) }));
    context = {
      job: gallery.dataset.job,
      source: gallery.dataset.source,
      prompt: gallery.dataset.prompt,
    };
    index = anchors.indexOf(anchor);
    opener = anchor;
    showOriginal = false;
    // Jobs generated from text have no original to compare against.
    const canCompare = Boolean(context.source);
    toggle.hidden = hold.hidden = !canCompare;
    render();
    dialog.showModal();
  }

  document.addEventListener("click", (event) => {
    const anchor = event.target.closest("[data-lightbox]");
    if (!anchor) return;
    event.preventDefault();
    open(anchor);
  });

  prev.addEventListener("click", () => go(-1));
  next.addEventListener("click", () => go(1));
  toggle.addEventListener("click", () => setOriginal(!showOriginal));
  document.getElementById("lb-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    showOriginal = false;
    if (opener && document.contains(opener)) opener.focus();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });

  // Hold to compare: pointer (mouse/touch) and keyboard (Space on the button).
  hold.addEventListener("pointerdown", (event) => {
    hold.setPointerCapture(event.pointerId);
    setOriginal(true);
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    hold.addEventListener(type, () => setOriginal(false));
  }
  hold.addEventListener("keydown", (event) => {
    if (event.key === " " || event.key === "Enter") {
      event.preventDefault();
      if (!event.repeat) setOriginal(true);
    }
  });
  hold.addEventListener("keyup", (event) => {
    if (event.key === " " || event.key === "Enter") setOriginal(false);
  });

  // Focus trap: Tab wraps inside the dialog instead of reaching the page behind or the browser UI.
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const focusable = [...dialog.querySelectorAll("button, a[href], input, [tabindex]")].filter(
      (el) => !el.hidden && !el.disabled && el.getClientRects().length > 0,
    );
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || !dialog.contains(active))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (active === last || !dialog.contains(active))) {
      event.preventDefault();
      first.focus();
    }
  });

  dialog.addEventListener("keydown", (event) => {
    if (event.target === hold) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      go(-1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      go(1);
    } else if (
      event.key === " " &&
      !(event.target instanceof HTMLButtonElement) &&
      context.source
    ) {
      event.preventDefault();
      if (!event.repeat) setOriginal(true);
    }
  });
  dialog.addEventListener("keyup", (event) => {
    if (event.key === " " && !(event.target instanceof HTMLButtonElement) && context.source) {
      setOriginal(false);
    }
  });

  // Swipe (touch/pen/mouse drag) on the stage.
  let startX = null;
  stage.addEventListener("pointerdown", (event) => {
    if (event.target.closest("button")) return;
    startX = event.clientX;
  });
  stage.addEventListener("pointerup", (event) => {
    if (startX === null) return;
    const dx = event.clientX - startX;
    startX = null;
    if (Math.abs(dx) >= SWIPE_PX) go(dx > 0 ? -1 : 1);
  });
  stage.addEventListener("pointercancel", () => {
    startX = null;
  });

  del.addEventListener("click", async () => {
    if (!window.confirm(del.dataset.confirm)) return;
    const result = await post(`/jobs/${context.job}/delete`);
    if (result.ok) {
      window.location.href = "/history";
    } else {
      caption.textContent = t("job.action_failed", { message: errorMessage(result) });
    }
  });
}
