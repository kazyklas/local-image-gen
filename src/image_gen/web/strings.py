"""All user-visible UI strings live here (English). To add a language, add a dictionary with
exactly the same keys (a test compares key sets) and pick it per request in `web.routes`."""

from __future__ import annotations

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        # navigation / chrome
        "nav.new": "New edit",
        "nav.history": "History",
        "nav.skip": "Skip to content",
        "nav.logout": "Sign out",
        "app.name": "image-gen",
        "footer.tag": "Self-hosted image editing and text-to-image.",
        "chip.mode.edit": "Edit",
        "chip.mode.t2i": "Text-to-image",
        # page headers: mono eyebrow chip + one-line muted subtitle
        "header.eyebrow.index": "New job",
        "header.eyebrow.job": "Job",
        "header.eyebrow.history": "History",
        "header.eyebrow.login": "Secure",
        "header.eyebrow.error": "Error",
        "header.sub.index": (
            "Upload a picture and describe the change, or generate from text. Runs on your GPU."
        ),
        "header.sub.job": "Live status, variants and settings for this run.",
        "header.sub.history": "Every job you have run, newest first.",
        "header.sub.login": "Enter the access token to continue.",
        # start page form
        "form.drop": "Drop an image or choose a file",
        "form.max_chip": "max {max_mb} MB",
        "form.speed_per": "/ image",
        "form.speed_first": "first ~{cold} s",
        # the live summary in the form footer (assembled in upload.js)
        "form.variant_one": "{n} variant",
        "form.variant_many": "{n} variants",
        "form.summary_seconds": "~{s} s",
        # job page
        "job.attempt_short": "V{n}",
        "job.label.mode": "Mode",
        "job.label.variants": "Variants",
        "job.label.seed": "Seed",
        "job.label.created": "Created",
        "job.label.job": "Job id",
        # history
        "history.maintenance": "Maintenance",
        "history.delete_short": "Delete",
        "banner.mock": "MOCK BACKEND: images are fake, no GPU is used.",
        "banner.not_ready": "Not ready. Generating would fail:",
        "banner.no_auth": (
            "No authentication is set and the app is reachable beyond this machine. "
            "Anyone who can open this page can use it. Set AUTH_TOKEN."
        ),
        "banner.warnings": "Warnings:",
        # upload form
        "form.title": "Edit an image",
        "form.mode": "Mode",
        "form.mode.edit": "Edit an image",
        "form.mode.t2i": "Generate from text",
        "form.t2i_hint": "No source image: the model paints one from your prompt.",
        "form.t2i_unavailable": (
            "Text-to-image is unavailable: its model files are not installed. "
            "See the README ('Models and licences') for how to download them."
        ),
        "form.aspect": "Format",
        "form.image": "Image (PNG, JPEG or WebP)",
        "form.image_hint": "Up to {max_mb} MB. The original is kept untouched.",
        "form.preview_alt": "Preview of the selected image",
        "form.source_from_result": "Using result {n} of an earlier job as the source image.",
        "form.change_source": "Choose a different image",
        "form.prompt": "What should change?",
        "form.prompt_hint": "Describe the edit as an instruction, e.g. “add a bright red hat”.",
        "form.negative": "Avoid (optional)",
        "form.negative_ineffective": (
            "This speed setting runs at CFG 1.0, where the negative prompt has no effect."
        ),
        "form.speed": "Speed",
        "form.speed_seconds": "about {warm} s per image, first one about {cold} s",
        "form.speed_unmeasured": "not measured yet",
        "form.attempts": "Variants",
        "form.attempts_hint": "Each variant uses a different seed.",
        "form.seed": "Seed (optional)",
        "form.seed_hint": "Leave blank for a random seed; it is shown afterwards.",
        "form.megapixels": "Output size (megapixels)",
        "form.submit": "Generate",
        "form.submitting": "Uploading…",
        "form.error.type": "Please choose a PNG, JPEG or WebP image.",
        "form.error.size": "That file is larger than {max_mb} MB.",
        "form.error.no_image": "Please choose an image first.",
        "form.error.no_prompt": "Please describe the edit.",
        "form.error.network": "Could not reach the server. Try again.",
        # job page
        "job.title": "Job",
        "job.status.queued": "Queued",
        "job.status.running": "Running",
        "job.status.done": "Done",
        "job.status.partial": "Finished with errors",
        "job.status.failed": "Failed",
        "job.status.cancelled": "Cancelled",
        "job.status.interrupted": "Interrupted",
        "job.queue_position": "Position in the queue: {position}",
        "job.running_now": "Running now",
        "job.attempt": "Variant {n}",
        "job.attempt.pending": "Waiting",
        "job.attempt.running": "Generating… {step}/{total}",
        "job.attempt.starting": "Starting…",
        "job.attempt.waiting_backend": "ComfyUI is busy with other work; waiting ({seconds} s)…",
        "job.attempt.failed": "Failed: {message}",
        "job.attempt.cancelled": "Cancelled",
        "job.attempt.interrupted": "Interrupted by a restart",
        "job.seed": "Seed {seed}",
        "job.cancel": "Cancel",
        "job.retry": "Retry failed variants",
        "job.delete": "Delete job",
        "job.delete_confirm": "Delete this job and all its images? This cannot be undone.",
        "job.reuse": "Reuse settings",
        "job.prompt": "Prompt",
        "job.negative": "Avoid",
        "job.preset": "Speed",
        "job.original": "Original",
        "job.open_result": "Open variant {n} of {total} in the viewer",
        "job.connection_lost": "Connection lost. Reconnecting…",
        "job.action_failed": "That did not work: {message}",
        "job.warnings": "Notes about this run",
        # history
        "history.title": "History",
        "history.empty": "Nothing here yet. Your finished edits will appear in this list.",
        "history.page": "Page {page} of {pages}",
        "history.prev": "Newer",
        "history.next": "Older",
        "history.disk": "Using {used} for {count} jobs. {free} free on this volume.",
        "history.clear_title": "Clear old history",
        "history.clear_days": "Delete jobs older than (days)",
        "history.clear_confirm": "I understand this permanently deletes those jobs.",
        "history.clear_button": "Delete old jobs",
        "history.cleared": "Deleted {count} job(s).",
        "history.open": "Open job",
        "history.results": "{count} result(s)",
        # lightbox
        "lightbox.title": "Image viewer",
        "lightbox.close": "Close",
        "lightbox.prev": "Previous image",
        "lightbox.next": "Next image",
        "lightbox.counter": "{n} / {total}",
        "lightbox.compare_toggle": "Show original",
        "lightbox.compare_hold": "Hold to compare",
        "lightbox.showing_original": "Original",
        "lightbox.showing_result": "Result {n}",
        "lightbox.download": "Download",
        "lightbox.use_as_source": "Use as new source",
        "lightbox.reuse": "Reuse settings",
        "lightbox.delete": "Delete job",
        "lightbox.alt": "{prompt} (result {n} of {total})",
        "lightbox.alt_original": "Original image",
        "lightbox.keys": "Keys: left and right arrows, Space to compare, Escape to close.",
        # errors / login
        "error.title": "Something went wrong",
        "error.back": "Back to start",
        "error.404": "That page or job does not exist.",
        "error.413": "That upload is too large.",
        "error.415": "That file type is not supported.",
        "error.429": "Too many requests. Wait a moment and try again.",
        "error.503": "The service is not ready. Check the status banner on the start page.",
        "error.generic": "The request could not be completed.",
        "login.title": "Sign in",
        "login.token": "Access token",
        "login.submit": "Sign in",
        "login.error": "That token is not correct.",
    }
}


def translate(lang: str, key: str, **values: object) -> str:
    table = STRINGS.get(lang) or STRINGS["en"]
    template = table.get(key, STRINGS["en"][key])
    return template.format(**values) if values else template
