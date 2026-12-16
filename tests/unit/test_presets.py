from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from image_gen.models_manifest import load_manifest
from image_gen.presets import PresetFile, load_presets

ROOT = Path(__file__).resolve().parents[2]


def test_shipped_presets_validate() -> None:
    data = load_presets(ROOT / "presets.yaml")
    assert set(data.presets) == {"fast", "balanced", "quality"}
    assert data.default == "balanced"
    assert data.presets["balanced"].steps == 8
    assert data.presets["quality"].lora is None


def test_shipped_presets_are_verified_only_with_real_measurements() -> None:
    for name, preset in load_presets(ROOT / "presets.yaml").presets.items():
        assert (preset.measured is not None) == preset.verified, name
        if preset.measured is not None:  # numbers from docs/BACKENDS.md
            assert (
                preset.measured.seconds_warm is not None
                and preset.measured.seconds_cold is not None
            )
            assert 0 < preset.measured.seconds_warm < preset.measured.seconds_cold, name
            assert preset.measured.peak_vram_mb is not None and preset.measured.peak_vram_mb < 16384
            assert preset.measured.comfy_version and preset.measured.date
            assert preset.measured.seconds_cold < preset.timeout_s, f"{name}: timeout too tight"


def test_presets_get_slower_from_fast_to_quality() -> None:
    presets = load_presets(ROOT / "presets.yaml").presets
    warm: list[float] = []
    for name in ("fast", "balanced", "quality"):
        measured = presets[name].measured
        assert measured is not None and measured.seconds_warm is not None
        warm.append(measured.seconds_warm)
    assert warm == sorted(warm)


def test_presets_reference_known_lora_files() -> None:
    manifest = load_manifest(ROOT / "models.json")
    lora_files = {f.filename for f in manifest.files if f.loader.node == "LoraLoaderModelOnly"}
    for name, preset in load_presets(ROOT / "presets.yaml").presets.items():
        if preset.lora is not None:
            assert preset.lora.name in lora_files, name


def test_unknown_keys_are_refused(tmp_path: Path) -> None:
    raw = yaml.safe_load((ROOT / "presets.yaml").read_text())
    raw["presets"]["fast"]["stepz"] = 3
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValidationError):
        load_presets(path)


def test_default_must_exist() -> None:
    with pytest.raises(ValidationError):
        PresetFile.model_validate(
            {
                "default": "nope",
                "presets": {"a": {"label": "A", "steps": 1, "cfg": 1.0, "timeout_s": 5}},
            }
        )


def test_verified_requires_measurement() -> None:
    with pytest.raises(ValidationError):
        PresetFile.model_validate(
            {
                "default": "a",
                "presets": {
                    "a": {"label": "A", "steps": 1, "cfg": 1.0, "timeout_s": 5, "verified": True}
                },
            }
        )


def test_verified_with_measurement_is_accepted() -> None:
    data = PresetFile.model_validate(
        {
            "default": "a",
            "presets": {
                "a": {
                    "label": "A",
                    "steps": 1,
                    "cfg": 1.0,
                    "timeout_s": 5,
                    "verified": True,
                    "measured": {"seconds_warm": 4.2, "peak_vram_mb": 9000},
                }
            },
        }
    )
    assert data.presets["a"].measured is not None


def test_manifest_matches_pinned_node_and_sizes() -> None:
    manifest = load_manifest(ROOT / "models.json")
    assert manifest.comfyui_gguf.commit == "6ea2651e7df66d7585f6ffee804b20e92fb38b8a"
    required = manifest.required()
    assert len(required) == 4
    assert sum(f.size for f in required) == 23_330_915_654
    assert all(f.sha256 for f in manifest.files)
    assert [f.id for f in manifest.files if f.optional] == ["unet-t2i", "lora-t2i", "lora-4step"]
