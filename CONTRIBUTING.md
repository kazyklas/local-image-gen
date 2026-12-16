# Contributing

Thanks for helping. This is a small project; a short, focused change with a test is the easiest
thing to review.

## Setup

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you) and `make`.
No GPU is needed for development: the mock backend and a fake ComfyUI cover everything except the
real model.

```bash
uv sync
make dev        # app on http://127.0.0.1:8765 with the mock backend
make ci         # lint (ruff, mypy --strict) + tests + repository checks
make test-e2e   # browser tests; E2E_CHROME=/path/to/chrome to use an installed browser
```

`make test-gpu` runs against a real ComfyUI and is manual only (never in CI).

## Rules

* Read [AGENTS.md](AGENTS.md): layout, commands, environment variables, conventions. It is the
  source of truth and is checked by `scripts/check-agent-docs.sh`: a new `make` target or a new
  variable in `.env.example` must be mentioned there, in the same commit.
* **Tests with the change.** A failing test blocks the change; do not skip or `xfail` to get green and
  do not loosen `mypy --strict`. Tests must not use the network or a GPU.
* **Clean context per run is a hard requirement.** No module-level mutable state in `backends/` or
  `jobs/`, no caching of prompts/images/results. The canary test (`tests/canary/`) must stay green.
* Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat(web): ...`, `fix(jobs): ...`; allowed scopes are in `scripts/check-commits.sh`).
* Never commit secrets, `.env`, model files or user images.
* UI text goes through `web/strings.py`; no inline `<script>`, `style=` or `on*=` (strict CSP).
* New behaviour that goes beyond the documented defaults gets a short entry in [docs/DECISIONS.md](docs/DECISIONS.md).

## Pull requests

Describe what changed and why, and paste the output of `make ci`. Screenshots help for UI changes
(`make screenshots` regenerates the README ones). By contributing you agree that your contribution
is licensed under the MIT licence.

## Security issues

Do not open a public issue; see [SECURITY.md](SECURITY.md).
