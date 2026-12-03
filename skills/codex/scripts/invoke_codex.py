#!/usr/bin/env python3
"""
invoke_codex.py - Standard Python runner for Codex CLI integration (Skill: codex)
Supports Mode A (New Session) and Mode B (Fork Multi-turn Session).
"""

import argparse
import glob
import os
import re
import subprocess
import sys


def find_codex_exe():
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin

    from shutil import which

    found = which("codex.exe") or which("codex")
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        r"C:\Program Files\Codex\bin\codex.exe",
        r"C:\Program Files\Codex\codex.exe",
        r"D:\Program Files\Codex\bin\codex.exe",
        r"D:\Program Files\Codex\codex.exe",
    ]
    if local_app_data:
        candidates.extend(
            [
                os.path.join(local_app_data, "Programs", "Codex", "bin", "codex.exe"),
                os.path.join(local_app_data, "Programs", "Codex", "codex.exe"),
            ]
        )

    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate

    raise FileNotFoundError(
        "codex executable not found in PATH, CODEX_BIN, or standard installation directories"
    )


def find_latest_session_id():
    sessions_dir = os.path.join(
        os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"),
        "sessions",
    )
    session_files = glob.glob(os.path.join(sessions_dir, "**", "*.jsonl"), recursive=True)
    if not session_files:
        return None
    session_files.sort(key=os.path.getmtime)
    latest_file = session_files[-1]
    basename = os.path.basename(latest_file)
    match = re.search(r"([0-9a-f-]{36})", basename)
    if match:
        return match.group(1)
    return None


def main():
    parser = argparse.ArgumentParser(description="Invoke Codex CLI with Mode A or Mode B (Fork)")
    parser.add_argument("--prompt-file", "-p", required=True, help="Path to input prompt markdown file")
    parser.add_argument("--output-file", "-o", required=True, help="Path to output markdown file")
    parser.add_argument("--mode", "-m", choices=["New", "Fork"], default="Fork", help="Session mode: New or Fork")
    parser.add_argument("--session-id", "-s", default=None, help="Target session ID for Fork mode")
    parser.add_argument("--repo-path", "-C", default=os.getcwd(), help="Target git repository path")
    parser.add_argument("--reasoning-effort", "-r", choices=["low", "medium", "high"], default="high")

    args = parser.parse_args()
    codex_exe = find_codex_exe()

    if not os.path.isfile(args.prompt_file):
        print(f"Error: Prompt file '{args.prompt_file}' does not exist", file=sys.stderr)
        sys.exit(1)

    with open(args.prompt_file, "r", encoding="utf-8") as f:
        prompt_content = f.read()

    os.makedirs(os.path.dirname(os.path.abspath(args.output_file)), exist_ok=True)

    mode = args.mode
    session_id = args.session_id

    if mode == "Fork":
        if not session_id:
            session_id = find_latest_session_id()
            if session_id:
                print(f"[invoke_codex] Auto-detected latest session ID: {session_id}")
            else:
                print("[invoke_codex] Warning: No previous session found, degrading to Mode A (New)", file=sys.stderr)
                mode = "New"

    if mode == "Fork":
        cmd = [
            codex_exe,
            "exec",
            "fork",
            "--dangerously-bypass-approvals-and-sandbox",
            "-c", f'model_reasoning_effort="{args.reasoning_effort}"',
            "-o", args.output_file,
            session_id,
            "-"
        ]
    else:
        cmd = [
            codex_exe,
            "exec",
            "-C", args.repo_path,
            "--dangerously-bypass-approvals-and-sandbox",
            "-c", f'model_reasoning_effort="{args.reasoning_effort}"',
            "-o", args.output_file,
            "-"
        ]

    print(f"[invoke_codex] Executing Codex (Mode: {mode}, Repo: {args.repo_path})...")
    res = subprocess.run(
        cmd,
        input=prompt_content,
        text=True,
        encoding="utf-8",
        capture_output=True
    )

    if res.returncode != 0:
        print(f"[invoke_codex] Codex exited with error code {res.returncode}:\n{res.stderr}", file=sys.stderr)
        sys.exit(res.returncode)

    if os.path.isfile(args.output_file):
        print(f"[invoke_codex] Success! Output saved to: {args.output_file}")
    else:
        print(f"[invoke_codex] Error: Expected output file '{args.output_file}' not found", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
