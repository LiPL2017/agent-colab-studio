#!/usr/bin/env python3
"""Reusable local orchestrator for running frozen Colab media engines.

Handles:
- Checking active sessions via `colab sessions`
- Provisioning L4 (default) or A100 40GB (never --high-mem) with 503 retry + L4 fallback
- Installing requirements via `colab install -r`
- Uploading `tasks.json` and any local reference images to `/content/...`
- Executing local frozen engine scripts via `colab exec --timeout 0 -f`
- Zipping and downloading `/content/outputs` back to `<project_dir>/outputs`
- Guaranteed cleanup via `try/finally: colab stop -s <session>` (unless `--keep`)
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Iterable


def _redact_cmd(cmd: list[str]) -> str:
    redacted: list[str] = []
    for part in cmd:
        if "=" in part:
            k, _ = part.split("=", 1)
            if any(tok in k.upper() for tok in ("TOKEN", "SECRET", "KEY", "PASSWORD")):
                redacted.append(f"{k}=***")
                continue
        redacted.append(part)
    return " ".join(redacted)


def run_cmd(
    cmd: list[str],
    *,
    dry_run: bool = False,
    capture: bool = False,
    check: bool = True,
    input_text: str | None = None,
    net_retries: int = 1,
) -> subprocess.CompletedProcess[str]:
    printable = _redact_cmd(cmd)
    attempts = max(1, net_retries)
    for attempt in range(1, attempts + 1):
        print(f"[run_colab] $ {printable}", flush=True)
        if dry_run:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        res = subprocess.run(
            cmd,
            input=input_text,
            text=True,
            capture_output=capture,
            check=False,
        )
        if res.returncode == 0 or attempt == attempts:
            if check and res.returncode != 0:
                raise subprocess.CalledProcessError(
                    res.returncode, cmd, output=res.stdout, stderr=res.stderr
                )
            return res
        print(
            f"[run_colab] Transient error (exit {res.returncode}), retrying ({attempt}/{attempts}) in 3s...",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(3)
    raise RuntimeError("Unreachable")


def check_sessions(*, dry_run: bool) -> str:
    res = run_cmd(["colab", "sessions"], dry_run=dry_run, capture=True, check=False)
    if res.stdout:
        print(res.stdout.rstrip(), flush=True)
    if res.stderr:
        print(res.stderr.rstrip(), file=sys.stderr, flush=True)
    return (res.stdout or "") + "\n" + (res.stderr or "")


def provision_gpu(
    session: str,
    gpu: str,
    *,
    retries: int,
    retry_interval: int,
    allow_fallback: bool,
    dry_run: bool,
) -> str:
    target_gpu = gpu.upper()
    if target_gpu not in {"L4", "A100"}:
        raise ValueError(f"Unsupported GPU '{gpu}'. Use 'l4' or 'a100'.")

    if target_gpu == "L4":
        run_cmd(["colab", "new", "-s", session, "--gpu", "L4"], dry_run=dry_run)
        return "L4"

    # A100 burst: standard 40GB pool only (never --high-mem), retry on 503
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        print(
            f"[run_colab] Requesting A100 (40GB) attempt {attempt}/{attempts}...",
            flush=True,
        )
        res = run_cmd(
            ["colab", "new", "-s", session, "--gpu", "A100"],
            dry_run=dry_run,
            capture=True,
            check=False,
        )
        combined = f"{res.stdout or ''}\n{res.stderr or ''}"
        if res.returncode == 0:
            if res.stdout:
                print(res.stdout.rstrip(), flush=True)
            return "A100"

        print(combined.rstrip(), file=sys.stderr, flush=True)
        is_503 = "503" in combined or "Service Unavailable" in combined
        if not is_503:
            raise RuntimeError(
                f"Failed to provision A100 (non-503 error, exit {res.returncode})."
            )
        if attempt < attempts:
            print(
                f"[run_colab] A100 pool returned 503. Sleeping {retry_interval}s before retry...",
                flush=True,
            )
            if not dry_run:
                time.sleep(retry_interval)

    if not allow_fallback:
        raise RuntimeError("A100 unavailable after retries and --no-fallback is set.")

    print("[run_colab] A100 unavailable after retries. Falling back to L4...", flush=True)
    run_cmd(["colab", "new", "-s", session, "--gpu", "L4"], dry_run=dry_run)
    return "L4"


SINGLE_ASSET_KEYS = (
    "image",
    "ref_image",
    "start_frame",
    "end_frame",
    "video",
    "ref_video",
    "audio",
)
LIST_ASSET_KEYS = ("ref_images", "ref_videos")


def collect_local_assets(tasks_data: dict, project_dir: Path, mode: str) -> list[tuple[Path, str]]:
    """Find local image/video/audio reference paths declared in tasks.json to upload."""
    section = tasks_data.get(mode, [])
    assets: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def _add_asset(job_id: str, raw_path: str) -> None:
        rel_posix = raw_path.replace("\\", "/").lstrip("/")
        local_path = (project_dir / rel_posix).resolve()
        if not local_path.exists():
            raise FileNotFoundError(
                f"Task '{job_id}' references missing local asset: {local_path}"
            )
        remote_path = posixpath.join("/content", rel_posix)
        if remote_path not in seen:
            seen.add(remote_path)
            assets.append((local_path, remote_path))

    for job in section:
        job_id = str(job.get("id", "?"))
        for key in SINGLE_ASSET_KEYS:
            val = job.get(key)
            if isinstance(val, str) and val.strip():
                _add_asset(job_id, val)
        for key in LIST_ASSET_KEYS:
            vals = job.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        _add_asset(job_id, item)
    return assets


def upload_assets(session: str, assets: Iterable[tuple[Path, str]], *, dry_run: bool) -> None:
    asset_list = list(assets)
    if not asset_list:
        return

    remote_dirs = sorted({posixpath.dirname(r) for _, r in asset_list})
    mkdir_code = (
        "import os\n"
        + "\n".join(f"os.makedirs({d!r}, exist_ok=True)" for d in remote_dirs)
        + "\n"
    )
    run_cmd(
        ["colab", "exec", "-s", session, "--timeout", "60"],
        dry_run=dry_run,
        input_text=mkdir_code,
        net_retries=3,
    )
    for local_path, remote_path in asset_list:
        run_cmd(
            ["colab", "upload", "-s", session, str(local_path), remote_path],
            dry_run=dry_run,
            net_retries=3,
        )


def download_outputs(session: str, local_output_dir: Path, *, dry_run: bool) -> None:
    zip_code = (
        "import os, shutil\n"
        "os.makedirs('/content/outputs', exist_ok=True)\n"
        "shutil.make_archive('/content/outputs_bundle', 'zip', '/content/outputs')\n"
        "print('PACKED /content/outputs_bundle.zip')\n"
    )
    run_cmd(
        ["colab", "exec", "-s", session, "--timeout", "120"],
        dry_run=dry_run,
        input_text=zip_code,
        net_retries=3,
    )

    local_output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        local_zip = Path(tmpdir) / "outputs_bundle.zip"
        run_cmd(
            ["colab", "download", "-s", session, "/content/outputs_bundle.zip", str(local_zip)],
            dry_run=dry_run,
            net_retries=3,
        )
        if not dry_run:
            with zipfile.ZipFile(local_zip, "r") as zf:
                zf.extractall(local_output_dir)
            print(f"[run_colab] Extracted outputs to {local_output_dir}", flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a frozen Colab media engine against tasks.json with safe GPU lifecycle."
    )
    parser.add_argument("--project-dir", default=".", help="Project root containing engines & tasks.json")
    parser.add_argument("--mode", choices=["images", "videos"], default="images")
    parser.add_argument("--script", default=None, help="Override engine script path")
    parser.add_argument("--tasks", default="tasks.json", help="Tasks JSON path (relative to project-dir or absolute)")
    parser.add_argument("--requirements", default="requirements.txt", help="Optional requirements file for colab install -r")
    parser.add_argument("--gpu", choices=["l4", "a100"], default="l4", help="Target GPU (default: l4)")
    parser.add_argument("--retries", type=int, default=6, help="A100 503 retry count (default: 6)")
    parser.add_argument("--retry-interval", type=int, default=25, help="Seconds between A100 retries (default: 25)")
    parser.add_argument("--no-fallback", action="store_true", help="Do not fall back to L4 if A100 stays 503")
    parser.add_argument("--session", "-s", default="media-pipeline", help="Colab session name")
    parser.add_argument("--reuse-session", action="store_true", help="Reuse an already running session (skip colab new)")
    parser.add_argument("--skip-install", action="store_true", help="Skip colab install -r requirements.txt")
    parser.add_argument("--keep", action="store_true", help="Keep session alive after completion (default: auto-stop)")
    parser.add_argument("--env", action="append", default=[], help="Extra KEY=VALUE env vars for colab exec (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="Print colab commands without executing")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_dir = Path(args.project_dir).resolve()

    tasks_path = Path(args.tasks)
    if not tasks_path.is_absolute():
        tasks_path = project_dir / tasks_path
    if not tasks_path.exists():
        print(f"[run_colab] ERROR: tasks file not found: {tasks_path}", file=sys.stderr)
        return 1

    default_engine = "render_images.py" if args.mode == "images" else "render_videos.py"
    engine_path = Path(args.script) if args.script else (project_dir / default_engine)
    if not engine_path.is_absolute():
        engine_path = project_dir / engine_path
    if not engine_path.exists():
        print(f"[run_colab] ERROR: engine script not found: {engine_path}", file=sys.stderr)
        return 1

    req_path = Path(args.requirements)
    if not req_path.is_absolute():
        req_path = project_dir / req_path

    with tasks_path.open("r", encoding="utf-8") as f:
        tasks_data = json.load(f)

    assets = collect_local_assets(tasks_data, project_dir, args.mode)

    print("[run_colab] Checking active Colab sessions...", flush=True)
    check_sessions(dry_run=args.dry_run)

    provisioned = False
    try:
        if not args.reuse_session:
            actual_gpu = provision_gpu(
                args.session,
                args.gpu,
                retries=args.retries,
                retry_interval=args.retry_interval,
                allow_fallback=not args.no_fallback,
                dry_run=args.dry_run,
            )
            provisioned = True
            print(f"[run_colab] Active GPU: {actual_gpu} (session: {args.session})", flush=True)

        if req_path.exists() and not args.skip_install:
            run_cmd(
                ["colab", "install", "-s", args.session, "-r", str(req_path)],
                dry_run=args.dry_run,
                net_retries=3,
            )

        # Upload tasks.json and any local input frames/reference images
        run_cmd(
            ["colab", "upload", "-s", args.session, str(tasks_path), "/content/tasks.json"],
            dry_run=args.dry_run,
            net_retries=3,
        )
        upload_assets(args.session, assets, dry_run=args.dry_run)

        # Execute frozen local script directly in the remote kernel with --timeout 0
        exec_cmd = [
            "colab",
            "exec",
            "-s",
            args.session,
            "--timeout",
            "0",
            "-f",
            str(engine_path),
            "--env",
            "PIPELINE_TASKS=/content/tasks.json",
            "--env",
            "PIPELINE_OUTPUT_DIR=/content/outputs",
            "--env",
            "HF_XET_HIGH_PERFORMANCE=1",
        ]
        has_hf_token = any(kv.startswith("HF_TOKEN=") for kv in args.env)
        if not has_hf_token and os.environ.get("HF_TOKEN"):
            exec_cmd.extend(["--env", f"HF_TOKEN={os.environ['HF_TOKEN']}"])
            has_hf_token = True
        for kv in args.env:
            exec_cmd.extend(["--env", kv])

        if not has_hf_token:
            print(
                "[run_colab] Note: HF_TOKEN is not set. Public models work fine; "
                "gated Hugging Face repos (e.g. FLUX.1) will fail with 401 because "
                "colab CLI cannot read Colab Web UI Secrets. Set local HF_TOKEN or "
                "pass --env HF_TOKEN=... if your model is gated.",
                flush=True,
            )

        run_cmd(exec_cmd, dry_run=args.dry_run)

        # Verify remote outputs exist (colab exec may exit 0 even when kernel code raises)
        verify_code = (
            "import os, sys\n"
            "out = '/content/outputs'\n"
            "files = [f for f in os.listdir(out)] if os.path.isdir(out) else []\n"
            "print(f'REMOTE_OUTPUT_COUNT={len(files)}')\n"
        )
        verify_res = run_cmd(
            ["colab", "exec", "-s", args.session, "--timeout", "60"],
            dry_run=args.dry_run,
            capture=True,
            check=False,
            input_text=verify_code,
        )
        if not args.dry_run and "REMOTE_OUTPUT_COUNT=0" in (verify_res.stdout or ""):
            raise RuntimeError(
                "Remote engine produced 0 files in /content/outputs (check traceback above)."
            )

        # Bundle and pull outputs back to local project
        download_outputs(args.session, project_dir / "outputs", dry_run=args.dry_run)
        return 0
    finally:
        if args.keep:
            print(
                f"[run_colab] --keep set; leaving session '{args.session}' running. "
                f"Remember to run: colab stop -s {args.session}",
                flush=True,
            )
        elif provisioned or args.reuse_session:
            print(f"[run_colab] Stopping session '{args.session}'...", flush=True)
            run_cmd(
                ["colab", "stop", "-s", args.session],
                dry_run=args.dry_run,
                check=False,
                net_retries=3,
            )
            check_sessions(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
