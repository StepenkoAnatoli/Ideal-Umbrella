"""Ideal-Umbrella: stop Claude running the same failing shell command again and again.

Opt-in hook for PreToolUse with the matcher "Bash". A command that failed, run again with
nothing changed, nearly always fails the same way, and every retry makes the model read the
whole context once more. `config/CLAUDE.md` already says to stop after 3 failed attempts; a
rule is advice the model can skip, a denied call is not.

Before a Bash call the hook reads the end of the session transcript (TAIL_BYTES) and walks
back from the newest tool call, skipping the call being asked about (found by the event's
tool_use_id; without one, a pending run of the same command makes the hook let the call
through, since it cannot tell whether that run is this call). It counts the earlier runs of exactly the same command that
failed (their tool result is an error) and stops counting at the first of:
  - a run of the same command that worked;
  - any other Bash command (it may have changed what the command needs);
  - a file change (Edit, Write, MultiEdit, NotebookEdit);
  - any other tool, except the read-only ones (Read, Grep, Glob, LS, TodoWrite), which change
    nothing the command depends on, and calls another Ideal-Umbrella guard denied (they never
    ran);
  - a call that has no result yet and is not the one being asked about (an edit running
    beside the command may already have changed a file);
  - a compaction.
Only the newest MAX_CALLS tool calls in the read window are looked at.
When IDEAL_UMBRELLA_RETRY_LIMIT (default 3) or more failures are counted, it denies the call
once, with a reason that asks Claude to stop and say what fails, or to change something
first. The safety valve: when the newest failure in the count is this hook's own deny, the
call goes through, so a command that really must run again (waiting for a server) runs on
the next try. Any error, or a transcript it cannot read, lets the call through and is logged.

Only the agent that makes the call is looked at: the main chat when the event names no
agent, else the lines of that subagent (agentId). Lines of other agents are skipped.

Install: python -I hooks/retry_guard.py --print-config prints the hook entry to merge into
~/.claude/settings.json (or a project's .claude/settings.json). config/install.py does not
add it.

Stdlib only; run with `python -I`. It starts no process, opens no network connection and
keeps no state: everything it needs is in the transcript. It reads the event on stdin and the
last TAIL_BYTES of the transcript the event names, and writes only an error log,
~/.claude/ballast/retry_guard.log, capped at about 1 MB (follows CLAUDE_CONFIG_DIR).

The idea of watching for an agent stuck in a loop comes from gstack's runaway-stopper (MIT,
github.com/garrytan/gstack); no code was copied.

Environment:
  IDEAL_UMBRELLA_RETRY_GUARD   "off" turns the hook off
  IDEAL_UMBRELLA_RETRY_LIMIT   failed runs in a row before the next is denied (default 3)
  IDEAL_UMBRELLA_RETRY_LOG     override the error log path
"""
import collections
import datetime
import io
import json
import os
import re
import shlex
import sys
import traceback

TAIL_BYTES = 4 * 1024 * 1024
DEFAULT_LIMIT = 3
LOG_MAX_BYTES = 1024 * 1024
MARK = "Ideal-Umbrella retry guard"
# The deny of another Ideal-Umbrella guard (read guard, re-read guard): the command never ran.
SIBLING_MARK = re.compile(r"Ideal-Umbrella [a-z-]+ guard:")
# How many of the newest tool calls are looked at; older ones cannot change a deny in practice.
MAX_CALLS = 200
# Calls that change nothing; any other call (an edit, another command, a fetch) ends a streak.
READ_ONLY_TOOLS = {"Read", "Grep", "Glob", "LS", "TodoWrite"}

REASON = (
    MARK + ": this exact command has failed {count} times in a row with nothing changed in "
    "between, so running it again will most likely fail the same way. Stop and tell the user "
    "what fails and why, or change something first (a file, a setting, the command). If it "
    "really must run again unchanged (for example while a server starts), call it again and "
    "it will go through."
)


def config_dir():
    """CLAUDE_CONFIG_DIR when set, else ~/.claude (as hooks/context_check.py)."""
    value = os.environ.get("CLAUDE_CONFIG_DIR")
    if value:
        return os.path.realpath(os.path.expanduser(value))
    return os.path.join(os.path.expanduser("~"), ".claude")


def log_path():
    return os.environ.get("IDEAL_UMBRELLA_RETRY_LOG") or os.path.join(
        config_dir(), "ballast", "retry_guard.log")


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


def retry_limit():
    """IDEAL_UMBRELLA_RETRY_LIMIT as a whole number of 1 or more, else DEFAULT_LIMIT."""
    raw = (os.environ.get("IDEAL_UMBRELLA_RETRY_LIMIT") or "").strip()
    if raw.isascii() and raw.isdigit() and int(raw) >= 1:
        return int(raw)
    if raw:
        log(f"IDEAL_UMBRELLA_RETRY_LIMIT={raw!r} is not a whole number of 1 or more; using {DEFAULT_LIMIT}")
    return DEFAULT_LIMIT


def command_key(tool_input):
    """The command a Bash call runs, with the spaces at its ends dropped, or None."""
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    return command.strip()


def tail_lines(path, limit=TAIL_BYTES):
    """The transcript's last `limit` bytes as raw lines; a line cut by the start of the window
    is dropped. Raises OSError when the file cannot be read."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - limit)
        f.seek(start)
        data = f.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]
    return lines


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def parse(raw):
    """One transcript line as a dict, or None for a line that is blank, not JSON or not an
    object (a damaged or hand-edited line)."""
    if not raw.strip():
        return None
    try:
        entry = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) else None


def belongs(entry, agent):
    """Whether a transcript entry is one of `agent`'s (None: the main chat)."""
    if agent:
        return entry.get("agentId") == agent
    return not entry.get("isSidechain")


class Stream:
    """The recent tool calls of one agent, fed line by line in transcript order. Only the
    newest MAX_CALLS calls are kept, and a compaction drops everything before it. Each call is
    a dict with id, name, key (the command for Bash), offset (where its line starts), done (a
    result was seen), error, denied (the result is this hook's own deny) and sibling (another
    Ideal-Umbrella guard denied it, so it never ran)."""

    def __init__(self):
        self.calls = collections.deque(maxlen=MAX_CALLS)
        self.by_id = {}

    def feed(self, entry, offset=0):
        """Take one entry; return the tool calls it starts."""
        if entry.get("subtype") == "compact_boundary":
            self.calls.clear()
            self.by_id.clear()
            return []
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return []
        started = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                started.append(self._start(block, offset))
            elif block.get("type") == "tool_result":
                tid = block.get("tool_use_id")
                call = self.by_id.get(tid) if isinstance(tid, str) else None
                if call is not None:
                    text = _result_text(block.get("content"))
                    call["done"] = True
                    call["error"] = block.get("is_error") is True
                    call["denied"] = call["error"] and MARK in text
                    call["sibling"] = (call["error"] and not call["denied"]
                                       and SIBLING_MARK.search(text) is not None)
        return started

    def _start(self, block, offset):
        if len(self.calls) == self.calls.maxlen:
            self.by_id.pop(self.calls[0]["id"], None)
        tid = block.get("id") if isinstance(block.get("id"), str) else None
        call = {"id": tid, "name": block["name"], "offset": offset, "done": False,
                "error": False, "denied": False, "sibling": False,
                "key": command_key(block.get("input")) if block["name"] == "Bash" else None}
        self.calls.append(call)
        if tid is not None:
            self.by_id[tid] = call
        return call


def tool_calls(lines, agent=None):
    """The newest MAX_CALLS tool calls of one agent in `lines`, oldest first (see Stream)."""
    stream = Stream()
    for raw in lines:
        entry = parse(raw)
        if entry is not None and belongs(entry, agent):
            stream.feed(entry)
    return list(stream.calls)


def failed_streak(calls, key, current=None, since=None, limit=None):
    """(failures, valve): how many runs of `key` failed in a row before the call being asked
    about, by the rules in the module docstring, and whether the newest of them was this
    hook's deny. `current` is that call's tool_use id, when the event gives it; `since` leaves
    out calls whose line starts at or before that offset (the hook's read window); the walk
    stops once `limit` failures are counted, since more change nothing.

    A call without a result yet is skipped when it is the one being asked about (its id is
    `current`) or read-only. Any other pending call may already have changed something (an
    edit running beside the command, or an earlier run of the same command), so the count
    stops there and that is no reason to deny. Without `current` a pending run of `key`
    cannot be told from the call itself (the hook may run before or after its message is
    written), so it stops the count too: the guard fails open. Once `limit` failures are
    counted, the older calls in the window are still looked at for such a pending call (a
    command started before the failures may still be running), and one found there makes
    the count 0."""
    count, counting = 0, True
    for call in reversed(calls):
        if since is not None and call["offset"] <= since:
            break
        name = call["name"]
        if not call["done"]:
            if current is not None and call["id"] == current:
                continue
            if name in READ_ONLY_TOOLS:
                continue
            return (count if counting else 0), False
        if not counting:
            continue
        if name in READ_ONLY_TOOLS or call["sibling"]:
            continue
        if name != "Bash" or call["key"] != key or not call["error"]:
            break
        if call["denied"]:
            return count, count == 0
        count += 1
        if limit is not None and count >= limit:
            counting = False
    return count, False


def handle(data):
    """The hook's JSON answer for one event, or None to say nothing (the call goes ahead)."""
    if not isinstance(data, dict) or data.get("hook_event_name") != "PreToolUse":
        return None
    if data.get("tool_name") != "Bash":
        return None
    key = command_key(data.get("tool_input"))
    path = data.get("transcript_path")
    if key is None or not (isinstance(path, str) and path):
        return None
    agent = data.get("agent_id")
    current = data.get("tool_use_id")
    calls = tool_calls(tail_lines(path, TAIL_BYTES), agent if isinstance(agent, str) and agent else None)
    limit = retry_limit()
    count, valve = failed_streak(calls, key, current if isinstance(current, str) else None,
                                 limit=limit)
    if valve or count < limit:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON.format(count=count),
    }}


def hook_config():
    """The hook entry for settings.json, running this file with the current Python."""
    script = os.path.realpath(os.path.abspath(__file__))
    paths = (sys.executable, script)
    if os.name == "nt":
        # Claude Code runs hooks with bash on Windows too, and inside double quotes bash still
        # expands $name and `cmd` and halves a \\; a Windows path cannot hold a double quote.
        if any(c in p for p in paths for c in ('"', "$", "`", "\\\\")):
            raise ValueError("a path holds \", $, ` or \\\\, which the shell would change; "
                             "write the hook command by hand")
        command = '"{}" -I "{}"'.format(*paths)
    else:
        command = "{} -I {}".format(*map(shlex.quote, paths))
    entry = {"matcher": "Bash", "hooks": [{
        "type": "command",
        "command": command,
        "timeout": 10,
    }]}
    return {"hooks": {"PreToolUse": [entry]}}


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
        print("usage: python -I hooks/retry_guard.py [--print-config]  (as a hook: no arguments)",
              file=sys.stderr)
        return 2
    try:
        if os.environ.get("IDEAL_UMBRELLA_RETRY_GUARD", "").strip().lower() == "off":
            return 0
        # Claude Code sends UTF-8; decode it as such whatever the locale (cp1252 on Windows).
        stdin = getattr(sys.stdin, "buffer", None)
        data = json.load(io.TextIOWrapper(stdin, encoding="utf-8") if stdin is not None else sys.stdin)
        answer = handle(data)
        if answer is not None:
            print(json.dumps(answer))
    except Exception:
        # Never block a command because of this hook: leave a trace and let the call through.
        log("unexpected error: " + traceback.format_exc().strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
