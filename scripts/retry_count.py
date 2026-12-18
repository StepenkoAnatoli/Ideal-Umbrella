"""Count shell commands that were run again after failing several times in a row.

Usage: python -I scripts/retry_count.py [FOLDER ...] [--limit N]

Reads every transcript (*.jsonl) under each FOLDER (default: the `projects` folder in
~/.claude, or in CLAUDE_CONFIG_DIR) and replays `hooks/retry_guard.py`'s rule on it: a Bash
call is a "retry past the limit" when the same command had already failed N times in a row
(default 3) with nothing changed in between. That is the number of calls the retry guard
would have asked about, so it shows whether turning the guard on is worth it for you. Each
subagent's lines are replayed on their own.

Read-only: it changes nothing. A folder that is missing or holds no transcript, or a
transcript or folder it cannot read, is named on stderr and the exit status is 1.
"""
import importlib.util
import json
import os
import sys
from collections import Counter
from pathlib import Path


def load_guard():
    path = Path(__file__).resolve().parents[1] / "hooks" / "retry_guard.py"
    spec = importlib.util.spec_from_file_location("retry_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def transcripts(folder, problems):
    """The *.jsonl files under `folder`, sorted; folders that cannot be listed go to `problems`."""
    found = []

    def onerror(error):
        problems.append(f"cannot read {error.filename}: {error.strerror}")

    for root, dirs, names in os.walk(folder, onerror=onerror):
        dirs.sort()
        found.extend(os.path.join(root, n) for n in sorted(names) if n.endswith(".jsonl"))
    return found


def agents_in(lines):
    """None (the main chat) and every agentId found in the lines."""
    seen = {None}
    for raw in lines:
        if b'"agentId"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and isinstance(entry.get("agentId"), str) and entry["agentId"]:
            seen.add(entry["agentId"])
    return seen


def count_file(guard, path, limit):
    """(bash calls, retries past the limit, Counter of command -> retries) for one transcript."""
    with open(path, "rb") as f:
        lines = f.read().split(b"\n")
    bash, retries, commands = 0, 0, Counter()
    for agent in sorted(agents_in(lines), key=lambda a: a or ""):
        calls = guard.tool_calls(lines, agent)
        for i, call in enumerate(calls):
            if call["name"] != "Bash" or not call["done"] or call["key"] is None:
                continue
            bash += 1
            count, valve = guard.failed_streak(calls[:i], call["key"])
            if not valve and count >= limit:
                retries += 1
                commands[call["key"]] += 1
    return bash, retries, commands


def short(command, width=90):
    line = " ".join(command.split())
    return line if len(line) <= width else line[:width - 3] + "..."


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    argv = sys.argv[1:] if argv is None else argv
    limit, folders = None, []
    args = iter(argv)
    for arg in args:
        if arg == "--limit":
            value = next(args, "")
            if not (value.isascii() and value.isdigit() and int(value) >= 1):
                print("error: --limit needs a whole number of 1 or more", file=sys.stderr)
                return 2
            limit = int(value)
        elif arg in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        else:
            folders.append(arg)
    guard = load_guard()
    if limit is None:
        limit = guard.DEFAULT_LIMIT
    if not folders:
        folders = [os.path.join(guard.config_dir(), "projects")]
    problems, files = [], []
    for folder in folders:
        if not os.path.isdir(folder):
            problems.append(f"not a folder: {folder}")
            continue
        found = transcripts(folder, problems)
        if not found:
            problems.append(f"no transcripts (*.jsonl) in {folder}")
        files.extend(found)
    bash, retries, commands = 0, 0, Counter()
    for path in files:
        try:
            b, r, c = count_file(guard, path, limit)
        except OSError as e:
            problems.append(f"cannot read {path}: {e.strerror or e}")
            continue
        bash += b
        retries += r
        commands.update(c)
    print(f"transcripts: {len(files)}  Bash calls: {bash}  "
          f"retries after {limit}+ failures in a row: {retries}")
    for command, n in commands.most_common(10):
        print(f"  {n:5d}  {short(command)}")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
