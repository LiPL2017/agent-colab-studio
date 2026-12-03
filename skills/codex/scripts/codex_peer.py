#!/usr/bin/env python3
"""
codex_peer.py - Unified Python toolkit for collaborating with OpenAI Codex CLI.
Skill: codex

Commands:
  run     - Submit a prompt to Codex and directly print the assistant response
  invoke  - Submit a prompt to Codex and write output to a file
  read    - Read and display assistant response from an output file or session JSONL log
"""

import argparse
from datetime import datetime, timezone
import glob
import json
import os
import re
import subprocess
import sys

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

SESSIONS_DIR = os.path.join(
    os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"),
    "sessions",
)
UUID_PATTERN = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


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


def find_session_file(session_id):
    if not session_id or not os.path.isdir(SESSIONS_DIR):
        return None
    pattern = os.path.join(SESSIONS_DIR, "**", f"*{session_id}*.jsonl")
    matched = glob.glob(pattern, recursive=True)
    if not matched:
        return None
    matched.sort(key=os.path.getmtime)
    return matched[-1]


def find_latest_session_id():
    if not os.path.isdir(SESSIONS_DIR):
        return None
    session_files = glob.glob(os.path.join(SESSIONS_DIR, "**", "*.jsonl"), recursive=True)
    if not session_files:
        return None
    session_files.sort(key=os.path.getmtime, reverse=True)

    id_to_file = {}
    for f in session_files:
        m = UUID_PATTERN.search(os.path.basename(f))
        if m:
            id_to_file[m.group(1)] = f

    def is_lineage_valid(fpath):
        try:
            with open(fpath, "r", encoding="utf-8") as fp:
                line = fp.readline()
                data = json.loads(line)
                forked_from = data.get("payload", {}).get("forked_from_id")
                if not forked_from:
                    return True
                if forked_from not in id_to_file:
                    return False
                return is_lineage_valid(id_to_file[forked_from])
        except Exception:
            return True

    for f in session_files:
        if is_lineage_valid(f):
            m = UUID_PATTERN.search(os.path.basename(f))
            if m:
                return m.group(1)
    return None


def load_session_state(session_file):
    if not session_file or not os.path.isfile(session_file):
        return None
    try:
        with open(session_file, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if not raw:
            return None
        if raw.startswith("{"):
            data = json.loads(raw)
            sid = data.get("session_id")
            return sid if isinstance(sid, str) and sid.strip() else None
        return raw
    except Exception:
        return None


def save_session_state(session_file, session_id, repo_path, mode):
    if not session_file or not session_id:
        return
    os.makedirs(os.path.dirname(os.path.abspath(session_file)), exist_ok=True)
    payload = {
        "session_id": session_id,
        "repo_path": os.path.abspath(repo_path) if repo_path else os.getcwd(),
        "mode": mode,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(session_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def parse_exec_jsonl(stdout_text):
    """Parse `codex exec --json` JSONL output to extract thread_id and last agent message."""
    thread_id = None
    last_message = ""
    for line in stdout_text.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except Exception:
            continue
        event_type = event.get("type")
        if event_type == "thread.started":
            tid = event.get("thread_id")
            if isinstance(tid, str) and tid:
                thread_id = tid
        elif event_type == "item.completed":
            item = event.get("item", {})
            if item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text:
                    last_message = text
    return thread_id, last_message


def extract_assistant_response(session_id=None, file_path=None, session_file=None):
    if file_path:
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"Output file '{file_path}' does not exist")
        with open(file_path, "r", encoding="utf-8") as f:
            return {"source": "file", "file": file_path, "content": f.read()}

    if not session_id and session_file:
        session_id = load_session_state(session_file)

    if not os.path.isdir(SESSIONS_DIR):
        raise FileNotFoundError(f"Sessions directory not found: {SESSIONS_DIR}")

    if session_id:
        target_file = find_session_file(session_id)
        if not target_file:
            raise FileNotFoundError(f"No session file matching session_id '{session_id}' found")
    else:
        all_files = glob.glob(os.path.join(SESSIONS_DIR, "**", "*.jsonl"), recursive=True)
        if not all_files:
            raise FileNotFoundError("No session files found in sessions directory")
        all_files.sort(key=os.path.getmtime)
        target_file = all_files[-1]

    m = UUID_PATTERN.search(os.path.basename(target_file))
    found_session_id = m.group(1) if m else "unknown"

    with open(target_file, "r", encoding="utf-8") as f:
        lines = f.readlines()

    last_assistant_msg = ""
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
            if record.get("type") == "response_item":
                payload = record.get("payload", {})
                if payload.get("role") == "assistant":
                    content = payload.get("content", [])
                    texts = [c.get("text", "") for c in content if c.get("type") == "output_text"]
                    if texts:
                        last_assistant_msg = "\n".join(texts)
                        break
            elif record.get("type") == "event_msg":
                payload = record.get("payload", {})
                if "last_agent_message" in payload:
                    last_assistant_msg = payload["last_agent_message"]
                    break
        except Exception:
            continue

    if not last_assistant_msg:
        raise ValueError(f"Could not extract assistant message from {target_file}")

    return {
        "source": "session",
        "session_id": found_session_id,
        "file": target_file,
        "content": last_assistant_msg,
    }


def resolve_execution_mode(mode, session_id, session_file):
    """Resolve effective mode and target session_id without leaking cross-conversation sessions."""
    bound_session_id = session_id or load_session_state(session_file)

    if bound_session_id and not find_session_file(bound_session_id):
        print(
            f"[codex_peer] Bound session {bound_session_id} no longer exists on disk, starting a new session.",
            file=sys.stderr,
        )
        bound_session_id = None

    if mode == "Auto":
        if bound_session_id:
            return "Resume", bound_session_id
        return "New", None

    if mode == "Resume":
        if not bound_session_id:
            print(
                "[codex_peer] No bound session found for Resume mode, starting a New session.",
                file=sys.stderr,
            )
            return "New", None
        return "Resume", bound_session_id

    if mode == "Fork":
        if not bound_session_id:
            bound_session_id = find_latest_session_id()
            if bound_session_id:
                print(
                    f"[codex_peer] Auto-detected latest session ID: {bound_session_id}",
                    file=sys.stderr,
                )
            else:
                print(
                    "[codex_peer] Warning: No previous session found, degrading to New mode.",
                    file=sys.stderr,
                )
                return "New", None
        return "Fork", bound_session_id

    return "New", None


def execute_codex(
    prompt_content,
    mode="Auto",
    session_id=None,
    session_file=None,
    repo_path=None,
    output_file=None,
    reasoning_effort="high",
):
    codex_exe = find_codex_exe()
    repo_path = repo_path or os.getcwd()
    effective_mode, target_session_id = resolve_execution_mode(
        mode, session_id, session_file
    )

    cmd = [codex_exe, "exec"]
    if effective_mode == "Resume":
        cmd.extend(
            [
                "resume",
                "--dangerously-bypass-approvals-and-sandbox",
                "--json",
                "-c",
                f'model_reasoning_effort="{reasoning_effort}"',
            ]
        )
        if output_file:
            cmd.extend(["-o", output_file])
        cmd.extend([target_session_id, "-"])
    elif effective_mode == "Fork":
        cmd.extend(
            [
                "fork",
                "--dangerously-bypass-approvals-and-sandbox",
                "--json",
                "-c",
                f'model_reasoning_effort="{reasoning_effort}"',
            ]
        )
        if output_file:
            cmd.extend(["-o", output_file])
        cmd.extend([target_session_id, "-"])
    else:
        cmd.extend(
            [
                "-C",
                repo_path,
                "--dangerously-bypass-approvals-and-sandbox",
                "--json",
                "-c",
                f'model_reasoning_effort="{reasoning_effort}"',
            ]
        )
        if output_file:
            cmd.extend(["-o", output_file])
        cmd.append("-")

    print(
        f"[codex_peer] Invoking Codex CLI (Mode: {effective_mode}, Session: {target_session_id or 'new'}, Effort: {reasoning_effort})...",
        file=sys.stderr,
    )
    res = subprocess.run(
        cmd,
        input=prompt_content,
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=repo_path,
    )

    if res.returncode != 0:
        raise RuntimeError(
            f"Codex execution failed (code {res.returncode}):\n{res.stderr}"
        )

    returned_session_id, last_message = parse_exec_jsonl(res.stdout)
    active_session_id = returned_session_id or target_session_id or find_latest_session_id()

    if session_file and active_session_id:
        save_session_state(session_file, active_session_id, repo_path, effective_mode)
        print(
            f"[codex_peer] Bound session {active_session_id} -> {session_file}",
            file=sys.stderr,
        )

    return {
        "mode": effective_mode,
        "session_id": active_session_id,
        "content": last_message,
        "stdout": res.stdout,
    }


def add_common_exec_args(subparser):
    subparser.add_argument(
        "--prompt-file", "-p", required=True, help="Input prompt markdown file"
    )
    subparser.add_argument(
        "--mode",
        "-m",
        choices=["Auto", "Resume", "Fork", "New"],
        default="Auto",
        help="Session mode (default: Auto — New on first call, Resume same session thereafter via --session-file)",
    )
    subparser.add_argument(
        "--session-file",
        help="Per-conversation session binding file (e.g. <scratch>/codex_session.json)",
    )
    subparser.add_argument(
        "--session-id", "-s", help="Explicit target Codex session ID for Resume/Fork mode"
    )
    subparser.add_argument(
        "--repo-path",
        "-C",
        default=os.getcwd(),
        help="Repository path (default: current working directory)",
    )
    subparser.add_argument(
        "--reasoning-effort",
        "-r",
        choices=["low", "medium", "high"],
        default="high",
    )


def main():
    parser = argparse.ArgumentParser(
        description="Unified Codex Collaboration CLI (Python)"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. run command (Invoke and print response)
    p_run = subparsers.add_parser(
        "run", help="Submit prompt and directly print assistant response"
    )
    add_common_exec_args(p_run)
    p_run.add_argument(
        "--output-file", "-o", help="Optional output file to save response"
    )

    # 2. invoke command (Submit prompt and write to output file)
    p_inv = subparsers.add_parser(
        "invoke", help="Submit prompt to Codex and write to output file"
    )
    add_common_exec_args(p_inv)
    p_inv.add_argument(
        "--output-file", "-o", required=True, help="Output markdown file"
    )

    # 3. read command (Extract and print response)
    p_read = subparsers.add_parser(
        "read", help="Read assistant reply from output file or session JSONL"
    )
    p_read.add_argument("--file", "-f", help="Read directly from an output file")
    p_read.add_argument("--session-id", "-s", help="Read from a specific session ID")
    p_read.add_argument(
        "--session-file",
        help="Read from the session ID bound in a conversation session file",
    )
    p_read.add_argument(
        "--json", "-j", action="store_true", help="Output as JSON object"
    )

    args = parser.parse_args()

    if args.command == "read":
        res = extract_assistant_response(
            session_id=args.session_id,
            file_path=args.file,
            session_file=args.session_file,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(res["content"])
        return

    if not os.path.isfile(args.prompt_file):
        print(f"Error: Prompt file '{args.prompt_file}' not found", file=sys.stderr)
        sys.exit(1)

    with open(args.prompt_file, "r", encoding="utf-8") as f:
        prompt_content = f.read()

    output_file = getattr(args, "output_file", None)
    if output_file:
        os.makedirs(os.path.dirname(os.path.abspath(output_file)), exist_ok=True)

    try:
        result = execute_codex(
            prompt_content=prompt_content,
            mode=args.mode,
            session_id=args.session_id,
            session_file=args.session_file,
            repo_path=args.repo_path,
            output_file=output_file,
            reasoning_effort=args.reasoning_effort,
        )

        if args.command == "run":
            if output_file and os.path.isfile(output_file):
                with open(output_file, "r", encoding="utf-8") as f:
                    print(f.read())
            elif result["content"]:
                print(result["content"])
            else:
                res = extract_assistant_response(session_id=result["session_id"])
                print(res["content"])
        else:
            print(
                f"[codex_peer] Output written successfully to {output_file}",
                file=sys.stderr,
            )

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
