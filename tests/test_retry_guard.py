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
        """A tool call, and its result unless result is None; returns its tool_use id."""
        self.n += 1
        tid = f"toolu_{self.n}"
        self._write({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": name, "input": tool_input}]}})
        if result is not None:
            self.result(tid, error, result)
        return tid

    def batch(self, *calls):
        """One assistant message holding several tool calls (name, input), none answered yet;
        returns their tool_use ids."""
        ids, blocks = [], []
        for name, tool_input in calls:
            self.n += 1
            ids.append(f"toolu_{self.n}")
            blocks.append({"type": "tool_use", "id": ids[-1], "name": name, "input": tool_input})
        self._write({"type": "assistant", "message": {"content": blocks}})
        return ids

    def result(self, tid, error=None, result="out"):
        block = {"type": "tool_result", "tool_use_id": tid, "content": result}
        if error is not None:
            block["is_error"] = error
        self._write({"type": "user", "message": {"content": [block]}})

    def bash(self, command, fail=True, result=None):
        self.call("Bash", {"command": command}, error=True if fail else None,
                  result=result if result is not None else ("Exit code 1" if fail else "ok"))

    def compact(self):
        self._write({"type": "system", "subtype": "compact_boundary"})


def ask(guard, transcript, command, agent=None, tool_use_id=None):
    """The guard's answer for a Bash call: True when it lets the call through."""
    data = {"hook_event_name": "PreToolUse", "session_id": "s-1", "tool_name": "Bash",
            "tool_input": {"command": command}, "transcript_path": str(transcript.path)}
    if agent:
        data["agent_id"] = agent
    if tool_use_id:
        data["tool_use_id"] = tool_use_id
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


def test_the_pending_call_is_skipped_by_its_id(guard, t):
    for _ in range(3):
        t.bash("make")
    mine = t.call("Bash", {"command": "make"}, result=None)   # this call, already written
    assert not ask(guard, t, "make", tool_use_id=mine)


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
    assert "    2  " in done.stdout and " npm\n" in done.stdout
    assert "    1  " in done.stdout and " cargo\n" in done.stdout
    assert "npm test" not in done.stdout and "cargo build" not in done.stdout
    shown = count(str(tmp_path / "projects"), "--show-commands").stdout
    assert " npm  npm test\n" in shown and " cargo  cargo build\n" in shown
    assert "retries after 2+ failures in a row: 5" in count(str(tmp_path / "projects"), "--limit", "2").stdout


def test_retry_count_names_a_missing_or_empty_folder(tmp_path):
    done = count(str(tmp_path / "missing"))
    assert done.returncode == 1
    assert "not a folder" in done.stderr
    done = count(str(tmp_path))
    assert done.returncode == 1
    assert "no transcripts" in done.stderr
    assert count(str(tmp_path), "--limit", "0").returncode == 2


# Calls that have no result yet (review on PR #47)

def test_a_pending_edit_after_the_failures_lets_the_call_through(guard, t):
    for _ in range(3):
        t.bash("make")
    t.call("Edit", {"file_path": "/x.py", "old_string": "a", "new_string": "b"}, result=None)
    assert ask(guard, t, "make")
    t.call("Read", {"file_path": "/x.py"}, result=None)     # a pending read changes nothing
    assert ask(guard, t, "make")


def test_a_pending_read_does_not(guard, t):
    for _ in range(3):
        t.bash("make")
    t.call("Grep", {"pattern": "x"}, result=None)
    assert not ask(guard, t, "make")


def test_the_event_id_names_the_call_being_asked_about(guard, t):
    for _ in range(3):
        t.bash("make")
    other = t.call("Bash", {"command": "make"}, result=None)   # the same command, run beside
    mine = t.call("Bash", {"command": "make"}, result=None)
    assert ask(guard, t, "make", tool_use_id=mine)             # `other` may change things
    t.result(other, True, "Exit code 1")
    assert not ask(guard, t, "make", tool_use_id=mine)
    assert ask(guard, t, "make")                               # no id: is `mine` this call?


def test_another_ideal_umbrella_guards_deny_is_not_a_run(guard, t):
    for _ in range(3):
        t.bash("cat big.log", result="Ideal-Umbrella read guard: big.log has 90000 lines ...")
    assert ask(guard, t, "cat big.log")
    t.bash("make")
    t.bash("cat big.log", result="Ideal-Umbrella read guard: big.log has 90000 lines ...")
    t.bash("make")
    t.bash("make")
    assert not ask(guard, t, "make")


def test_only_the_newest_calls_are_looked_at(guard, t, monkeypatch):
    monkeypatch.setattr(guard, "MAX_CALLS", 5)
    for _ in range(3):
        t.bash("make")
    for _ in range(2):
        t.call("Read", {"file_path": "/x"})
    assert not ask(guard, t, "make")      # the newest 5: 3 failures and 2 reads
    t.call("Read", {"file_path": "/x"})
    assert ask(guard, t, "make")


# The offline replay matches the hook (review on PR #47)

@pytest.fixture
def counter():
    return load_module("retry_count", "scripts/retry_count.py")


def lines_of(path):
    with open(path, "rb") as f:
        return list(f)


def test_replay_uses_only_results_written_before_the_call(guard, counter, t):
    t.bash("make")
    t.bash("make")
    third = t.call("Bash", {"command": "make"}, result=None)
    fourth = t.call("Bash", {"command": "make"}, result=None)   # run beside the third
    t.result(third, True, "Exit code 1")
    t.result(fourth, True, "Exit code 1")
    bash, retries = counter.replay(guard, lines_of(t.path), 3)
    assert (bash, sum(retries.values())) == (4, 0)   # when the fourth was asked for, 2 had failed
    t.bash("make")
    assert sum(counter.replay(guard, lines_of(t.path), 3)[1].values()) == 1


def random_transcript(t, rng):
    """A session of calls with results that come late and out of order, compactions and a
    subagent's lines."""
    sub = Transcript.__new__(Transcript)
    sub.path, sub.agent, sub.n = t.path, "a1", 10000
    open_calls = []
    for _ in range(rng.randrange(60, 160)):
        who = sub if rng.random() < 0.2 else t
        roll = rng.random()
        ids = []
        if roll < 0.55:
            ids = [who.call("Bash", {"command": rng.choice(["make"] * 6 + ["pytest -q", "ls"])},
                            result=None)]
        elif roll < 0.68:
            ids = [who.call(rng.choice(["Read", "Read", "Grep", "Edit", "WebFetch"]), {"x": 1},
                            result=None)]
        elif roll < 0.76:
            # a batch: several calls in one message
            ids = who.batch(*[rng.choice([("Bash", {"command": "make"}), ("Read", {"x": 1}),
                                          ("Edit", {"x": 1}), ("Bash", {"command": "ls"})])
                              for _ in range(rng.randrange(2, 4))])
        elif roll < 0.79:
            who.compact()
            continue
        open_calls.extend((who, tid) for tid in ids)
        while open_calls and rng.random() < 0.85:
            owner, done = open_calls.pop(rng.randrange(len(open_calls)) if rng.random() < 0.2 else 0)
            fail = rng.random() < 0.85
            text = guard_text = "Exit code 1" if fail else "ok"
            if fail and rng.random() < 0.1:
                guard_text = "Ideal-Umbrella read guard: no"
            owner.result(done, True if fail else None, guard_text if fail else text)


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("tail", [None, 1500])
def test_replay_gives_the_hooks_answer_at_every_call(guard, counter, tmp_path, monkeypatch, seed, tail):
    import random
    if tail:
        monkeypatch.setattr(guard, "TAIL_BYTES", tail)
    monkeypatch.setattr(guard, "MAX_CALLS", 25)
    t = Transcript(tmp_path / "full.jsonl")
    random_transcript(t, random.Random(seed))
    lines = lines_of(t.path)
    denied = 0
    prefix = tmp_path / "prefix.jsonl"
    for i, raw in enumerate(lines):
        entry = json.loads(raw)
        blocks = entry.get("message", {}).get("content")
        if not isinstance(blocks, list):
            continue
        # The hook runs with the call's message written, and knows the call by its id.
        prefix.write_bytes(b"".join(lines[:i + 1]))
        p = Transcript.__new__(Transcript)
        p.path = prefix
        for block in blocks:
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                denied += not ask(guard, p, block["input"]["command"], agent=entry.get("agentId"),
                                  tool_use_id=block["id"])
    assert sum(counter.replay(guard, lines, 3)[1].values()) == denied


def test_the_random_sessions_do_reach_denies(guard, counter, tmp_path, monkeypatch):
    import random
    monkeypatch.setattr(guard, "MAX_CALLS", 25)
    total = 0
    for seed in range(12):
        t = Transcript(tmp_path / f"s{seed}.jsonl")
        random_transcript(t, random.Random(seed))
        total += sum(counter.replay(guard, lines_of(t.path), 3)[1].values())
    assert total >= 30      # else the comparison above proves little


def test_replay_time_and_memory_stay_linear(guard, counter):
    import time
    lines = []
    for i in range(30000):
        tid = f"toolu_{i}"
        name = "Read" if i % 3 else "Bash"
        lines.append(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": name, "input": {"command": "make"}}]}}).encode() + b"\n")
        lines.append(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "is_error": True, "content": "x"}]}}).encode() + b"\n")
    started = time.perf_counter()
    bash, retries = counter.replay(guard, iter(lines), 3)
    assert (bash, retries["make"]) == (10000, 9997)
    assert time.perf_counter() - started < 20


@pytest.mark.parametrize("command, secret", [
    ('curl -H "Authorization: Bearer abc123SECRETxyz" https://api.example.com', "abc123SECRETxyz"),
    ("mysql -u root -p hunter2 db", "hunter2"),
    ("mysql --password=hunter2 db", "hunter2"),
    ("API_KEY=s3cr3tvalue npm run deploy", "s3cr3tvalue"),
    ("export GITHUB_TOKEN='quoted secret'", "quoted secret"),
    ("git clone https://anatoli:pa55word@github.com/x/y.git", "pa55word"),
    ("gh auth login --with-token ghp_abcdefghij0123456789", "ghp_abcdefghij0123456789"),
    ("aws s3 ls --profile x AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
    ("echo dGhpcyBpcyBhIHNlY3JldCB2YWx1ZQ123 | base64 -d", "dGhpcyBpcyBhIHNlY3JldCB2YWx1ZQ123"),
])
def test_shown_commands_mask_likely_secrets(counter, command, secret):
    assert secret not in counter.redact(command, width=500)
    assert secret not in counter.command_id(command)


def test_the_command_id_shows_only_the_program(counter):
    assert counter.command_id("npm test --token=abc").endswith(" npm")
    assert counter.command_id("/usr/local/bin/pytest -q").endswith(" pytest")
    assert counter.command_id("SECRET=abc make").endswith(" ?")
    assert counter.command_id("npm a") != counter.command_id("npm b")
    assert counter.redact("make  test\n -j4") == "make test -j4"


def test_replay_skips_damaged_lines(guard, counter, t):
    for _ in range(4):
        t.bash("make")
        with open(t.path, "a", encoding="utf-8") as f:
            f.write('not json\n{"message": "text"}\n{"message": {"content": []}}\n[1]\n'
                    '{"message": {"content": [1, {"type": "tool_use"}]}}\n')
    assert counter.replay(guard, lines_of(t.path), 3) == (4, {"make": 1})


# Review round 2 on PR #47

def test_without_an_id_a_pending_copy_lets_the_call_through(guard, t):
    for _ in range(3):
        t.bash("make")
    assert not ask(guard, t, "make")            # nothing pending: denied with or without an id
    earlier = t.call("Bash", {"command": "make"}, result=None)
    # It may be this call, or an earlier run still going while this one is not written yet.
    assert ask(guard, t, "make")
    assert ask(guard, t, "make", tool_use_id="toolu_not_written_yet")
    assert not ask(guard, t, "make", tool_use_id=earlier)
    t.call("Bash", {"command": "make"}, result=None)
    assert ask(guard, t, "make")


def test_without_an_id_other_pending_calls_still_count_as_before(guard, t):
    for _ in range(3):
        t.bash("make")
    t.call("Grep", {"pattern": "x"}, result=None)
    assert not ask(guard, t, "make")
    t.call("Bash", {"command": "ls"}, result=None)
    assert ask(guard, t, "make")


def test_a_batch_with_an_edit_beside_the_command_is_let_through(guard, counter, t):
    for _ in range(3):
        t.bash("make")
    bash_id, edit_id = t.batch(("Bash", {"command": "make"}), ("Edit", {"file_path": "/x"}))
    assert ask(guard, t, "make", tool_use_id=bash_id)
    assert counter.replay(guard, lines_of(t.path), 3) == (4, {})
    t.result(bash_id, True, "Exit code 1")
    t.result(edit_id, None, "ok")
    first = t.batch(("Edit", {"file_path": "/x"}), ("Bash", {"command": "make"}))[1]
    assert ask(guard, t, "make", tool_use_id=first)
    assert counter.replay(guard, lines_of(t.path), 3) == (5, {})


def test_a_batch_of_reads_beside_the_command_is_not(guard, counter, t):
    for _ in range(3):
        t.bash("make")
    bash_id = t.batch(("Read", {"file_path": "/x"}), ("Bash", {"command": "make"}))[1]
    assert not ask(guard, t, "make", tool_use_id=bash_id)
    assert counter.replay(guard, lines_of(t.path), 3) == (4, {"make": 1})


def test_hash_only_leaves_the_program_out(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    t = Transcript(project / "a.jsonl")
    for _ in range(4):
        t.bash("deploy-secret-host.sh now")
    out = count(str(project), "--hash-only").stdout
    assert "deploy" not in out and "    1  " in out
    assert count(str(project), "--hash-only", "--show-commands").returncode == 2


# Review round 4 on PR #47 (Codex)

def test_an_older_pending_call_stops_the_deny_even_past_the_streak(guard, t):
    # A command started before the three failures may still change what make reads.
    slow = t.call("Bash", {"command": "sleep 30; touch fixed"}, result=None)
    for _ in range(3):
        t.bash("make")
    assert ask(guard, t, "make")
    mine = t.call("Bash", {"command": "make"}, result=None)
    assert ask(guard, t, "make", tool_use_id=mine)
    t.call("Read", {"x": 1}, result=None)          # a pending read changes nothing
    t.result(slow, None, "ok")
    assert not ask(guard, t, "make", tool_use_id=mine)
    t.result(mine, True, "Exit code 1")
    edit = t.call("Edit", {"x": 1}, result=None)
    for _ in range(3):
        t.bash("make")
    assert ask(guard, t, "make")
    t.result(edit, None, "ok")
    assert not ask(guard, t, "make")


def test_a_result_with_an_odd_id_is_skipped(guard, t):
    for _ in range(3):
        t.bash("make")
    for odd in ([], {}, 7, None):
        t._write({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": odd, "content": "x"}]}})
    assert not ask(guard, t, "make")


def test_retry_count_survives_an_odd_result_id(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    t = Transcript(project / "a.jsonl")
    for _ in range(4):
        t.bash("make")
    t._write({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": [], "content": "x"}]}})
    done = count(str(project))
    assert done.returncode == 0, done.stderr
    assert "Bash calls: 4  retries after 3+ failures in a row: 1" in done.stdout


def test_retry_count_counts_a_resumed_sessions_repeated_lines_once(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    t = Transcript(project / "a.jsonl")
    for _ in range(4):
        t.bash("make")
    lines = t.path.read_text(encoding="utf-8").splitlines()
    with_ids = [json.dumps({"uuid": f"u{i}", **json.loads(line)}) for i, line in enumerate(lines)]
    (project / "a.jsonl").write_text("\n".join(with_ids) + "\n", encoding="utf-8")
    # The resumed file repeats the history, then fails make once more.
    more = [json.dumps({"uuid": "n1", "type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "toolu_new", "name": "Bash", "input": {"command": "make"}}]}}),
            json.dumps({"uuid": "n2", "type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "toolu_new", "is_error": True,
                 "content": "Exit code 1"}]}})]
    (project / "b.jsonl").write_text("\n".join(with_ids + more) + "\n", encoding="utf-8")
    done = count(str(project))
    assert done.returncode == 0, done.stderr
    # 4 calls and 1 retry in a.jsonl; b.jsonl adds only its new call, judged with the history.
    assert "Bash calls: 5  retries after 3+ failures in a row: 2" in done.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
def test_print_config_command_runs_from_a_path_the_shell_would_change(tmp_path):
    import os
    import shutil
    odd = tmp_path / "check$TAG `true` $(true) it's"
    (odd / "hooks").mkdir(parents=True)
    shutil.copy(SCRIPT, odd / "hooks" / "retry_guard.py")
    os.symlink(sys.executable, odd / "python")
    done = subprocess.run([str(odd / "python"), "-I", str(odd / "hooks" / "retry_guard.py"),
                           "--print-config"], capture_output=True, env=clean_env(), timeout=30)
    assert done.returncode == 0, done.stderr
    command = json.loads(done.stdout)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    ran = subprocess.run(["sh", "-c", command + " --print-config"], capture_output=True,
                         env=clean_env(), timeout=30)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == json.loads(done.stdout)


def test_print_config_refuses_paths_bash_would_change_on_windows(guard, monkeypatch):
    monkeypatch.setattr(guard.os, "name", "nt")
    monkeypatch.setattr(guard, "__file__", "C:\\Users\\a$b\\hooks\\retry_guard.py")
    with pytest.raises(ValueError):
        guard.hook_config()
