"""Entry points for `python -m image_gen` (uvicorn)."""

from __future__ import annotations

import uvicorn

from image_gen.config import Settings


def main() -> None:
    settings = Settings()
    uvicorn.run(
        "image_gen.api.app:create_app",
        factory=True,
        host=settings.app_host,
        port=settings.app_port,
        log_config=None,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
