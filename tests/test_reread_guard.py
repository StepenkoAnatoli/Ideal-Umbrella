import json
import os
import subprocess
import sys

import pytest

from conftest import ROOT, clean_env, load_module

SCRIPT = ROOT / "hooks" / "reread_guard.py"


@pytest.fixture
def guard(tmp_path, monkeypatch):
    monkeypatch.setenv("IDEAL_UMBRELLA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("IDEAL_UMBRELLA_REREAD_LOG", str(tmp_path / "guard.log"))
    return load_module("reread_guard", "hooks/reread_guard.py")


@pytest.fixture
def files(tmp_path):
    source = tmp_path / "code.py"
    source.write_text("print('hello')\n" * 20, encoding="utf-8")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text('{"type": "user"}\n', encoding="utf-8")
    return source, transcript


def event(name, source, transcript, **tool_input):
    tool_input.setdefault("file_path", str(source))
    return {"hook_event_name": name, "session_id": "s-1", "transcript_path": str(transcript),
            "tool_name": "Read", "tool_input": tool_input, "cwd": str(source.parent)}


def read(guard, source, transcript, **tool_input):
    """One Read as Claude Code runs it: PreToolUse, then (when allowed) PostToolUse.
    Returns True when the hook let it through."""
    answer = guard.handle(event("PreToolUse", source, transcript, **tool_input))
    if answer is not None:
        decision = answer["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        assert source.name in decision["permissionDecisionReason"]
        return False
    assert guard.handle(event("PostToolUse", source, transcript, **tool_input)) is None
    return True


def test_an_unchanged_repeat_is_denied_once_then_allowed(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    assert not read(guard, source, transcript)   # unchanged: denied
    assert read(guard, source, transcript)       # asked again: the safety valve lets it through
    assert not read(guard, source, transcript)   # a fresh record, so the next repeat is denied


def test_a_changed_file_is_read_again(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    source.write_text("print('changed')\n", encoding="utf-8")
    assert read(guard, source, transcript)


def test_other_arguments_are_a_different_read(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    assert read(guard, source, transcript, offset=5, limit=3)
    assert read(guard, source, transcript, offset=5, limit=4)
    assert not read(guard, source, transcript, offset=5, limit=3)


def test_a_compaction_since_the_read_lets_it_through(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    with open(transcript, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "system", "subtype": "compact_boundary"}) + "\n")
    assert read(guard, source, transcript)


def test_other_transcript_lines_do_not_count_as_compaction(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    with open(transcript, "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "message": {"content": "more"}}) + "\n")
    assert not read(guard, source, transcript)


def test_a_shrunk_or_missing_transcript_lets_it_through(guard, files):
    source, transcript = files
    transcript.write_text('{"type": "user", "pad": "' + "x" * 200 + '"}\n', encoding="utf-8")
    assert read(guard, source, transcript)
    transcript.write_text("{}\n", encoding="utf-8")
    assert read(guard, source, transcript)
    transcript.unlink()
    assert guard.handle(event("PreToolUse", source, transcript)) is None


def test_a_subagent_has_its_own_reads(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    sub = event("PreToolUse", source, transcript)
    sub["agent_id"] = "agent-7"
    assert guard.handle(sub) is None


def test_a_relative_path_is_taken_from_cwd(guard, files):
    source, transcript = files
    assert read(guard, source, transcript)
    assert not read(guard, source, transcript, file_path=source.name)


def test_other_tools_and_odd_events_say_nothing(guard, files):
    source, transcript = files
    assert guard.handle(None) is None
    assert guard.handle([]) is None
    other = event("PreToolUse", source, transcript)
    other["tool_name"] = "Edit"
    assert guard.handle(other) is None
    for bad in ({"tool_input": None}, {"tool_input": {"file_path": 7}}, {"session_id": "../.."}, {"session_id": ""}):
        odd = event("PreToolUse", source, transcript)
        odd.update(bad)
        assert guard.handle(odd) is None
    no_cwd = event("PreToolUse", source, transcript, file_path="code.py")
    del no_cwd["cwd"]
    assert guard.handle(no_cwd) is None


def test_a_damaged_state_file_lets_reads_through(guard, files, tmp_path):
    source, transcript = files
    assert read(guard, source, transcript)
    state = tmp_path / "state" / "reread-s-1.json"
    for damaged in ("not json", "[1, 2]", "[" * 100000):
        state.write_text(damaged, encoding="utf-8")
        assert guard.handle(event("PreToolUse", source, transcript)) is None
    state.write_bytes(b"\xff\xfe broken")
    assert guard.handle(event("PreToolUse", source, transcript)) is None


def test_a_too_large_or_missing_file_is_never_denied(guard, files, monkeypatch):
    source, transcript = files
    monkeypatch.setattr(guard, "MAX_FILE_BYTES", 10)
    assert read(guard, source, transcript)
    assert read(guard, source, transcript)
    monkeypatch.setattr(guard, "MAX_FILE_BYTES", 32 * 1024 * 1024)
    missing = source.parent / "gone.py"
    assert guard.handle(event("PreToolUse", missing, transcript)) is None


def test_the_state_keeps_the_newest_reads(guard, files, monkeypatch, tmp_path):
    source, transcript = files
    monkeypatch.setattr(guard, "MAX_ENTRIES", 3)
    for offset in range(1, 6):
        assert read(guard, source, transcript, offset=offset)
    state = json.loads((tmp_path / "state" / "reread-s-1.json").read_text(encoding="utf-8"))
    assert len(state) == 3
    assert not read(guard, source, transcript, offset=5)
    assert read(guard, source, transcript, offset=1)   # forgotten, so read again


def test_print_config_names_both_events(guard, capsys):
    assert guard.main(["--print-config"]) == 0
    config = json.loads(capsys.readouterr().out)
    for name in ("PreToolUse", "PostToolUse"):
        (entry,) = config["hooks"][name]
        assert entry["matcher"] == "Read"
        assert "reread_guard.py" in entry["hooks"][0]["command"]
        assert " -I " in entry["hooks"][0]["command"]
    assert guard.main(["--bogus"]) == 2


def run_hook(payload, tmp_path, **env):
    return subprocess.run([sys.executable, "-I", str(SCRIPT)], input=payload, capture_output=True,
                          env=clean_env(IDEAL_UMBRELLA_STATE_DIR=str(tmp_path / "state"),
                                        IDEAL_UMBRELLA_REREAD_LOG=str(tmp_path / "guard.log"), **env),
                          timeout=60)


def test_the_script_denies_a_repeat_and_never_fails(files, tmp_path):
    source, transcript = files
    pre = json.dumps(event("PreToolUse", source, transcript)).encode("utf-8")
    post = json.dumps(event("PostToolUse", source, transcript)).encode("utf-8")
    assert run_hook(pre, tmp_path).stdout == b""
    assert run_hook(post, tmp_path).stdout == b""
    denied = run_hook(pre, tmp_path)
    assert denied.returncode == 0
    assert json.loads(denied.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    off = run_hook(pre, tmp_path, IDEAL_UMBRELLA_REREAD_GUARD="off")
    assert off.returncode == 0 and off.stdout == b""
    for bad in (b"", b"not json", b"[" * 100000, b"\xff\xfe"):
        result = run_hook(bad, tmp_path)
        assert result.returncode == 0 and result.stdout == b""
    assert "unexpected error" in (tmp_path / "guard.log").read_text(encoding="utf-8")


def test_a_non_ascii_path_works(guard, tmp_path):
    source = tmp_path / "קובץ-é.py"
    source.write_text("x = 1\n", encoding="utf-8")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")
    assert read(guard, source, transcript)
    assert not read(guard, source, transcript)


def test_old_state_files_are_pruned(guard, files, tmp_path):
    source, transcript = files
    folder = tmp_path / "state"
    folder.mkdir()
    old = folder / "reread-old.json"
    other = folder / "someone-else"
    for path in (old, other):
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (0, 0))
    assert read(guard, source, transcript)
    assert not old.exists()
    assert other.exists()   # only this hook's own files


def test_a_file_changed_during_the_read_is_not_cached(guard, files):
    # Codex P2 on #46: the file changes after Read took its bytes but before PostToolUse hashes
    # it, so the stored hash would belong to content Claude never saw.
    source, transcript = files
    assert guard.handle(event("PreToolUse", source, transcript)) is None
    source.write_text("print('changed while reading')\n", encoding="utf-8")
    assert guard.handle(event("PostToolUse", source, transcript)) is None
    assert read(guard, source, transcript)        # not denied: the old result is not current


def test_a_read_with_no_pretooluse_is_not_cached(guard, files):
    # Without the PreToolUse hash there is nothing to tie the result to, so nothing is stored.
    source, transcript = files
    assert guard.handle(event("PostToolUse", source, transcript)) is None
    assert read(guard, source, transcript)


@pytest.mark.parametrize("record", [
    {"denied": False, "at": 0},
    {"denied": False, "at": 0, "sha256": None},
    {"denied": False, "at": 0, "sha256": 5},
])
def test_a_record_without_a_hash_never_denies(guard, files, tmp_path, record):
    # Codex P2 on #46: a stored hash of None matched file_digest() of None (missing, unreadable
    # or too large file) and denied the Read.
    source, transcript = files
    key, _ = guard.read_key(event("PreToolUse", source, transcript))
    state = tmp_path / "state" / "reread-s-1.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({key: record}), encoding="utf-8")
    source.unlink()
    assert guard.handle(event("PreToolUse", source, transcript)) is None
