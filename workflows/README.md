# Workflows

`image-edit.json` is an API-format ComfyUI workflow for **Qwen-Image-Edit-2511**
(GGUF Q4_K_M + Lightning LoRA, loaded with the `ComfyUI-GGUF` custom node).
`t2i.json` is the same idea for **Qwen-Image-2512** text-to-image: no source image
(`EmptySD3LatentImage` sized by width/height from the aspect table in
`src/image_gen/jobs/models.py`), the optional Lightning LoRA for the base model is
`Qwen-Image-2512-Lightning`. It follows the ComfyUI 0.46 built-in 2512 template
(euler/simple sampler, shift 3.1); node titles follow the same contract as below.

**Attribution.** `image-edit.json` is copied unchanged from a NixOS ComfyUI deployment, as are
the ideas behind `src/image_gen/backends/workflow.py` and `comfyui.py`. JSON has no comments,
hence this note.

## Node-title contract

The backend addresses nodes by `_meta.title` (exactly one node per title) and patches them
for **every** attempt on a freshly parsed copy of the file:

| Title | Input patched |
|---|---|
| `Source image` | `image` (the per-job upload `<job_id>-source.png`) |
| `Prompt` | `prompt` |
| `Negative` | `prompt` (empty string when none) |
| `Sampler` | `seed`, `steps`, `cfg` (the template's seed 42 is never used) |
| `Size` | `megapixels` |
| `Save` | `filename_prefix` (`image-gen/<job_id>/a<attempt>`) |
| `Shift` | `shift` |
| `Lightning` | `lora_name`, `strength_model`; **removed and rewired** when a preset has no LoRA |

`t2i.json` uses the same titles except: `Prompt`/`Negative` patch `text` (plain
`CLIPTextEncode`), `Size` patches `width`/`height` instead of `megapixels`, and there
is no `Source image`. Keep these titles if you edit the workflows;
`tests/unit/test_workflow.py` enforces them.
