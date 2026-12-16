from __future__ import annotations

import json
from pathlib import Path

import pytest

from image_gen.backends.workflow import (
    build_t2i_workflow,
    build_workflow,
    find_node,
    load_template,
    template_sha256,
    validate_graph,
)
from image_gen.errors import BackendError
from image_gen.presets import LoraSpec

TEMPLATE = Path(__file__).resolve().parents[2] / "workflows" / "image-edit.json"
T2I_TEMPLATE = Path(__file__).resolve().parents[2] / "workflows" / "t2i.json"
LORA = LoraSpec(name="x-lora.safetensors", strength=0.8)


def build(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "source_filename": "job1-source.png",
        "prompt": "add a bright red hat",
        "negative": None,
        "seed": 1234,
        "steps": 8,
        "cfg": 1.0,
        "lora": LORA,
        "shift": 3.1,
        "megapixels": 1.5,
        "filename_prefix": "image-gen/job1/a1",
        "template": TEMPLATE,
    }
    kwargs.update(overrides)
    return build_workflow(**kwargs)  # type: ignore[arg-type]  # dict of test kwargs


def inputs(wf: dict[str, object], title: str) -> dict[str, object]:
    node = wf[find_node(wf, title)]
    assert isinstance(node, dict)
    return node["inputs"]  # type: ignore[no-any-return]  # test helper over untyped JSON


def test_all_inputs_are_patched() -> None:
    wf = build(negative="blurry")
    assert inputs(wf, "Source image")["image"] == "job1-source.png"
    assert inputs(wf, "Prompt")["prompt"] == "add a bright red hat"
    assert inputs(wf, "Negative")["prompt"] == "blurry"
    sampler = inputs(wf, "Sampler")
    assert (sampler["seed"], sampler["steps"], sampler["cfg"]) == (1234, 8, 1.0)
    assert inputs(wf, "Size")["megapixels"] == 1.5
    assert inputs(wf, "Save")["filename_prefix"] == "image-gen/job1/a1"
    assert inputs(wf, "Shift")["shift"] == 3.1
    lightning = inputs(wf, "Lightning")
    assert lightning["lora_name"] == "x-lora.safetensors"
    assert lightning["strength_model"] == 0.8


def test_negative_none_becomes_empty_string() -> None:
    assert inputs(build(negative=None), "Negative")["prompt"] == ""


def test_template_seed_is_never_used() -> None:
    template_seed = inputs(load_template(TEMPLATE), "Sampler")["seed"]
    assert template_seed == 42
    assert inputs(build(seed=7), "Sampler")["seed"] == 7


def test_no_lora_rewires_the_graph_and_stays_valid() -> None:
    wf = build(lora=None)
    assert "2" not in wf  # the Lightning node is gone
    assert inputs(wf, "Shift")["model"] == ["1", 0]
    validate_graph(wf)


def test_graph_is_valid_with_lora() -> None:
    validate_graph(build())


def test_each_build_is_a_fresh_object_graph() -> None:
    a, b = build(), build()
    assert a == b
    assert a is not b
    assert a["12"] is not b["12"]
    inputs(a, "Prompt")["prompt"] = "MUTATED"
    assert inputs(b, "Prompt")["prompt"] == "add a bright red hat"
    assert inputs(build(), "Prompt")["prompt"] == "add a bright red hat"


def test_template_is_reread_from_disk_every_time(tmp_path: Path) -> None:
    path = tmp_path / "wf.json"
    raw = json.loads(TEMPLATE.read_text())
    path.write_text(json.dumps(raw))
    first = build(template=path)
    raw["13"]["_meta"]["title"] = "Decode"
    raw["8"]["inputs"]["resolution_steps"] = 64
    path.write_text(json.dumps(raw))
    second = build(template=path)
    assert inputs(first, "Size")["resolution_steps"] == 16
    assert inputs(second, "Size")["resolution_steps"] == 64


def test_find_node_requires_exactly_one_match() -> None:
    wf = load_template(TEMPLATE)
    assert find_node(wf, "Prompt") == "9"
    with pytest.raises(BackendError):
        find_node(wf, "Nope")
    wf["99"] = {"class_type": "X", "_meta": {"title": "Prompt"}, "inputs": {}}
    with pytest.raises(BackendError):
        find_node(wf, "Prompt")


def test_validate_graph_detects_dangling_link() -> None:
    wf = build()
    inputs(wf, "Sampler")["model"] = ["404", 0]
    with pytest.raises(BackendError):
        validate_graph(wf)


def test_template_sha256_is_stable() -> None:
    assert template_sha256(TEMPLATE) == template_sha256(TEMPLATE)
    assert len(template_sha256(TEMPLATE)) == 64


def build_t2i(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "prompt": "a lighthouse in a storm",
        "negative": None,
        "seed": 4321,
        "steps": 8,
        "cfg": 1.0,
        "lora": LORA,
        "shift": 3.1,
        "width": 1664,
        "height": 928,
        "filename_prefix": "image-gen/job1/a1",
        "template": T2I_TEMPLATE,
    }
    kwargs.update(overrides)
    return build_t2i_workflow(**kwargs)  # type: ignore[arg-type]  # dict of test kwargs


def test_t2i_all_inputs_are_patched() -> None:
    wf = build_t2i(negative="blurry")
    assert inputs(wf, "Prompt")["text"] == "a lighthouse in a storm"
    assert inputs(wf, "Negative")["text"] == "blurry"
    sampler = inputs(wf, "Sampler")
    assert (sampler["seed"], sampler["steps"], sampler["cfg"]) == (4321, 8, 1.0)
    size = inputs(wf, "Size")
    assert (size["width"], size["height"]) == (1664, 928)
    assert inputs(wf, "Save")["filename_prefix"] == "image-gen/job1/a1"
    assert inputs(wf, "Shift")["shift"] == 3.1
    lightning = inputs(wf, "Lightning")
    assert lightning["lora_name"] == "x-lora.safetensors"
    assert lightning["strength_model"] == 0.8


def test_t2i_has_no_source_image_node() -> None:
    wf = build_t2i()
    class_types = {str(n.get("class_type")) for n in wf.values() if isinstance(n, dict)}
    assert "TextEncodeQwenImageEditPlus" not in class_types


def test_t2i_no_lora_rewires_the_graph_and_stays_valid() -> None:
    wf = build_t2i(lora=None)
    assert "2" not in wf  # the Lightning node is gone
    assert inputs(wf, "Shift")["model"] == ["1", 0]
    validate_graph(wf)


def test_t2i_graph_is_valid() -> None:
    validate_graph(build_t2i())
