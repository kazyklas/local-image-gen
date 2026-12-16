"""Workflow graph construction (pure functions, no module-level state).

Attribution: the workflow `workflows/image-edit.json` and the ideas behind
`build_workflow` (address nodes by `_meta.title`, patch every input per run) come from
a NixOS ComfyUI deployment. See `workflows/README.md`.

Clean-context rule: the template is re-read from disk on every call, so every attempt gets
a brand-new object graph and nothing from a previous prompt can leak through shared objects.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from image_gen.errors import BackendError
from image_gen.presets import LoraSpec

Workflow = dict[str, Any]


def load_template(path: Path) -> Workflow:
    """Read and parse the template. Called for every attempt; never cached."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise BackendError("The workflow template is not a JSON object.")
    return data


def template_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_node(wf: Workflow, title: str) -> str:
    matches = [nid for nid, node in wf.items() if node.get("_meta", {}).get("title") == title]
    if len(matches) != 1:
        raise BackendError(
            f"The workflow template must contain exactly one node titled {title!r} "
            f"(found {len(matches)})."
        )
    return matches[0]


def validate_graph(wf: Workflow) -> None:
    """Every link `[node_id, index]` must point at an existing node."""
    for node_id, node in wf.items():
        for name, value in node.get("inputs", {}).items():
            if (
                isinstance(value, list)
                and len(value) == 2
                and isinstance(value[0], str)
                and isinstance(value[1], int)
                and value[0] not in wf
            ):
                raise BackendError(
                    f"Workflow node {node_id} input {name!r} links to missing node {value[0]}."
                )


def _remove_node_rewired(wf: Workflow, node_id: str) -> None:
    """Delete a pass-through node, connecting its consumers to its own model input."""
    upstream = wf[node_id]["inputs"]["model"]
    for other_id, node in wf.items():
        if other_id == node_id:
            continue
        for name, value in node.get("inputs", {}).items():
            if value == [node_id, 0]:
                node["inputs"][name] = list(upstream)
    del wf[node_id]


def build_workflow(
    *,
    source_filename: str,
    prompt: str,
    negative: str | None,
    seed: int,
    steps: int,
    cfg: float,
    lora: LoraSpec | None,
    shift: float,
    megapixels: float,
    filename_prefix: str,
    template: Path,
) -> Workflow:
    wf = load_template(template)

    def inputs(title: str) -> dict[str, Any]:
        node_inputs: dict[str, Any] = wf[find_node(wf, title)]["inputs"]
        return node_inputs

    inputs("Source image")["image"] = source_filename
    inputs("Prompt")["prompt"] = prompt
    inputs("Negative")["prompt"] = negative or ""
    sampler = inputs("Sampler")
    sampler["seed"] = seed
    sampler["steps"] = steps
    sampler["cfg"] = cfg
    inputs("Size")["megapixels"] = megapixels
    inputs("Save")["filename_prefix"] = filename_prefix
    inputs("Shift")["shift"] = shift
    if lora is None:
        _remove_node_rewired(wf, find_node(wf, "Lightning"))
    else:
        lightning = inputs("Lightning")
        lightning["lora_name"] = lora.name
        lightning["strength_model"] = lora.strength
    validate_graph(wf)
    return wf


def build_t2i_workflow(
    *,
    prompt: str,
    negative: str | None,
    seed: int,
    steps: int,
    cfg: float,
    lora: LoraSpec | None,
    shift: float,
    width: int,
    height: int,
    filename_prefix: str,
    template: Path,
) -> Workflow:
    """Text-to-image graph: no source image, the latent comes from EmptySD3LatentImage."""
    wf = load_template(template)

    def inputs(title: str) -> dict[str, Any]:
        node_inputs: dict[str, Any] = wf[find_node(wf, title)]["inputs"]
        return node_inputs

    inputs("Prompt")["text"] = prompt
    inputs("Negative")["text"] = negative or ""
    sampler = inputs("Sampler")
    sampler["seed"] = seed
    sampler["steps"] = steps
    sampler["cfg"] = cfg
    size = inputs("Size")
    size["width"] = width
    size["height"] = height
    inputs("Save")["filename_prefix"] = filename_prefix
    inputs("Shift")["shift"] = shift
    if lora is None:
        _remove_node_rewired(wf, find_node(wf, "Lightning"))
    else:
        lightning = inputs("Lightning")
        lightning["lora_name"] = lora.name
        lightning["strength_model"] = lora.strength
    validate_graph(wf)
    return wf
