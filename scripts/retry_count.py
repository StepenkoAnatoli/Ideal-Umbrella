"""Count shell commands that were run again after failing several times in a row.

Usage: python -I scripts/retry_count.py [FOLDER ...] [--limit N] [--show-commands]

Reads every transcript (*.jsonl) under each FOLDER (default: the `projects` folder in
~/.claude, or in CLAUDE_CONFIG_DIR) and replays `hooks/retry_guard.py`'s rule on it: a Bash
call is a "retry past the limit" when the same command had already failed N times in a row
(default 3) with nothing changed in between, so the retry guard would have denied it. The
replay goes line by line in transcript order, so each call is judged only on the results
written before it, with the same read window and call limit as the hook; each subagent's
lines are replayed on their own.

The commands retried most are listed by a short hash and the name of the program they run,
never by their text, since a command can hold a password or a token. --show-commands adds
the text with likely secrets masked; masking is best effort, so read it before you share it.

Read-only: it changes nothing. A folder that is missing or holds no transcript, or a
transcript or folder it cannot read, is named on stderr and the exit status is 1.
"""
import hashlib
import importlib.util
import os
import re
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


def replay(guard, lines, limit):
    """(bash calls, Counter of command -> retries past the limit) for one transcript, given as
    raw lines in order. Each Bash call is judged the way the hook would judge it when Claude
    asks for it: on the calls and results written before it (an earlier block of the same
    message included), within the hook's read window (guard.TAIL_BYTES before the call's
    line) and its last guard.MAX_CALLS calls. Memory and time grow with the transcript's
    length, not its square."""
    streams = {}
    bash, retries, offset = 0, Counter(), 0
    for raw in lines:
        at, offset = offset, offset + len(raw)
        entry = guard.parse(raw)
        if entry is None:
            continue
        owners = []
        if guard.belongs(entry, None):
            owners.append(None)
        agent = entry.get("agentId")
        if isinstance(agent, str) and agent:
            owners.append(agent)
        if not owners:
            continue
        since = at - guard.TAIL_BYTES if at > guard.TAIL_BYTES else None
        for owner in owners:
            stream = streams.setdefault(owner, guard.Stream())
            for part in pieces(entry):
                key = bash_key(guard, part)
                if key is not None:
                    bash += 1
                    count, valve = guard.failed_streak(stream.calls, key, since=since, limit=limit)
                    if not valve and count >= limit:
                        retries[key] += 1
                stream.feed(part, at)
    return bash, retries


def pieces(entry):
    """The entry split into one entry per content block, so a call is judged before the
    blocks after it in the same message; an entry without blocks stays whole."""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return [entry]
    return [{"message": {"content": [block]}} for block in content]


def bash_key(guard, part):
    """The command of the Bash call a one-block entry starts, or None."""
    message = part.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    block = content[0] if isinstance(content, list) and content else None
    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Bash":
        return guard.command_key(block.get("input"))
    return None


def read_lines(path):
    """The transcript's lines as bytes, each with its line break, read a line at a time."""
    with open(path, "rb") as f:
        yield from f


def count_file(guard, path, limit):
    """(bash calls, Counter of command -> retries past the limit) for one transcript."""
    return replay(guard, read_lines(path), limit)


def command_id(command):
    """A short, stable name for a command that shows nothing of its text but the program."""
    digest = hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    words = command.split()
    program = os.path.basename(words[0].strip("'\"")) if words else ""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]{0,29}", program) or "=" in words[0]:
        program = "?"
    return f"{digest} {program}"


SECRET_PATTERNS = [
    # user:password@ in a URL
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),
    # Authorization headers and bearer tokens
    (re.compile(r"(?i)\b(authorization:\s*(?:(?:bearer|basic|token)\s+)?|bearer\s+|basic\s+)[^\s'\"]+"),
     r"\1***"),
    # NAME=value where the name looks like a secret
    (re.compile(r"(?i)\b([a-z0-9_]*(?:token|secret|passw(?:or)?d|pwd|api_?key|auth|credential|private_?key)[a-z0-9_]*)=(\"[^\"]*\"|'[^']*'|\S+)"), r"\1=***"),
    # --password value, -p value, --token=value and the like
    (re.compile(r"(?i)(--?(?:password|passwd|pass|token|secret|api-?key|key|auth|p))(=|\s+)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1\2***"),
    # well-known token shapes, then any long run of letters and digits
    (re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|xox[abpr]-|AKIA|AIza|glpat-)[A-Za-z0-9_-]{8,}"), "***"),
    (re.compile(r"(?=[A-Za-z0-9+/_=-]*[0-9])(?=[A-Za-z0-9+/_=-]*[A-Za-z])[A-Za-z0-9+/_=-]{24,}"), "***"),
]


def redact(command, width=90):
    """The command on one line with likely secrets masked, cut to `width`. Best effort."""
    line = " ".join(command.split())
    for pattern, replacement in SECRET_PATTERNS:
        line = pattern.sub(replacement, line)
    return line if len(line) <= width else line[:width - 3] + "..."


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    argv = sys.argv[1:] if argv is None else argv
    limit, folders, show = None, [], False
    args = iter(argv)
    for arg in args:
        if arg == "--limit":
            value = next(args, "")
            if not (value.isascii() and value.isdigit() and int(value) >= 1):
                print("error: --limit needs a whole number of 1 or more", file=sys.stderr)
                return 2
            limit = int(value)
        elif arg == "--show-commands":
            show = True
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
    bash, commands = 0, Counter()
    for path in files:
        try:
            b, c = count_file(guard, path, limit)
        except OSError as e:
            problems.append(f"cannot read {path}: {e.strerror or e}")
            continue
        bash += b
        commands.update(c)
    print(f"transcripts: {len(files)}  Bash calls: {bash}  "
          f"retries after {limit}+ failures in a row: {sum(commands.values())}")
    for command, n in commands.most_common(10):
        text = f"  {redact(command)}" if show else ""
        print(f"  {n:5d}  {command_id(command)}{text}")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
