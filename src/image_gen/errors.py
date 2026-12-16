"""Error types shared across the app. Backends raise only `ImageGenError` subclasses."""

from __future__ import annotations


class ImageGenError(Exception):
    """Base class: a machine code, a user-facing message and a retry hint."""

    code: str = "internal_error"
    retryable: bool = False

    def __init__(self, user_message: str | None = None, *, detail: str | None = None) -> None:
        self.user_message = user_message or self.default_message()
        self.detail = detail
        super().__init__(self.user_message)

    @classmethod
    def default_message(cls) -> str:
        return "Something went wrong."


class BackendUnavailable(ImageGenError):
    code = "backend_unavailable"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return "The image backend (ComfyUI) is not reachable."


class BackendBusy(ImageGenError):
    code = "backend_busy"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return "ComfyUI is busy with jobs from another client. Try again later."


class BackendOOM(ImageGenError):
    code = "out_of_memory"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return (
            "The GPU ran out of memory. Close other GPU programs or lower the "
            "megapixel budget and try again."
        )


class BackendTimeout(ImageGenError):
    code = "attempt_timeout"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return "This attempt took too long and was stopped."


class VramNotReleased(ImageGenError):
    code = "vram_not_released"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return "GPU memory was not released before the job. Refusing to run on a dirty GPU."


class AttemptCancelled(ImageGenError):
    code = "cancelled"

    @classmethod
    def default_message(cls) -> str:
        return "Cancelled."


class InvalidInput(ImageGenError):
    """Rejected user input. `status_code` is the HTTP status to answer with."""

    code = "invalid_input"

    def __init__(
        self,
        user_message: str | None = None,
        *,
        status_code: int = 400,
        detail: str | None = None,
    ) -> None:
        super().__init__(user_message, detail=detail)
        self.status_code = status_code

    @classmethod
    def default_message(cls) -> str:
        return "The input was rejected."


class ModelMissing(ImageGenError):
    code = "model_missing"

    @classmethod
    def default_message(cls) -> str:
        return "A required model file or node is missing in ComfyUI. Run `make models`."


class JobNotFound(ImageGenError):
    code = "job_not_found"

    @classmethod
    def default_message(cls) -> str:
        return "That job does not exist."


class Conflict(ImageGenError):
    """The request is valid but not possible in the current state (HTTP 409)."""

    code = "conflict"

    @classmethod
    def default_message(cls) -> str:
        return "That action is not possible right now."


class QueueFull(ImageGenError):
    code = "queue_full"
    retryable = True

    @classmethod
    def default_message(cls) -> str:
        return "The job queue is full. Try again later."


class BackendError(ImageGenError):
    """ComfyUI answered, but not with a usable result (rejected workflow, bad output ...)."""

    code = "backend_error"

    @classmethod
    def default_message(cls) -> str:
        return "The image backend returned an unexpected error."


class Unauthorized(ImageGenError):
    code = "unauthorized"

    @classmethod
    def default_message(cls) -> str:
        return "Authentication required."


class Forbidden(ImageGenError):
    code = "forbidden"

    @classmethod
    def default_message(cls) -> str:
        return "This request was rejected (missing or invalid security token)."


class RateLimited(ImageGenError):
    code = "rate_limited"
    retryable = True

    def __init__(self, retry_after: int) -> None:
        super().__init__(detail=f"retry after {retry_after}s")
        self.retry_after = retry_after

    @classmethod
    def default_message(cls) -> str:
        return "Too many requests. Wait a moment and try again."
