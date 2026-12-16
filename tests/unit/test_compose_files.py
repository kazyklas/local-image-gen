from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!reset", lambda loader, node: None)


def load(name: str) -> dict[str, Any]:
    data = yaml.load((ROOT / name).read_text(), Loader=Loader)  # noqa: S506 - SafeLoader subclass
    assert isinstance(data, dict)
    return data


def test_services_and_profiles() -> None:
    services = load("compose.yaml")["services"]
    assert set(services) == {"app", "comfyui", "models"}
    assert "profiles" not in services["app"]  # always on
    assert services["comfyui"]["profiles"] == ["bundled"]
    assert services["models"]["profiles"] == ["tools"]  # never started by `up`
    assert services["models"]["restart"] == "no"


def test_app_is_published_on_loopback_by_default() -> None:
    ports = load("compose.yaml")["services"]["app"]["ports"]
    assert len(ports) == 1
    assert ports[0].startswith("${APP_PUBLISH_HOST:-127.0.0.1}:")
    assert ports[0].endswith(":8765")


def test_comfyui_is_never_published_by_the_main_file() -> None:
    assert "ports" not in load("compose.yaml")["services"]["comfyui"]


def test_comfy_publish_override_is_loopback_only() -> None:
    ports = load("compose.comfy-publish.yaml")["services"]["comfyui"]["ports"]
    assert ports == ["127.0.0.1:8188:8188"]


def test_app_restarts_and_reaches_the_host() -> None:
    app = load("compose.yaml")["services"]["app"]
    assert app["restart"] == "unless-stopped"
    # Podman adds host.containers.internal itself; a Docker-only mapping must not come back.
    assert "extra_hosts" not in app
    assert "host.docker.internal" not in (ROOT / ".env.example").read_text()


def test_images_are_pinned_by_digest_and_never_latest() -> None:
    compose_text = (ROOT / "compose.yaml").read_text()
    comfy_image = load("compose.yaml")["services"]["comfyui"]["image"]
    assert re.search(r"@sha256:[0-9a-f]{64}\}?$", comfy_image)
    assert ":latest" not in compose_text
    froms = re.findall(r"^FROM (\S+)", (ROOT / "Dockerfile").read_text(), flags=re.M)
    external = [f for f in froms if f not in {"base", "builder", "uv", "runtime", "bootstrap"}]
    assert external, "expected external base images"
    for ref in external:
        assert re.search(r"@sha256:[0-9a-f]{64}$", ref), f"{ref} is not pinned by digest"
        assert ":latest" not in ref


def test_comfy_image_default_matches_env_example() -> None:
    compose_image = load("compose.yaml")["services"]["comfyui"]["image"]
    env = (ROOT / ".env.example").read_text()
    digest = re.search(r"COMFY_IMAGE=(\S+)", env)
    assert digest is not None
    assert digest.group(1) in compose_image


def test_comfyui_flags_mirror_the_nix_module() -> None:
    comfy = load("compose.yaml")["services"]["comfyui"]
    assert comfy["shm_size"] == "8g"
    assert "--reserve-vram" in comfy["environment"]["CLI_ARGS"]
    mounted = {v.split(":")[1].split("/")[-1] for v in comfy["volumes"]}
    assert {"models", "input", "output", "custom_nodes", "user"} <= mounted
    assert comfy["devices"] == ["nvidia.com/gpu=all"]  # CDI, as the nix module does


def test_comfyui_gets_the_gpu_through_cdi() -> None:
    comfy = load("compose.yaml")["services"]["comfyui"]
    assert comfy["devices"] == ["nvidia.com/gpu=all"]
    assert "deploy" not in comfy  # no Docker-only GPU reservation
    assert not (ROOT / "compose.podman.yaml").exists()  # Podman is the default, not an override


def test_podman_only_tooling() -> None:
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(r"^COMPOSE \?= podman-compose$", makefile, re.M)
    assert "docker compose" not in makefile
    assert re.search(r"^export BUILDAH_FORMAT \?= docker$", makefile, re.M)  # keeps HEALTHCHECK
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        text = workflow.read_text()
        assert "docker/" not in text, workflow.name  # no docker/* actions
        assert "docker compose" not in text and "docker run" not in text, workflow.name


def test_overrides_do_not_repeat_list_items_of_the_base_file() -> None:
    # Compose appends list fields (security_opt, devices, ...) when merging files, and stricter
    # compose implementations reject the merged list when an item repeats.
    base = load("compose.yaml")["services"]
    for name in (
        "compose.comfy-publish.yaml",
        "compose.isolation.yaml",
        "compose.host-network.yaml",
    ):
        for service, override in (load(name).get("services") or {}).items():
            for key, value in (override or {}).items():
                if isinstance(value, list):
                    repeated = set(map(str, value)) & set(
                        map(str, base.get(service, {}).get(key) or [])
                    )
                    assert not repeated, f"{name}: {service}.{key} repeats {repeated}"


def test_isolation_override_is_opt_in_and_warns() -> None:
    text = (ROOT / "compose.isolation.yaml").read_text()
    assert "SECURITY WARNING" in text
    assert "ISOLATION" in text
    main = (ROOT / "compose.yaml").read_text()
    assert "container-engine.sock" not in main  # the socket is only mounted by the override
    assert "docker.sock" not in main
    assert "podman.sock" not in main


def test_no_secret_has_a_value_in_compose_or_env_example() -> None:
    for name in ("AUTH_TOKEN", "HF_TOKEN", "AUTH_TOKEN_FILE"):
        assert re.search(rf"^{name}=$", (ROOT / ".env.example").read_text(), flags=re.M), name
    compose = (ROOT / "compose.yaml").read_text()
    assert "AUTH_TOKEN: ${AUTH_TOKEN:-}" in compose
    assert "HF_TOKEN: ${HF_TOKEN:-}" in compose


def test_dockerfile_runs_as_non_root_with_healthcheck_and_no_models() -> None:
    text = (ROOT / "Dockerfile").read_text()
    runtime = text[text.rindex("AS runtime") :]
    assert "USER app" in runtime
    assert "HEALTHCHECK" in runtime
    assert "image_gen.healthcheck" in runtime
    assert ".gguf" not in text and ".safetensors" not in text
    assert "ARG HF_TOKEN" not in text and "ENV HF_TOKEN" not in text


def test_compose_keeps_the_host_user_for_the_writers() -> None:
    """Rootless Podman: without keep-id the app and the bootstrap cannot write the bind mounts."""
    services = load("compose.yaml")["services"]
    assert services["app"]["userns_mode"] == "keep-id"
    assert services["models"]["userns_mode"] == "keep-id"
    # podman-compose rejects a nested `x-podman:` mapping (it wants flat dotted keys)
    assert "x-podman" not in services["comfyui"]


def test_make_up_rebuilds_the_app_image() -> None:
    """A stale `image-gen:local` must not survive a source update."""
    makefile = (ROOT / "Makefile").read_text()
    assert re.search(r"^\t\$\(COMPOSE\) up -d --build$", makefile, re.M)


def test_dockerfile_tolerates_an_existing_group_id() -> None:
    """gid 100 (`users`, the NixOS default) already exists in the Debian base image."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert 'getent group "${PGID}"' in dockerfile
    assert "--non-unique" in dockerfile
