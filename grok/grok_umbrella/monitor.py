"""Fail-open local hook. Persist numeric reminder state only, never prompts/tool results.

Grok Build discards additionalContext from an allowing UserPromptSubmit hook, so the
reminder is delivered from PostToolUse, whose additionalContext reaches the model next
to the tool result. The context estimate comes from the session's signals.json
(contextTokensUsed / contextWindowTokens), which Grok Build keeps per session.
"""
import hashlib
import json
import re
import sys
from pathlib import Path
from .storage import read_json, write_json

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_SIGNALS_BYTES = 1024 * 1024


def positive(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def session_context(home, session_id):
    """Find sessions/<encoded-cwd>/<session-id>/signals.json; absence is unknown, never zero."""
    if not isinstance(session_id, str) or not SESSION_ID.match(session_id) or session_id in (".", ".."):
        return None
    root = Path(home) / "sessions"
    if not root.is_dir():
        return None
    found = []
    for group in root.iterdir():
        candidate = group / session_id / "signals.json"
        if group.is_dir() and not group.is_symlink() and candidate.is_file() and not candidate.is_symlink():
            found.append(candidate)
    if not found:
        return None
    path = max(found, key=lambda p: p.stat().st_mtime_ns)
    if path.stat().st_size > MAX_SIGNALS_BYTES:
        return None
    try:
        data = read_json(path)
    except (ValueError, RecursionError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    tokens, window = data.get("contextTokensUsed"), positive(data.get("contextWindowTokens"))
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0 or not window:
        return None  # Need a reported window; don't guess a model's capacity.
    compactions = data.get("compactionCount")
    compactions = compactions if isinstance(compactions, int) and not isinstance(compactions, bool) else 0
    return {"tokens": tokens, "window": window, "compactions": compactions}


def is_post_tool_use(event):
    return event.get("hook_event_name") == "PostToolUse" or event.get("hookEventName") == "post_tool_use"


def handle(event, home, threshold=0.75):
    if not 0 < threshold < 1:
        raise ValueError("threshold must be between zero and one")
    if not is_post_tool_use(event):
        return {}
    session_id = event.get("sessionId")
    current = session_context(home, session_id)
    if not current:
        return {}
    state_path = Path(home) / "grok-umbrella/state" / (hashlib.sha256(session_id.encode()).hexdigest() + ".json")
    try:
        state = read_json(state_path)
        if not isinstance(state, dict):
            state = {}
    except (FileNotFoundError, ValueError):
        state = {}
    ratio = current["tokens"] / current["window"]
    band = int((ratio - threshold) / 0.10 + 1e-9) if ratio >= threshold else -1
    old_band = state.get("band", -1)
    dirty = "band" not in state or state.get("compactions") != current["compactions"]
    if "compactions" in state and state["compactions"] != current["compactions"]:
        old_band = -1  # A compaction starts a new context; earlier bands no longer apply.
    state = {"band": old_band, "compactions": current["compactions"]}
    if band < 0:
        if dirty or old_band != -1:
            state["band"] = -1
            write_json(state_path, state)
        return {}
    if band == old_band:
        return {}
    state["band"] = band
    write_json(state_path, state)
    note = ("Grok Umbrella: context is approximately "
            f"{current['tokens']:,}/{current['window']:,} tokens ({ratio:.0%}). "
            "At the next natural boundary, update a concise task checkpoint: objective, decisions, "
            "changed files, verification and next action. Continue the task. Preserve useful history "
            "and cache reuse; do not restart or compact solely to reduce this number.")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}


def run(home, threshold=0.75):
    try:
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("hook event exceeds 1 MiB")
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError("hook event is not an object")
        result = handle(event, home, threshold)
        if result:
            print(json.dumps(result))
    except Exception as error:
        # Never block the user's task or echo event contents, paths, or error data.
        print(f"Grok Umbrella: monitor unavailable ({type(error).__name__}); continuing.", file=sys.stderr)
    return 0
