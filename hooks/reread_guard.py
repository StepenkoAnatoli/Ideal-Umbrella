"""Ideal-Umbrella: stop Claude reading a file again when it has not changed since it last
read the same lines in this session.

Opt-in hook for PreToolUse and PostToolUse, both with the matcher "Read". Claude Code sends
the whole file again on every Read, even when nothing in it changed, and every later call of
the session pays for the copy. This hook hashes the file just before each Read (PreToolUse)
and again just after it (PostToolUse); when the two hashes match it remembers the read: the
file, the arguments (offset, limit, pages), the SHA-256 and how far the transcript had got. A
file that changed while it was being read is not remembered. On the next Read with the same arguments (PreToolUse) it denies the call when:
  - the file's SHA-256 is unchanged (an Edit, a Write or a shell command that changed it lets
    the read through);
  - the transcript holds no compaction since that read (a compaction drops the old result);
  - the same agent made both reads (a subagent has its own context);
  - the earlier record has not already been denied once.
The last rule is the safety valve: Claude Code can clear old tool results from a long
context, so a Read asked for again right after a deny goes through. The deny reason tells
Claude so.

Only exact repeats are denied: a read of other lines, or a whole read after a part read, goes
through. Any error lets the call through and is logged.

Install: python -I hooks/reread_guard.py --print-config prints the hook entries to merge into
~/.claude/settings.json (or a project's .claude/settings.json). config/install.py does not add
them.

Stdlib only; run with `python -I`. It starts no process and opens no network connection. It
reads the event on stdin, the file being read (to hash it, up to MAX_FILE_BYTES) and the part
of the transcript written since the earlier read (up to SCAN_BYTES). It writes one small state
file per session under ~/.claude/ballast/state/ (reread-<session>.json, at most MAX_ENTRIES
reads, removed after 30 days) and an error log, ~/.claude/ballast/reread_guard.log, capped at
about 1 MB (both follow CLAUDE_CONFIG_DIR).

Environment:
  IDEAL_UMBRELLA_REREAD_GUARD  "off" turns the hook off
  IDEAL_UMBRELLA_STATE_DIR     override the per-session state folder (tests)
  IDEAL_UMBRELLA_REREAD_LOG    override the error log path
"""
import datetime
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import traceback

MAX_FILE_BYTES = 32 * 1024 * 1024   # a larger file is not hashed: its reads always go through
SCAN_BYTES = 16 * 1024 * 1024       # more transcript than this since the read: treat it as stale
MAX_ENTRIES = 500                   # reads remembered per session; the oldest go first
STATE_MAX_AGE = 30 * 24 * 3600
LOG_MAX_BYTES = 1024 * 1024
STATE_PREFIX = "reread-"
COMPACT_MARK = b'"compact_boundary"'

REASON = (
    "Ideal-Umbrella: {name} has not changed since you read it with these same arguments "
    "earlier in this session, so that result is still current; use it instead of reading "
    "again. If that result is no longer in your context, call Read again with the same "
    "arguments and it will go through."
)


def config_dir():
    """CLAUDE_CONFIG_DIR when set, else ~/.claude (as hooks/context_check.py)."""
    value = os.environ.get("CLAUDE_CONFIG_DIR")
    if value:
        return os.path.realpath(os.path.expanduser(value))
    return os.path.join(os.path.expanduser("~"), ".claude")


def state_dir():
    return os.environ.get("IDEAL_UMBRELLA_STATE_DIR") or os.path.join(config_dir(), "ballast", "state")


def log_path():
    return os.environ.get("IDEAL_UMBRELLA_REREAD_LOG") or os.path.join(
        os.path.dirname(state_dir()), "reread_guard.log")


def log(message):
    """Append one line to the log; True when it was written. Logging never breaks a call."""
    try:
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
            with open(path, "rb") as f:
                f.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
                tail = f.read().split(b"\n", 1)[-1]
            with open(path, "wb") as f:
                f.write(tail)
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{stamp} {message}\n")
        return True
    except Exception:
        return False


def file_digest(path):
    """SHA-256 of the file's bytes, or None when it is not a regular file, cannot be read or is
    larger than MAX_FILE_BYTES."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE_BYTES:
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def read_key(data):
    """(key, file path) for a Read event, or (None, None). The key holds the agent and every
    argument that changes what Read returns, so only an exact repeat matches."""
    tool_input = data.get("tool_input")
    if data.get("tool_name") != "Read" or not isinstance(tool_input, dict):
        return None, None
    path = tool_input.get("file_path")
    if not isinstance(path, str) or not path:
        return None, None
    if not os.path.isabs(path):
        cwd = data.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            return None, None
        path = os.path.join(cwd, path)
    path = os.path.normcase(os.path.realpath(path))
    args = [tool_input.get(name) for name in ("offset", "limit", "pages")]
    agent = data.get("agent_id")
    key = json.dumps([agent if isinstance(agent, str) else "", path, args], sort_keys=True)
    return key, path


def session_name(data):
    return "".join(c for c in str(data.get("session_id", "")) if c.isalnum() or c == "-")


def transcript_size(data):
    path = data.get("transcript_path")
    try:
        return os.path.getsize(path) if isinstance(path, str) and path else None
    except OSError:
        return None


def compacted_since(data, offset):
    """True unless the transcript is there, has not shrunk, and holds no compaction after
    `offset` within SCAN_BYTES. Anything it cannot check counts as compacted, so the read
    goes through."""
    path = data.get("transcript_path")
    if not (isinstance(path, str) and path and isinstance(offset, int) and offset >= 0):
        return True
    try:
        size = os.path.getsize(path)
        if size < offset or size - offset > SCAN_BYTES:
            return True
        with open(path, "rb") as f:
            f.seek(offset)
            return COMPACT_MARK in f.read()
    except OSError:
        return True


def load_state(path):
    """The session's reads, or {} when the file is missing, unreadable or not the expected
    shape (a damaged state file must not stop a Read)."""
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path, state):
    """Write the state whole (temp file, then rename), keeping the newest MAX_ENTRIES reads."""
    if len(state) > MAX_ENTRIES:
        state = dict(list(state.items())[-MAX_ENTRIES:])
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".reread-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def prune_state(folder):
    """Drop this hook's state files not touched for STATE_MAX_AGE."""
    try:
        cutoff = time.time() - STATE_MAX_AGE
        with os.scandir(folder) as entries:
            for entry in entries:
                if (entry.name.startswith(STATE_PREFIX) and entry.is_file()
                        and entry.stat().st_mtime < cutoff):
                    os.remove(entry.path)
    except OSError:
        pass


def handle(data):
    """The hook's JSON answer for one event, or None to say nothing (the call goes ahead)."""
    if not isinstance(data, dict):
        return None
    session = session_name(data)
    key, path = read_key(data)
    if not (session and key):
        return None
    state_path = os.path.join(state_dir(), STATE_PREFIX + session + ".json")
    event = data.get("hook_event_name")
    if event == "PostToolUse":
        digest = file_digest(path)
        at = transcript_size(data)
        state = load_state(state_path)
        record = state.pop(key, None)   # re-insert, so the newest read is last and kept longest
        before = record.get("pre") if isinstance(record, dict) else None
        # Store the read only when the file hashed the same just before the Read ran and just
        # after it: then the bytes Read returned are the bytes hashed. A file that changed in
        # between (another session, an editor) is not stored, so its next Read goes through.
        if digest is not None and digest == before and at is not None:
            state[key] = {"sha256": digest, "at": at, "denied": False}
        save_state(state_path, state)
        prune_state(state_dir())
        return None
    if event != "PreToolUse":
        return None
    state = load_state(state_path)
    record = state.get(key)
    digest = file_digest(path)
    stored = record.get("sha256") if isinstance(record, dict) else None
    if (not isinstance(stored, str) or digest is None or stored != digest
            or record.get("denied") is not False or compacted_since(data, record.get("at"))):
        # Never read, already denied once, damaged, changed, unhashable or compacted: the Read
        # goes ahead. Note the hash now, so PostToolUse can check the file did not change
        # while it was read.
        state.pop(key, None)
        state[key] = {"pre": digest}
        save_state(state_path, state)
        return None
    record["denied"] = True
    save_state(state_path, state)
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON.format(name=os.path.basename(path)),
    }}


def hook_config():
    """The hook entries for settings.json, running this file with the current Python."""
    script = os.path.realpath(os.path.abspath(__file__))
    if '"' in script or '"' in sys.executable:
        raise ValueError("a path holds a double quote; write the hook command by hand")
    entry = {"matcher": "Read", "hooks": [{
        "type": "command",
        "command": f'"{sys.executable}" -I "{script}"',
        "timeout": 10,
    }]}
    return {"hooks": {"PreToolUse": [entry], "PostToolUse": [entry]}}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # The JSON printed is ASCII, but keep the rule every script follows: UTF-8 output.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if argv == ["--print-config"]:
        try:
            print(json.dumps(hook_config(), indent=2))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0
    if argv:
        print("usage: python -I hooks/reread_guard.py [--print-config]  (as a hook: no arguments)",
              file=sys.stderr)
        return 2
    try:
        if os.environ.get("IDEAL_UMBRELLA_REREAD_GUARD", "").strip().lower() == "off":
            return 0
        # Claude Code sends UTF-8; decode it as such whatever the locale (cp1252 on Windows).
        stdin = getattr(sys.stdin, "buffer", None)
        data = json.load(io.TextIOWrapper(stdin, encoding="utf-8") if stdin is not None else sys.stdin)
        answer = handle(data)
        if answer is not None:
            print(json.dumps(answer))
    except Exception:
        # Never block a Read because of this hook: leave a trace and let the call through.
        log("unexpected error: " + traceback.format_exc().strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
