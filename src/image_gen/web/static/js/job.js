import { errorMessage, post } from "./api.js";
import { t } from "./i18n.js";

const EVENTS = [
  "snapshot",
  "queued",
  "started",
  "attempt_started",
  "attempt_done",
  "attempt_failed",
  "job_done",
  "job_failed",
  "job_cancelled",
];
const TERMINAL = new Set(["job_done", "job_failed", "job_cancelled"]);
// Page-level statuses that mean "the run is over": the server ends the SSE
// stream right after them, so an "error" at that point is a normal close.
const FINISHED_PAGE = new Set(["done", "partial", "failed", "cancelled", "interrupted"]);

export function initJob() {
  const job = document.getElementById("job");
  if (!job) return;
  const id = job.dataset.job;
  const stateBox = document.getElementById("job-state");
  const message = document.getElementById("job-message");
  let source = null;

  const say = (text) => {
    message.textContent = text;
    message.hidden = !text;
  };

  async function refresh() {
    const response = await fetch(`/jobs/${id}/fragment`, { credentials: "same-origin" });
    if (!response.ok) return;
    stateBox.innerHTML = await response.text();
    const status = stateBox.querySelector("#job-status")?.dataset.status ?? "";
    job.dataset.status = status;
    job.setAttribute("aria-busy", status === "queued" || status === "running" ? "true" : "false");
  }

  function showProgress(data) {
    const item = stateBox.querySelector(`.attempt[data-n="${data.attempt}"]`);
    if (!item) return;
    const bar = item.querySelector("progress");
    const note = item.querySelector(".attempt-note");
    if (bar) bar.value = Math.round((data.step / data.total) * 100);
    if (note) note.textContent = t("job.attempt.running", { step: data.step, total: data.total });
  }

  function showWaiting(data) {
    const note = stateBox.querySelector(`.attempt[data-n="${data.attempt}"] .attempt-note`);
    if (!note) return;
    note.textContent =
      data.seconds_left > 0
        ? t("job.attempt.waiting_backend", { seconds: data.seconds_left })
        : t("job.attempt.starting");
  }

  function connect() {
    if (source) source.close();
    source = new EventSource(`/jobs/${id}/events`);
    source.addEventListener("open", () => say(""));
    source.addEventListener("progress", (event) => showProgress(JSON.parse(event.data)));
    source.addEventListener("waiting_backend", (event) => showWaiting(JSON.parse(event.data)));
    for (const type of EVENTS) {
      source.addEventListener(type, async () => {
        await refresh();
        if (TERMINAL.has(type)) {
          // The server closes the stream right after a terminal event; the browser may
          // fire "error" during the refresh above. Clear any stale notice and stop.
          say("");
          source.close();
        }
      });
    }
    source.addEventListener("error", async () => {
      if (source.readyState === EventSource.CLOSED) return;
      // The server closes the stream the moment a job finishes (subscribe()
      // sends the snapshot and stops), and the browser then retries. Only a
      // close while the job is still active is alarming: re-check the state
      // (this also refreshes the page), stop quietly once it is finished, and
      // claim a lost connection otherwise — the browser reconnects on its own.
      await refresh();
      const status = stateBox.querySelector("#job-status")?.dataset.status ?? "";
      if (FINISHED_PAGE.has(status)) {
        source.close();
        say("");
        return;
      }
      say(t("job.connection_lost"));
    });
  }

  stateBox.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "delete" && !window.confirm(button.dataset.confirm)) return;
    button.disabled = true;
    const result = await post(`/jobs/${id}/${action}`);
    if (!result.ok) {
      say(t("job.action_failed", { message: errorMessage(result) }));
      button.disabled = false;
      return;
    }
    say("");
    if (action === "delete") {
      window.location.href = "/history";
      return;
    }
    await refresh();
    if (action === "retry") connect();
  });

  if (job.dataset.status === "queued" || job.dataset.status === "running") connect();
}
