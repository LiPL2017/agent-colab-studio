r"""Frozen reference-based image editing / subject-swap engine (L4 24GB & A100 40GB).

Uses FLUX.1-Kontext-dev (requires local HF_TOKEN + accepted Hugging Face license).
Automatically supports both modes based on each task entry in `tasks.json`:
  1. Single-image edit: `image` only -> edits/replaces subject via prompt.
  2. Dual/multi-reference swap: `image` (target scene/pose) + `ref_image` / `ref_images`
     (new person/subject) -> builds a side-by-side reference canvas and guides Kontext
     to output a single clean 16:9 frame (no split-screen).

Customize FIXED STUDIO PARAMETERS once per project, test with 1 shot, then FREEZE.
Agents must only edit `tasks.json`.
"""

import json
import os
import random
from pathlib import Path

import torch
from PIL import Image

# ================= FIXED STUDIO PARAMETERS (FREEZE AFTER SETUP) =================
MODEL_ID = "black-forest-labs/FLUX.1-Kontext-dev"
WIDTH = 1280
HEIGHT = 720
STEPS = 28
GUIDANCE_SCALE = 2.5
STYLE_SUFFIX = (
    ", seamless photorealistic integration, consistent scene lighting and shadows, "
    "cinematic film still, shot on ARRI Alexa, 35mm film grain"
)
# ================================================================================

TASKS_PATH = Path(os.environ.get("PIPELINE_TASKS", "/content/tasks.json"))
OUTPUT_DIR = Path(os.environ.get("PIPELINE_OUTPUT_DIR", "/content/outputs"))


def detect_gpu_profile() -> tuple[str, float]:
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU not available in this Colab session.")
    vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
    profile = "A100" if vram_gb >= 35.0 else "L4"
    print(f"[render_image_edit] Detected GPU VRAM: {vram_gb:.1f} GB -> profile={profile}", flush=True)
    return profile, vram_gb


def load_pipeline(profile: str):
    from diffusers import FluxKontextPipeline

    kwargs = {"torch_dtype": torch.bfloat16}
    hf_token = os.environ.get("HF_TOKEN")
    if hf_token:
        kwargs["token"] = hf_token

    pipe = FluxKontextPipeline.from_pretrained(MODEL_ID, **kwargs)
    if profile == "A100":
        pipe.enable_model_cpu_offload()
    else:
        # L4 (24GB): sequential offload avoids OOM on ~23.8GB bf16 FLUX transformer
        pipe.enable_sequential_cpu_offload()
        if hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
            pipe.vae.enable_tiling()
    return pipe


def resolve_remote_image(raw_path: str) -> Image.Image:
    rel = raw_path.replace("\\", "/").lstrip("/")
    p = Path("/content") / rel
    if not p.exists():
        raise FileNotFoundError(f"Missing uploaded reference image: {p}")
    return Image.open(p).convert("RGB")


def compose_side_by_side(images: list[Image.Image], target_height: int = 768) -> Image.Image:
    resized: list[Image.Image] = []
    for img in images:
        scale = target_height / img.height
        new_w = max(64, int(round(img.width * scale)))
        resized.append(img.resize((new_w, target_height), Image.Resampling.LANCZOS))

    total_w = sum(im.width for im in resized)
    canvas = Image.new("RGB", (total_w, target_height))
    x = 0
    for im in resized:
        canvas.paste(im, (x, 0))
        x += im.width
    return canvas


def build_kontext_input(job: dict) -> tuple[Image.Image, str, str, list[str]]:
    """Return (cond_image, full_prompt, edit_mode, ref_paths)."""
    base_rel = job.get("image")
    ref_paths: list[str] = []
    if isinstance(job.get("ref_image"), str) and job["ref_image"].strip():
        ref_paths.append(job["ref_image"])
    if isinstance(job.get("ref_images"), list):
        ref_paths.extend(p for p in job["ref_images"] if isinstance(p, str) and p.strip())

    # Deduplicate while preserving order
    seen: set[str] = set()
    ref_paths = [p for p in ref_paths if not (p in seen or seen.add(p))]

    user_prompt = job["prompt"].strip()

    if base_rel and ref_paths:
        # Dual / multi-reference swap: left = target scene, right = replacement subject(s)
        imgs = [resolve_remote_image(base_rel)] + [resolve_remote_image(p) for p in ref_paths]
        cond_image = compose_side_by_side(imgs)
        prefix = (
            "Using the left image as the target scene, composition, pose, and lighting, "
            "replace the subject with the person shown in the right reference image. "
            "Output only a single unified full-frame scene without any split-screen or collage. "
        )
        full_prompt = prefix + user_prompt + STYLE_SUFFIX
        return cond_image, full_prompt, "dual_reference", ref_paths

    if base_rel:
        # Single-image instruction edit
        cond_image = resolve_remote_image(base_rel)
        full_prompt = user_prompt + STYLE_SUFFIX
        return cond_image, full_prompt, "single_image", []

    if ref_paths:
        # Reference-only generation (single or multi-reference)
        imgs = [resolve_remote_image(p) for p in ref_paths]
        cond_image = imgs[0] if len(imgs) == 1 else compose_side_by_side(imgs)
        full_prompt = user_prompt + STYLE_SUFFIX
        return cond_image, full_prompt, "reference_only", ref_paths

    raise ValueError(
        f"Task '{job.get('id', '?')}' must provide at least 'image', 'ref_image', or 'ref_images'."
    )


def main() -> None:
    profile, _ = detect_gpu_profile()
    with TASKS_PATH.open("r", encoding="utf-8") as f:
        jobs = json.load(f).get("images", [])

    if not jobs:
        print("[render_image_edit] No image jobs found in tasks.json.", flush=True)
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

        cond_image, full_prompt, edit_mode, ref_paths = build_kontext_input(job)
        seed = int(job["seed"]) if job.get("seed") is not None else random.randint(1, 2**31 - 1)
        generator = torch.Generator(device="cpu").manual_seed(seed)

        image = pipe(
            image=cond_image,
            prompt=full_prompt,
            width=WIDTH,
            height=HEIGHT,
            num_inference_steps=STEPS,
            guidance_scale=GUIDANCE_SCALE,
            generator=generator,
        ).images[0]
        image.save(out_path)

        meta = {
            "id": shot_id,
            "model_id": MODEL_ID,
            "gpu_profile": profile,
            "edit_mode": edit_mode,
            "source_image": job.get("image"),
            "ref_images": ref_paths,
            "seed": seed,
            "width": WIDTH,
            "height": HEIGHT,
            "steps": STEPS,
            "guidance_scale": GUIDANCE_SCALE,
            "prompt": job["prompt"],
            "full_prompt": full_prompt,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Done] {out_path} (mode={edit_mode}, seed={seed})", flush=True)


if __name__ == "__main__":
    main()
