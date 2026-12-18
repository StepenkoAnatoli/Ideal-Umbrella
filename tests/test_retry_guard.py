import json
import subprocess
import sys

import pytest

from conftest import ROOT, clean_env, load_module

SCRIPT = ROOT / "hooks" / "retry_guard.py"
COUNT = ROOT / "scripts" / "retry_count.py"


@pytest.fixture
def guard(tmp_path, monkeypatch):
    monkeypatch.setenv("IDEAL_UMBRELLA_RETRY_LOG", str(tmp_path / "guard.log"))
    return load_module("retry_guard", "hooks/retry_guard.py")


class Transcript:
    """A session transcript built call by call, as Claude Code writes it."""

    def __init__(self, path, agent=None):
        self.path, self.agent, self.n = path, agent, 0
        path.write_text('{"type": "user", "message": {"content": "hi"}}\n', encoding="utf-8")

    def _write(self, entry):
        if self.agent:
            entry.update(isSidechain=True, agentId=self.agent)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def call(self, name, tool_input, error=None, result="out"):
        """A tool call, and its result unless error is None and result is None."""
        self.n += 1
        tid = f"toolu_{self.n}"
        self._write({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": name, "input": tool_input}]}})
        if result is not None:
            block = {"type": "tool_result", "tool_use_id": tid, "content": result}
            if error is not None:
                block["is_error"] = error
            self._write({"type": "user", "message": {"content": [block]}})

    def bash(self, command, fail=True, result=None):
        self.call("Bash", {"command": command}, error=True if fail else None,
                  result=result if result is not None else ("Exit code 1" if fail else "ok"))

    def compact(self):
        self._write({"type": "system", "subtype": "compact_boundary"})


def ask(guard, transcript, command, agent=None):
    """The guard's answer for a Bash call: True when it lets the call through."""
    data = {"hook_event_name": "PreToolUse", "session_id": "s-1", "tool_name": "Bash",
            "tool_input": {"command": command}, "transcript_path": str(transcript.path)}
    if agent:
        data["agent_id"] = agent
    answer = guard.handle(data)
    if answer is None:
        return True
    decision = answer["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert guard.MARK in decision["permissionDecisionReason"]
    return False


def run(guard, transcript, command, agent=None):
    """One Bash call as Claude Code runs it: the hook, then a failed run or the deny's result."""
    allowed = ask(guard, transcript, command, agent)
    if allowed:
        transcript.bash(command)
    else:
        transcript.bash(command, result="PreToolUse hook denied: " + guard.REASON.format(count=3))
    return allowed


@pytest.fixture
def t(tmp_path):
    return Transcript(tmp_path / "t.jsonl")


def test_the_fourth_identical_failure_is_denied_once(guard, t):
    assert [run(guard, t, "pytest -q") for _ in range(3)] == [True, True, True]
    assert not run(guard, t, "pytest -q")          # 3 failures in a row: denied
    assert run(guard, t, "pytest -q")              # asked again: the safety valve
    assert run(guard, t, "pytest -q")
    assert run(guard, t, "pytest -q")
    assert not run(guard, t, "pytest -q")          # 3 more failures after the valve


def test_two_failures_are_not_enough(guard, t):
    t.bash("make")
    t.bash("make")
    assert ask(guard, t, "make")


@pytest.mark.parametrize("between", [
    ("Edit", {"file_path": "/x.py", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "/x.py", "content": "a"}),
    ("MultiEdit", {"file_path": "/x.py", "edits": []}),
    ("NotebookEdit", {"notebook_path": "/x.ipynb"}),
    ("Bash", {"command": "pip install requests"}),
    ("WebFetch", {"url": "https://example.com"}),
])
def test_a_change_in_between_starts_the_count_again(guard, t, between):
    t.bash("make")
    t.bash("make")
    t.call(*between)
    t.bash("make")
    assert ask(guard, t, "make")


@pytest.mark.parametrize("name", ["Read", "Grep", "Glob", "LS", "TodoWrite"])
def test_read_only_tools_in_between_do_not(guard, t, name):
    for _ in range(3):
        t.bash("make")
        t.call(name, {"pattern": "x"})
    assert not ask(guard, t, "make")


def test_a_run_that_worked_ends_the_streak(guard, t):
    t.bash("make")
    t.bash("make", fail=False)
    t.bash("make")
    t.bash("make")
    assert ask(guard, t, "make")


def test_only_the_same_command_counts(guard, t):
    for _ in range(3):
        t.bash("make test")
    assert ask(guard, t, "make lint")
    assert ask(guard, t, "make test --verbose")
    assert not ask(guard, t, "  make test  ")   # spaces at the ends are the same command


def test_a_result_without_is_error_is_not_a_failure(guard, t):
    for _ in range(3):
        t.call("Bash", {"command": "make"}, error=False, result="Exit code 1")
    assert ask(guard, t, "make")


def test_a_compaction_starts_the_count_again(guard, t):
    for _ in range(3):
        t.bash("make")
    t.compact()
    assert ask(guard, t, "make")


def test_the_pending_call_and_unanswered_calls_are_skipped(guard, t):
    for _ in range(3):
        t.bash("make")
    t.call("Bash", {"command": "make"}, result=None)   # this call, already in the transcript
    assert not ask(guard, t, "make")


def test_subagent_lines_are_kept_apart(guard, tmp_path):
    t = Transcript(tmp_path / "t.jsonl")
    sub = Transcript(tmp_path / "t.jsonl", agent="a1")
    sub.path = t.path
    for _ in range(3):
        sub.bash("make")
    assert ask(guard, t, "make")                   # the main chat never ran it
    assert not ask(guard, t, "make", agent="a1")   # the subagent did, three times
    assert ask(guard, t, "make", agent="a2")


def test_the_limit_can_be_set(guard, t, monkeypatch):
    t.bash("make")
    monkeypatch.setenv("IDEAL_UMBRELLA_RETRY_LIMIT", "1")
    assert not ask(guard, t, "make")
    monkeypatch.setenv("IDEAL_UMBRELLA_RETRY_LIMIT", "5")
    t.bash("make")
    assert ask(guard, t, "make")
    monkeypatch.setenv("IDEAL_UMBRELLA_RETRY_LIMIT", "0")   # not 1 or more: the default 3
    assert ask(guard, t, "make")
    t.bash("make")
    assert not ask(guard, t, "make")


def test_damaged_lines_and_other_shapes_are_skipped(guard, t):
    for _ in range(3):
        t.bash("make")
        with open(t.path, "a", encoding="utf-8") as f:
            f.write("not json\n" + "[" * 5000 + "\n" + '{"message": "text"}\n[1, 2]\n')
    assert not ask(guard, t, "make")


def test_only_the_tail_is_read(guard, t, monkeypatch):
    for _ in range(3):
        t.bash("make")
    monkeypatch.setattr(guard, "TAIL_BYTES", 10)
    assert guard.tool_calls(guard.tail_lines(str(t.path), guard.TAIL_BYTES)) == []


@pytest.mark.parametrize("data", [
    None, [], {"hook_event_name": "PostToolUse", "tool_name": "Bash"},
    {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "x"}},
    {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": " "}},
    {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "make"}},
])
def test_other_events_say_nothing(guard, data):
    assert guard.handle(data) is None


def hook(stdin, **env):
    return subprocess.run([sys.executable, "-I", str(SCRIPT)], input=stdin, capture_output=True,
                          env=clean_env(**env), timeout=30)


def test_the_hook_denies_from_the_command_line(t, tmp_path):
    for _ in range(3):
        t.bash("make")
    event = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "make"}, "transcript_path": str(t.path)})
    done = hook(event.encode(), IDEAL_UMBRELLA_RETRY_LOG=str(tmp_path / "log"))
    assert done.returncode == 0
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    off = hook(event.encode(), IDEAL_UMBRELLA_RETRY_GUARD="off",
               IDEAL_UMBRELLA_RETRY_LOG=str(tmp_path / "log"))
    assert (off.returncode, off.stdout) == (0, b"")


@pytest.mark.parametrize("stdin", [
    b"not json",
    json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "x"},
                "transcript_path": "/no/such/transcript.jsonl"}).encode(),
])
def test_an_error_lets_the_call_through_and_is_logged(stdin, tmp_path):
    log = tmp_path / "log"
    done = hook(stdin, IDEAL_UMBRELLA_RETRY_LOG=str(log))
    assert (done.returncode, done.stdout) == (0, b"")
    assert "unexpected error" in log.read_text(encoding="utf-8")


def test_print_config_names_bash_and_this_file():
    done = subprocess.run([sys.executable, "-I", str(SCRIPT), "--print-config"],
                          capture_output=True, env=clean_env(), timeout=30)
    assert done.returncode == 0
    entry = json.loads(done.stdout)["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == "Bash"
    assert "retry_guard.py" in entry["hooks"][0]["command"]
    assert " -I " in entry["hooks"][0]["command"]


def count(*args):
    return subprocess.run([sys.executable, "-I", str(COUNT), *args], capture_output=True,
                          text=True, encoding="utf-8", env=clean_env(), timeout=60)


def test_retry_count_replays_the_rule(tmp_path):
    project = tmp_path / "projects" / "p"
    project.mkdir(parents=True)
    t = Transcript(project / "a.jsonl")
    for _ in range(5):
        t.bash("npm test")
    t.bash("ls", fail=False)
    sub = Transcript(project / "b.jsonl", agent="a1")
    for _ in range(4):
        sub.bash("cargo build")
    done = count(str(tmp_path / "projects"))
    assert done.returncode == 0, done.stderr
    assert "transcripts: 2  Bash calls: 10  retries after 3+ failures in a row: 3" in done.stdout
    assert "    2  npm test" in done.stdout
    assert "    1  cargo build" in done.stdout
    assert "retries after 2+ failures in a row: 5" in count(str(tmp_path / "projects"), "--limit", "2").stdout


def test_retry_count_names_a_missing_or_empty_folder(tmp_path):
    done = count(str(tmp_path / "missing"))
    assert done.returncode == 1
    assert "not a folder" in done.stderr
    done = count(str(tmp_path))
    assert done.returncode == 1
    assert "no transcripts" in done.stderr
    assert count(str(tmp_path), "--limit", "0").returncode == 2
