@AGENTS.md

## Claude Code notes
- Keep `AGENTS.md` updated in the same commit as structural changes; run
  `scripts/check-agent-docs.sh` (also part of `make check` / `make ci`).
- Read the docs in `docs/` (DECISIONS.md, BACKENDS.md, ARCHITECTURE.md) before changing anything.
- On systems without `make` or a compose provider (e.g. NixOS): use
  `nix shell nixpkgs#gnumake nixpkgs#podman-compose`.
- The 16 GB GPU may be shared with a desktop session and other ComfyUI instances; always release
  VRAM (a second ComfyUI doing a cold model load drove free RAM to ~80 MiB once).
