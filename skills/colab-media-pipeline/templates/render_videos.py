"""Frozen image-to-video rendering engine template for Colab (L4 24GB & A100 40GB).

Customize the FIXED STUDIO PARAMETERS and `load_pipeline()` once per project,
verify with 1 clip, then FREEZE this file. Agents must only edit `tasks.json`.
"""

import json
import os
import random
from pathlib import Path

import torch
from PIL import Image

# ================= FIXED STUDIO PARAMETERS (FREEZE AFTER SETUP) =================
MODEL_ID = "REPLACE_WITH_YOUR_I2V_MODEL_ID"  # e.g. Wan-AI/Wan2.1-I2V-14B-480P-Diffusers
FPS = 16
NUM_FRAMES = 49       # Lock duration/frame count for consistent pacing
STEPS = 30
GUIDANCE_SCALE = 5.0
MOTION_SUFFIX = ", smooth cinematic camera motion, consistent lighting, film grain"
NEGATIVE_PROMPT = "blurry, flickering, morphing face, distorted anatomy, watermark"
# ================================================================================

TASKS_PATH = Path(os.environ.get("PIPELINE_TASKS", "/content/tasks.json"))
OUTPUT_DIR = Path(os.environ.get("PIPELINE_OUTPUT_DIR", "/content/outputs"))


def detect_gpu_profile() -> tuple[str, float]:
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU not available in this Colab session.")
    vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
    profile = "A100" if vram_gb >= 35.0 else "L4"
    print(f"[render_videos] Detected GPU VRAM: {vram_gb:.1f} GB -> profile={profile}", flush=True)
    return profile, vram_gb


def load_pipeline(profile: str):
    """Bind your chosen I2V pipeline once and freeze."""
    from diffusers import WanImageToVideoPipeline  # Replace with your I2V pipeline class

    kwargs = {"torch_dtype": torch.bfloat16}
    hf_token = os.environ.get("HF_TOKEN")
    if hf_token:
        kwargs["token"] = hf_token

    pipe = WanImageToVideoPipeline.from_pretrained(MODEL_ID, **kwargs)
    if profile == "A100":
        pipe.enable_model_cpu_offload()
    else:
        pipe.enable_sequential_cpu_offload()
    if hasattr(pipe, "vae"):
        if hasattr(pipe.vae, "enable_tiling"):
            pipe.vae.enable_tiling()
        if hasattr(pipe.vae, "enable_slicing"):
            pipe.vae.enable_slicing()
    return pipe


def main() -> None:
    from diffusers.utils import export_to_video

    profile, _ = detect_gpu_profile()
    with TASKS_PATH.open("r", encoding="utf-8") as f:
        jobs = json.load(f).get("videos", [])

    if not jobs:
        print("[render_videos] No video jobs found in tasks.json.", flush=True)
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    pipe = load_pipeline(profile)

    for job in jobs:
        shot_id = job["id"]
        out_path = OUTPUT_DIR / f"{shot_id}.mp4"
        meta_path = OUTPUT_DIR / f"{shot_id}.meta.json"

        if out_path.exists() and not job.get("overwrite", False):
            print(f"[Skip] {out_path} already exists (set overwrite=true to re-render)", flush=True)
            continue

        rel_img = job["image"].replace("\\", "/").lstrip("/")
        img_path = Path("/content") / rel_img
        if not img_path.exists():
            raise FileNotFoundError(f"Missing uploaded input image: {img_path}")

        init_image = Image.open(img_path).convert("RGB")
        seed = int(job["seed"]) if job.get("seed") is not None else random.randint(1, 2**31 - 1)
        generator = torch.Generator(device="cpu").manual_seed(seed)
        full_prompt = job["prompt"].rstrip() + MOTION_SUFFIX

        frames = pipe(
            image=init_image,
            prompt=full_prompt,
            negative_prompt=NEGATIVE_PROMPT,
            num_frames=NUM_FRAMES,
            num_inference_steps=STEPS,
            guidance_scale=GUIDANCE_SCALE,
            generator=generator,
        ).frames[0]

        export_to_video(frames, str(out_path), fps=FPS)

        meta = {
            "id": shot_id,
            "model_id": MODEL_ID,
            "gpu_profile": profile,
            "seed": seed,
            "fps": FPS,
            "num_frames": NUM_FRAMES,
            "steps": STEPS,
            "source_image": job["image"],
            "prompt": job["prompt"],
            "full_prompt": full_prompt,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Done] {out_path} (seed={seed})", flush=True)


if __name__ == "__main__":
    main()
