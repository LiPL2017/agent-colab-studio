#!/usr/bin/env python3
"""
get_codex_response.py - Extract latest or specific assistant reply from Codex outputs or session logs.
Part of the 'codex' skill toolkit.
"""

import argparse
import glob
import json
import os
import re
import sys


def parse_latest_session_response(session_id=None):
    sessions_dir = os.path.join(
        os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"),
        "sessions",
    )
    if not os.path.isdir(sessions_dir):
        raise FileNotFoundError(f"Sessions directory not found: {sessions_dir}")

    if session_id:
        pattern = os.path.join(sessions_dir, "**", f"*{session_id}*.jsonl")
        matched = glob.glob(pattern, recursive=True)
        if not matched:
            raise FileNotFoundError(f"No session file matching session_id '{session_id}' found")
        matched.sort(key=os.path.getmtime)
        target_file = matched[-1]
    else:
        all_files = glob.glob(os.path.join(sessions_dir, "**", "*.jsonl"), recursive=True)
        if not all_files:
            raise FileNotFoundError("No session files found in sessions directory")
        all_files.sort(key=os.path.getmtime)
        target_file = all_files[-1]

    # Extract session ID from basename
    m = re.search(r"([0-9a-f-]{36})", os.path.basename(target_file))
    found_session_id = m.group(1) if m else "unknown"

    last_assistant_msg = ""
    with open(target_file, "r", encoding="utf-8") as f:
        lines = f.readlines()

    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
            # Strategy A: response_item with role assistant
            if record.get("type") == "response_item":
                payload = record.get("payload", {})
                if payload.get("role") == "assistant":
                    content = payload.get("content", [])
                    texts = [c.get("text", "") for c in content if c.get("type") == "output_text"]
                    if texts:
                        last_assistant_msg = "\n".join(texts)
                        break
            # Strategy B: event_msg with last_agent_message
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
        "session_id": found_session_id,
        "file": target_file,
        "content": last_assistant_msg
    }


def main():
    parser = argparse.ArgumentParser(description="Extract assistant reply from Codex output file or session JSONL")
    parser.add_argument("--file", "-f", help="Read directly from an output markdown file")
    parser.add_argument("--session-id", "-s", help="Extract from a specific session ID")
    parser.add_argument("--json", "-j", action="store_true", help="Output as JSON object")

    args = parser.parse_args()

    if args.file:
        if not os.path.isfile(args.file):
            print(f"Error: Output file '{args.file}' not found", file=sys.stderr)
            sys.exit(1)
        with open(args.file, "r", encoding="utf-8") as f:
            content = f.read()
        if args.json:
            print(json.dumps({"source": "file", "file": args.file, "content": content}, ensure_ascii=False, indent=2))
        else:
            print(content)
        return

    try:
        res = parse_latest_session_response(args.session_id)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(res["content"])
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
