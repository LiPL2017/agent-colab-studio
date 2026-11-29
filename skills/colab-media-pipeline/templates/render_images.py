"""Frozen image rendering engine template for Colab (L4 24GB & A100 40GB).

Customize the FIXED STUDIO PARAMETERS and `load_pipeline()` once per project,
verify with 1 shot, then FREEZE this file. Agents must only edit `tasks.json`.
"""

import json
import os
import random
from pathlib import Path

import torch

# ================= FIXED STUDIO PARAMETERS (FREEZE AFTER SETUP) =================
MODEL_ID = "REPLACE_WITH_YOUR_IMAGE_MODEL_ID"  # e.g. black-forest-labs/FLUX.1-dev
WIDTH = 1280
HEIGHT = 720
STEPS = 28
GUIDANCE_SCALE = 3.5
STYLE_SUFFIX = (
    ", cinematic film still, shot on ARRI Alexa, anamorphic lens, "
    "35mm film grain, moody cinematic lighting"
)
NEGATIVE_PROMPT = ""  # Used only by models that accept negative_prompt
# ================================================================================

TASKS_PATH = Path(os.environ.get("PIPELINE_TASKS", "/content/tasks.json"))
OUTPUT_DIR = Path(os.environ.get("PIPELINE_OUTPUT_DIR", "/content/outputs"))


def detect_gpu_profile() -> tuple[str, float]:
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU not available in this Colab session.")
    vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
    profile = "A100" if vram_gb >= 35.0 else "L4"
    print(f"[render_images] Detected GPU VRAM: {vram_gb:.1f} GB -> profile={profile}", flush=True)
    return profile, vram_gb


def load_pipeline(profile: str):
    """Bind your chosen diffusers/custom pipeline once and freeze.

    - profile == 'A100' (>=35GB): full bf16 / fast GPU placement.
    - profile == 'L4' (<35GB): enable quantization + CPU offload + VAE tiling.
    """
    from diffusers import FluxPipeline  # Replace with your model's pipeline class

    kwargs = {"torch_dtype": torch.bfloat16}
    hf_token = os.environ.get("HF_TOKEN")
    if hf_token:
        kwargs["token"] = hf_token

    pipe = FluxPipeline.from_pretrained(MODEL_ID, **kwargs)
    if profile == "A100":
        pipe.to("cuda")
    else:
        pipe.enable_model_cpu_offload()
        if hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
            pipe.vae.enable_tiling()
    return pipe


def main() -> None:
    profile, _ = detect_gpu_profile()
    with TASKS_PATH.open("r", encoding="utf-8") as f:
        jobs = json.load(f).get("images", [])

    if not jobs:
        print("[render_images] No image jobs found in tasks.json.", flush=True)
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    pipe = load_pipeline(profile)

    for job in jobs:
        shot_id = job["id"]
        out_path = OUTPUT_DIR / f"{shot_id}.png"
        meta_path = OUTPUT_DIR / f"{shot_id}.meta.json"

        if out_path.exists() and not job.get("overwrite", False):
            print(f"[Skip] {out_path} already exists (set overwrite=true to re-render)", flush=True)
            continue

        seed = int(job["seed"]) if job.get("seed") is not None else random.randint(1, 2**31 - 1)
        generator = torch.Generator(device="cpu").manual_seed(seed)
        full_prompt = job["prompt"].rstrip() + STYLE_SUFFIX

        call_kwargs = {
            "prompt": full_prompt,
            "width": WIDTH,
            "height": HEIGHT,
            "num_inference_steps": STEPS,
            "guidance_scale": GUIDANCE_SCALE,
            "generator": generator,
        }
        if NEGATIVE_PROMPT:
            call_kwargs["negative_prompt"] = NEGATIVE_PROMPT

        image = pipe(**call_kwargs).images[0]
        image.save(out_path)

        meta = {
            "id": shot_id,
            "model_id": MODEL_ID,
            "gpu_profile": profile,
            "seed": seed,
            "width": WIDTH,
            "height": HEIGHT,
            "steps": STEPS,
            "guidance_scale": GUIDANCE_SCALE,
            "prompt": job["prompt"],
            "full_prompt": full_prompt,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Done] {out_path} (seed={seed})", flush=True)


if __name__ == "__main__":
    main()
