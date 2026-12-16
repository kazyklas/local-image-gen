# Security policy

## Supported versions

Only the latest release (and `main`) receives security fixes. The project is pre-1.0.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately to the maintainer, Tomas Klas:

* use GitHub's private vulnerability reporting for this repository
  (Security tab, "Report a vulnerability"), or
* contact the maintainer privately through the contact details on his GitHub profile
  (<https://github.com/kazyklas>).

Include what you found, how to reproduce it, the version (shown in the page header and in
`/healthz`) and your setup (Podman version, bundled or external ComfyUI, `AUTH_TOKEN` set or not).
You will get an acknowledgement within a few days; this is a hobby-scale open-source project, so
please allow reasonable time for a fix. Credit is given in the changelog unless you prefer not.

## Scope and threat model

image-gen is meant for **one person or a small trusted group on a private machine or network**.

In scope: authentication and session handling, CSRF, upload handling (type, size, decompression
bombs), path traversal, anything that makes the app serve or delete files it should not, secrets
leaking into logs, images, URLs or responses, and unsafe defaults.

Out of scope (known and documented):

* Running the app on the open internet without `AUTH_TOKEN` and TLS in front. The README says not
  to; the UI warns when the app is reachable beyond localhost without a token.
* Exposing ComfyUI beyond localhost. It has no authentication of its own. The compose file never
  publishes it (the optional override binds `127.0.0.1` only).
* `ISOLATION=restart` mounts the container engine socket into the app container. That is
  root-equivalent on the host by design and is an explicit opt-in.
* Everything inside ComfyUI, its custom nodes and the model files (report those upstream).

## What the app does to protect you

Single shared token with constant-time comparison; login cookie holds an HMAC derived from the
token, never the token; CSRF token plus `Origin` check on every state-changing request; strict
Content-Security-Policy with no inline scripts or styles; uploads validated by content, size and
pixel count; only job ids and a fixed list of file names are served; rate limits on submissions and
login attempts; secrets redacted from logs; containers run as a non-root user; base images and
GitHub Actions are pinned by digest or commit; dependencies are scanned in CI.

## Handling secrets

`AUTH_TOKEN` and `HF_TOKEN` are read from the environment (or `AUTH_TOKEN_FILE`) and are never part
of the image, the compose file, the repository or the logs. If you believe a token leaked, change it
and restart the app; changing `AUTH_TOKEN` signs every browser out.
