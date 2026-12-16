import { errorMessage, post } from "./api.js";
import { t } from "./i18n.js";

export function initHistory() {
  document.querySelectorAll("[data-delete-job]").forEach((button) =>
    button.addEventListener("click", async () => {
      if (!window.confirm(button.dataset.confirm)) return;
      button.disabled = true;
      const result = await post(`/jobs/${button.dataset.deleteJob}/delete`);
      if (result.ok) {
        window.location.reload();
      } else {
        button.disabled = false;
        window.alert(t("job.action_failed", { message: errorMessage(result) }));
      }
    }),
  );
}
