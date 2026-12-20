"""Count shell commands that were run again after failing several times in a row.

Usage: python -I scripts/retry_count.py [FOLDER ...] [--limit N] [--show-commands | --hash-only]

Reads every transcript (*.jsonl) under each FOLDER (default: the `projects` folder in
~/.claude, or in CLAUDE_CONFIG_DIR) and replays `hooks/retry_guard.py`'s rule on it: a Bash
call is a "retry past the limit" when the same command had already failed N times in a row
(default 3) with nothing changed in between, so the retry guard would have denied it. The
replay goes line by line in transcript order, so each call is judged only on the results
written before it, with the same read window and call limit as the hook; each subagent's
lines are replayed on their own. A resumed session's transcript can repeat the lines of the
one it continues: a line whose uuid was already read is replayed again, so later calls are
judged with that history, but its calls are counted once.

The commands retried most are listed by a short hash and the name of the program they run,
never by their text, since a command can hold a password or a token. --hash-only leaves the
program name out too, for a report you pass on. --show-commands adds the text with likely
secrets masked; masking is best effort and is not a way to clean a transcript, so keep that
output to yourself.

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


def replay(guard, lines, limit, seen=None):
    """(bash calls, Counter of command -> retries past the limit) for one transcript, given as
    raw lines in order. Each Bash call is judged the way the hook judges it when Claude asks
    for it, with the message that holds the call already written: on that whole message
    (calls beside it in the same batch are pending) and the lines before it, never on a later
    line, within the hook's read window (guard.TAIL_BYTES back from the end of that message)
    and its last guard.MAX_CALLS calls, finding the call by its tool_use id. If Claude Code
    ran the hook before writing the message, the hook would see fewer pending calls and could
    deny more, never less, so this count is a lower bound. Memory and time grow with the
    transcript's length, not its square. `seen` holds the uuids of lines already counted (in
    another file); such a line is replayed but its calls are not counted again."""
    seen = set() if seen is None else seen
    streams = {}
    bash, retries, offset = 0, Counter(), 0
    for raw in lines:
        offset += len(raw)
        entry = guard.parse(raw)
        if entry is None:
            continue
        uuid = entry.get("uuid")
        repeat = isinstance(uuid, str) and bool(uuid) and uuid in seen
        if isinstance(uuid, str) and uuid:
            seen.add(uuid)
        owners = []
        if guard.belongs(entry, None):
            owners.append(None)
        agent = entry.get("agentId")
        if isinstance(agent, str) and agent:
            owners.append(agent)
        since = offset - guard.TAIL_BYTES if offset > guard.TAIL_BYTES else None
        for owner in owners:
            stream = streams.setdefault(owner, guard.Stream())
            for call in stream.feed(entry, offset - len(raw)):
                if repeat or call["name"] != "Bash" or call["key"] is None:
                    continue
                bash += 1
                count, valve = guard.failed_streak(stream.calls, call["key"], current=call["id"],
                                                   since=since, limit=limit)
                if not valve and count >= limit:
                    retries[call["key"]] += 1
    return bash, retries


def read_lines(path):
    """The transcript's lines as bytes, each with its line break, read a line at a time."""
    with open(path, "rb") as f:
        yield from f


def count_file(guard, path, limit, seen=None):
    """(bash calls, Counter of command -> retries past the limit) for one transcript."""
    return replay(guard, read_lines(path), limit, seen)


def command_id(command, hash_only=False):
    """A short, stable name for a command that shows nothing of its text but the program
    (nothing at all with hash_only)."""
    digest = hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    if hash_only:
        return digest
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
    limit, folders, show, hash_only = None, [], False, False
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
        elif arg == "--hash-only":
            hash_only = True
        elif arg in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        else:
            folders.append(arg)
    if show and hash_only:
        print("error: --show-commands and --hash-only go against each other", file=sys.stderr)
        return 2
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
    bash, commands, seen = 0, Counter(), set()
    for path in files:
        try:
            b, c = count_file(guard, path, limit, seen)
        except OSError as e:
            problems.append(f"cannot read {path}: {e.strerror or e}")
            continue
        except Exception as e:  # a transcript is untrusted input: name it, go on to the next
            problems.append(f"cannot replay {path}: {type(e).__name__}")
            continue
        bash += b
        commands.update(c)
    print(f"transcripts: {len(files)}  Bash calls: {bash}  "
          f"retries after {limit}+ failures in a row: {sum(commands.values())}")
    for command, n in commands.most_common(10):
        text = f"  {redact(command)}" if show else ""
        print(f"  {n:5d}  {command_id(command, hash_only)}{text}")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
