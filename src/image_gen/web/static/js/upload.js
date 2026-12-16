import { csrfToken, errorMessage } from "./api.js";
import { t } from "./i18n.js";

const ALLOWED = ["image/png", "image/jpeg", "image/webp"];

export function initUpload() {
  const form = document.getElementById("job-form");
  if (!form) return;
  const input = document.getElementById("image");
  const preview = document.getElementById("preview");
  const errorBox = document.getElementById("form-error");
  const submit = document.getElementById("submit-button");
  const maxBytes = Number(form.dataset.maxBytes);
  const maxMb = form.dataset.maxMb;
  let objectUrl = null;

  const showError = (message) => {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  };

  function checkFile(file) {
    if (!ALLOWED.includes(file.type)) return t("form.error.type");
    if (file.size > maxBytes) return t("form.error.size", { max_mb: maxMb });
    return "";
  }

  function showPreview(file) {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    const problem = checkFile(file);
    showError(problem);
    if (problem) {
      preview.hidden = true;
      return;
    }
    objectUrl = URL.createObjectURL(file);
    preview.src = objectUrl;
    preview.hidden = false;
  }

  if (input) {
    input.addEventListener("change", () => {
      if (input.files && input.files[0]) showPreview(input.files[0]);
    });
    const zone = document.getElementById("image-field");
    zone.addEventListener("dragover", (event) => event.preventDefault());
    zone.addEventListener("drop", (event) => {
      event.preventDefault();
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files[0]) {
        input.files = files;
        showPreview(files[0]);
      }
    });
  }

  // Mode toggle: "edit an image" needs a source; "generate from text" hides it and
  // swaps the megapixels field for the aspect picker.
  const modeOf = () => form.querySelector('input[name="mode"]:checked')?.value ?? "edit";
  const syncMode = () => {
    const t2i = modeOf() === "t2i";
    form.querySelectorAll("[data-mode]").forEach((el) => {
      el.hidden = el.dataset.mode === "t2i" ? !t2i : t2i;
    });
  };
  form.querySelectorAll('input[name="mode"]').forEach((radio) =>
    radio.addEventListener("change", syncMode),
  );
  syncMode();

  // The negative prompt only works at CFG > 1: say so for presets where it does not.
  const hint = document.querySelector("[data-negative-hint]");
  const syncNegativeHint = () => {
    const chosen = form.querySelector('input[name="speed"]:checked');
    hint.hidden = !chosen || chosen.dataset.negativeEffective === "true";
  };
  form.querySelectorAll('input[name="speed"]').forEach((radio) =>
    radio.addEventListener("change", syncNegativeHint),
  );
  syncNegativeHint();

  form.querySelectorAll("[data-stepper] button").forEach((button) =>
    button.addEventListener("click", () => {
      const field = document.getElementById("attempts");
      const next = Number(field.value || 1) + Number(button.dataset.step);
      field.value = String(Math.min(Number(field.max), Math.max(Number(field.min), next)));
    }),
  );

  // Live footer summary: the selected speed's label, the variant count and a
  // warm-number estimate ("Balanced · 2 variants · ~52 s"). The warm seconds
  // come from the radio's data attributes (one per mode); all text from i18n.
  const summary = document.getElementById("form-summary");
  const attempts = document.getElementById("attempts");
  const syncSummary = () => {
    if (!summary) return;
    const speed = form.querySelector('input[name="speed"]:checked');
    const label = speed?.closest(".preset")?.querySelector(".preset-name")?.textContent?.trim() ?? "";
    const n = Math.max(1, Number(attempts?.value) || 1);
    const warm = Number(speed?.dataset[modeOf() === "t2i" ? "warmT2i" : "warm"] || 0);
    const parts = [label, t(n === 1 ? "form.variant_one" : "form.variant_many", { n })];
    if (warm > 0) parts.push(t("form.summary_seconds", { s: Math.round(warm * n) }));
    summary.textContent = parts.filter(Boolean).join(" · ");
  };
  form.querySelectorAll('input[name="speed"]').forEach((radio) =>
    radio.addEventListener("change", syncSummary),
  );
  form.querySelectorAll('input[name="mode"]').forEach((radio) =>
    radio.addEventListener("change", syncSummary),
  );
  attempts?.addEventListener("input", syncSummary);
  syncSummary();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const hasSourceRef = form.querySelector('input[name="source_ref"]') !== null;
    if (
      modeOf() !== "t2i" &&
      !hasSourceRef &&
      !(input.files && input.files[0])
    ) {
      return showError(t("form.error.no_image"));
    }
    if (!hasSourceRef && modeOf() !== "t2i" && input.files && input.files[0]) {
      const problem = checkFile(input.files[0]);
      if (problem) return showError(problem);
    }
    if (!form.prompt.value.trim()) return showError(t("form.error.no_prompt"));
    showError("");
    submit.disabled = true;
    submit.textContent = t("form.submitting");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { Accept: "application/json", "X-CSRF-Token": csrfToken() },
        credentials: "same-origin",
      });
      if (response.redirected) {
        window.location.href = response.url;
        return;
      }
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      showError(errorMessage({ data, status: response.status }));
    } catch {
      showError(t("form.error.network"));
    }
    submit.disabled = false;
    submit.textContent = t("form.submit").replace("…", "");
  });
}
