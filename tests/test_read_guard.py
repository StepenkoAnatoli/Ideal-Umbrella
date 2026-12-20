"""hooks/read_guard.py: a whole read of a big file is denied, a part read or a filtered one passes,
and the hook never blocks by mistake (any error ends with exit 0 and no output)."""
import json
import os
import subprocess
import sys

import pytest

from conftest import ROOT, clean_env, link_or_skip, load_module

HOOK = ROOT / "hooks" / "read_guard.py"


def run_hook(event, stdin=None, **env_extra):
    payload = stdin if stdin is not None else json.dumps(event)
    return subprocess.run(
        [sys.executable, "-I", str(HOOK)],
        input=payload,
        cwd=ROOT,
        env=clean_env(**env_extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def decision(result):
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return None
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    return out


def denied(result):
    out = decision(result)
    return out is not None and out["permissionDecision"] == "deny"


@pytest.fixture
def files(tmp_path):
    big = tmp_path / "big.py"
    big.write_text("".join(f"line_{n} = {n}\n" for n in range(1, 1001)), encoding="utf-8")
    small = tmp_path / "small.py"
    small.write_text("".join(f"x{n} = {n}\n" for n in range(1, 101)), encoding="utf-8")
    return tmp_path, big, small


def read_event(path, cwd, **tool_input):
    return {"tool_name": "Read", "tool_input": {"file_path": str(path), **tool_input}, "cwd": str(cwd)}


def bash_event(command, cwd):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}


# ---------------------------------------------------------------- Read

def test_whole_read_of_a_big_file_is_denied(files):
    tmp, big, _ = files
    out = decision(run_hook(read_event(big, tmp)))
    assert out["permissionDecision"] == "deny"
    reason = out["permissionDecisionReason"]
    assert "1,000 lines" in reason
    assert "offset" in reason and "350" in reason


def test_small_file_passes(files):
    tmp, _, small = files
    assert decision(run_hook(read_event(small, tmp))) is None


def test_part_read_with_a_small_limit_passes(files):
    tmp, big, _ = files
    assert decision(run_hook(read_event(big, tmp, offset=400, limit=200))) is None
    assert decision(run_hook(read_event(big, tmp, limit=350))) is None


def test_limit_over_the_threshold_is_denied(files):
    tmp, big, _ = files
    assert denied(run_hook(read_event(big, tmp, limit=800)))


def test_offset_near_the_end_passes_without_a_limit(files):
    tmp, big, _ = files
    assert decision(run_hook(read_event(big, tmp, offset=900))) is None
    assert denied(run_hook(read_event(big, tmp, offset=100)))


def test_relative_path_resolves_against_cwd(files):
    tmp, _, _ = files
    assert denied(run_hook(read_event("big.py", tmp)))


def test_threshold_comes_from_the_environment(files):
    tmp, big, small = files
    assert decision(run_hook(read_event(big, tmp), IDEAL_UMBRELLA_READ_MAX_LINES="5000")) is None
    assert denied(run_hook(read_event(small, tmp), IDEAL_UMBRELLA_READ_MAX_LINES="50"))
    assert denied(run_hook(read_event(big, tmp), IDEAL_UMBRELLA_READ_MAX_LINES="nonsense"))


def test_off_switch(files):
    tmp, big, _ = files
    assert decision(run_hook(read_event(big, tmp), IDEAL_UMBRELLA_READ_GUARD="off")) is None


def test_last_line_without_a_line_break_counts(tmp_path):
    f = tmp_path / "edge.txt"
    f.write_text("\n".join("a" for _ in range(351)), encoding="utf-8")   # 351 lines, no final \n
    assert denied(run_hook(read_event(f, tmp_path)))
    f.write_text("\n".join("a" for _ in range(350)), encoding="utf-8")
    assert decision(run_hook(read_event(f, tmp_path))) is None


@pytest.mark.parametrize("name", ["pic.png", "doc.pdf", "nb.ipynb"])
def test_images_pdfs_and_notebooks_pass(tmp_path, name):
    f = tmp_path / name
    f.write_text("x\n" * 2000, encoding="utf-8")
    assert decision(run_hook(read_event(f, tmp_path))) is None


def test_binary_file_passes(tmp_path):
    f = tmp_path / "blob.bin"
    f.write_bytes(b"\0\1\2\n" * 5000)
    assert decision(run_hook(read_event(f, tmp_path))) is None


def test_missing_file_and_directory_pass(tmp_path):
    assert decision(run_hook(read_event(tmp_path / "nope.py", tmp_path))) is None
    assert decision(run_hook(read_event(tmp_path, tmp_path))) is None


def test_non_utf8_text_is_still_counted(tmp_path):
    f = tmp_path / "latin1.txt"
    f.write_bytes("caf\xe9\n".encode("latin-1") * 600)
    assert denied(run_hook(read_event(f, tmp_path)))


def test_reason_mentions_bulk_read_only_with_a_key(files):
    tmp, big, _ = files
    without = decision(run_hook(read_event(big, tmp)))["permissionDecisionReason"]
    assert "bulk_read.py" not in without
    with_key = decision(run_hook(read_event(big, tmp), IDEAL_UMBRELLA_API_KEY="k"))
    assert "bulk_read.py" in with_key["permissionDecisionReason"]
    assert "--question" in with_key["permissionDecisionReason"]


# ---------------------------------------------------------------- Bash

@pytest.mark.parametrize("command", [
    "cat big.py",
    "nl big.py",
    "head -n 500 big.py",
    "head -500 big.py",
    "head --lines=500 big.py",
    "tail -n 400 big.py",
    "tail -n +2 big.py",
    "head -n -10 big.py",
    "less big.py",
    "cd {tmp} && cat big.py",
    "cat {tmp}/big.py",
    "cat 'big.py'",
    "cat small.py big.py",
])
def test_bash_whole_reads_are_denied(files, command):
    tmp, _, _ = files
    assert denied(run_hook(bash_event(command.format(tmp=tmp.as_posix()), tmp)))


@pytest.mark.parametrize("command", [
    "cat big.py | grep line_5",
    "cat big.py > copy.py",
    "head big.py",
    "head -n 300 big.py",
    "tail -f big.py",
    "head -c 100 big.py",
    "cat small.py",
    "cat *.py",
    "cat $FILE",
    "cat $(echo big.py)",
    "cat `echo big.py`",
    "FOO=1 cat big.py",
    "grep -n line_5 big.py",
    "wc -l big.py",
    "sed -n 1,50p big.py",
    "cd sub && cat big.py",
    "cat 'unclosed",
    "cat -",
    "bat -r 1:20 big.py",
])
def test_bash_filtered_or_unknown_commands_pass(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command, tmp))) is None


def test_bash_reason_names_the_command(files):
    tmp, _, _ = files
    reason = decision(run_hook(bash_event("tail -n 600 big.py", tmp)))["permissionDecisionReason"]
    assert "`tail`" in reason and "600 of them" in reason


# ---------------------------------------------------------------- never blocks by mistake

@pytest.mark.parametrize("stdin", ["", "not json", "[]", "null", '{"tool_name": "Read"}',
                                   '{"tool_name": "Read", "tool_input": "x"}',
                                   '{"tool_name": "Write", "tool_input": {"file_path": "/etc/passwd"}}',
                                   "[" * 100000])
def test_bad_or_other_events_pass_silently(stdin):
    result = run_hook(None, stdin=stdin)
    assert result.returncode == 0
    assert result.stdout == ""


def test_print_config_points_at_this_hook():
    result = subprocess.run([sys.executable, "-I", str(HOOK), "--print-config"],
                            capture_output=True, text=True, encoding="utf-8", env=clean_env())
    assert result.returncode == 0
    config = json.loads(result.stdout)
    entry = config["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == "Read|Bash"
    command = entry["hooks"][0]["command"]
    assert "read_guard.py" in command and " -I " in command


def test_hook_writes_nothing(files):
    tmp, big, _ = files
    before = sorted(os.listdir(tmp))
    run_hook(read_event(big, tmp))
    run_hook(bash_event("cat big.py", tmp))
    assert sorted(os.listdir(tmp)) == before


# ---------------------------------------------------------------- review round 1 (Codex, PR #45)

def test_file_past_the_scan_limit_with_few_lines_passes(tmp_path, monkeypatch):
    """A scan that stops early gives a lower bound; a lower bound under the limit proves nothing."""
    guard = load_module("read_guard", "hooks/read_guard.py")
    monkeypatch.setattr(guard, "SCAN_BYTES", 1024)
    one_line = tmp_path / "wide.txt"
    one_line.write_text("x" * 5000, encoding="utf-8")
    assert guard.check_read({"file_path": str(one_line)}, str(tmp_path), 350) is None
    many = tmp_path / "many.txt"
    many.write_bytes(b"a\n" * 5000)        # 512 lines in the first 1 KB (write_text adds \r on Windows)
    finding = guard.check_read({"file_path": str(many)}, str(tmp_path), 350)
    assert finding is not None and not finding.info.complete
    assert "more than" in guard.reason(finding, 350)


@pytest.mark.parametrize("command", [
    "echo ok # ; cat big.py",
    "echo ok # cat big.py",
    "true # && head -n 900 big.py",
])
def test_bash_comments_are_not_commands(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command, tmp))) is None


def test_hash_inside_a_quoted_file_name_is_still_read(files):
    tmp, big, _ = files
    big.rename(tmp / "big#1.py")
    assert denied(run_hook(bash_event("cat 'big#1.py'", tmp)))


@pytest.mark.parametrize("command", [
    "cd sub > /dev/null; cat small.py",
    "cd sub 2>/dev/null && cat small.py",
    "pushd sub; cat small.py",
    "(cd sub); cd sub; cat small.py",
])
def test_a_skipped_directory_change_forgets_the_directory(tmp_path, command):
    (tmp_path / "small.py").write_text("x\n" * 1000, encoding="utf-8")   # big in the old folder
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "small.py").write_text("x\n", encoding="utf-8")
    assert decision(run_hook(bash_event(command, tmp_path))) is None


# ---------------------------------------------------------------- review round 2 (Codex, PR #45)

@pytest.mark.parametrize("command", [
    "echo ';' cat big.py",
    'echo "a && cat big.py"',
    "echo \\; cat big.py",
    "printf '%s\\n' '|' && echo 'x; cat big.py'",
])
def test_quoted_or_escaped_separators_are_text(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command, tmp))) is None


@pytest.mark.parametrize("command", [
    "cat <<'EOF' > /dev/null\ncat big.py\nEOF",
    "cat <<EOF > notes.txt\ncat big.py\nEOF",
    "python3 - <<-EOF\n\tcat big.py\n\tEOF",
])
def test_heredoc_bodies_are_not_commands(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command, tmp))) is None


@pytest.mark.parametrize("command", [
    'cat "big.py"',
    "cat 'big.py' 'small.py'",
    "cd . && cat \"big.py\"",
])
def test_quoting_does_not_hide_a_real_read(files, command):
    tmp, _, _ = files
    assert denied(run_hook(bash_event(command, tmp)))


# ---------------------------------------------------------------- review round 3 (Codex, PR #45)

@pytest.mark.parametrize("command", [
    "cat -s blank.txt",
    "cat --help big.py",
    "cat --squeeze-blank big.py",
    "nl -ba big.py",
    "less -N big.py",
    "bat --plain big.py",
    "cat -z big.py",
])
def test_reader_options_it_does_not_know_pass(files, command):
    tmp, _, _ = files
    (tmp / "blank.txt").write_text("\n" * 1000, encoding="utf-8")
    assert decision(run_hook(bash_event(command, tmp))) is None


@pytest.mark.parametrize("command", ["cat -n big.py", "cat -nA big.py", "cat --number big.py", "cat -- big.py"])
def test_reader_options_that_print_every_line_are_still_judged(files, command):
    tmp, _, _ = files
    assert denied(run_hook(bash_event(command, tmp)))


def test_adjacent_quoted_and_bare_text_is_one_word(files):
    tmp, big, _ = files
    (tmp / "big.py.bak").write_text("one\n", encoding="utf-8")
    assert decision(run_hook(bash_event('cat "big.py".bak', tmp))) is None
    assert denied(run_hook(bash_event('cat "bi"g.py', tmp)))
    assert denied(run_hook(bash_event("cat big'.py'", tmp)))


# ---------------------------------------------------------------- review round 4 (Codex, PR #45)

def test_cd_dot_dot_through_a_link_is_logical(tmp_path):
    work, other = tmp_path / "work", tmp_path / "other"
    (other / "sub").mkdir(parents=True)
    work.mkdir()
    (work / "small.py").write_text("x\n", encoding="utf-8")
    (other / "small.py").write_text("x\n" * 1000, encoding="utf-8")
    link_or_skip(work / "link", other / "sub", target_is_directory=True)
    assert decision(run_hook(bash_event("cd link/.. && cat small.py", work))) is None
    assert denied(run_hook(bash_event("cd link/../../other && cat small.py", work)))


@pytest.mark.parametrize("command", [
    "f() {\ncat big.py\n}\necho done",
    "function f {\ncat big.py\n}",
    "if false; then\ncat big.py\nfi",
    "for f in a; do cat big.py; done",
    "while false; do cat big.py; done",
    "(cat big.py)",
    "{ cat big.py; } > /dev/null",
    "echo a\ncat big.py",
])
def test_compound_or_multi_line_commands_pass(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command, tmp))) is None


# ---------------------------------------------------------------- review round 5 (Codex, PR #45)

@pytest.mark.parametrize("command", [
    "cd sub || cd fallback; cat small.py",
    "cd fallback & cat small.py",
    "false || cd sub/fallback; cat small.py",
])
def test_a_conditional_or_background_cd_is_not_followed(tmp_path, command):
    (tmp_path / "sub" / "fallback").mkdir(parents=True)
    (tmp_path / "sub" / "small.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "sub" / "fallback" / "small.py").write_text("x\n" * 1000, encoding="utf-8")
    (tmp_path / "fallback").mkdir()
    (tmp_path / "fallback" / "small.py").write_text("x\n" * 1000, encoding="utf-8")
    start = tmp_path / "sub" if command.startswith("cd fallback") else tmp_path
    assert decision(run_hook(bash_event(command, start))) is None


def test_cd_then_and_still_follows_the_folder(files):
    tmp, big, _ = files
    (tmp / "sub").mkdir()
    big.rename(tmp / "sub" / "big.py")
    assert denied(run_hook(bash_event("cd sub && cat big.py", tmp)))


def test_an_absolute_cd_is_followed(files):
    tmp, _, _ = files
    assert denied(run_hook(bash_event(f"cd {tmp.as_posix()} && cat big.py", tmp / "nowhere")))
    assert decision(run_hook(bash_event("cd /no/such/folder && cat big.py", tmp))) is None


# ---------------------------------------------------------------- review round 7 (Codex, PR #45)

@pytest.mark.parametrize("command", [
    "false && cat big.py",
    "true || cat big.py",
    "echo hi; cat big.py",
    "cd /tmp && cd {tmp} && cat big.py",
    "source ./go.sh > /dev/null; cat big.py",
    "eval 'cd sub' > /dev/null; cat big.py",
    "cd -P . && cat big.py",
    "cat big.py & wait",
])
def test_only_a_bare_reader_or_cd_and_reader_is_judged(files, command):
    tmp, _, _ = files
    assert decision(run_hook(bash_event(command.format(tmp=tmp.as_posix()), tmp))) is None


# ---------------------------------------------------------------- review round 6 (Codex, PR #45)

@pytest.mark.parametrize("command", [
    "builtin cd sub; cat small.py",
    "command cd sub; cat small.py",
    "eval 'cd sub'; cat small.py",
    "source ./go.sh; cat small.py",
    ". ./go.sh; cat small.py",
])
def test_a_wrapped_or_hidden_cd_forgets_the_folder(tmp_path, command):
    (tmp_path / "small.py").write_text("x\n" * 1000, encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "small.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "go.sh").write_text("cd sub\n", encoding="utf-8")
    assert decision(run_hook(bash_event(command, tmp_path))) is None


# ---------------------------------------------------------------- review round 8 (Codex, PR #45)

def test_an_assignment_prefix_or_cdpath_passes(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "data.txt").write_text("x\n" * 1000, encoding="utf-8")
    other = tmp_path / "other" / "sub"
    other.mkdir(parents=True)
    (other / "data.txt").write_text("x\n", encoding="utf-8")
    cdpath = (tmp_path / "other").as_posix()
    assert decision(run_hook(bash_event(f"CDPATH={cdpath} cd sub && cat data.txt", tmp_path))) is None
    assert decision(run_hook(bash_event("cd sub && cat data.txt", tmp_path), CDPATH=cdpath)) is None
    assert denied(run_hook(bash_event("cd ./sub && cat data.txt", tmp_path), CDPATH=cdpath))
    assert denied(run_hook(bash_event("cd sub && cat data.txt", tmp_path)))


def test_a_quoted_tilde_is_not_the_home_folder(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "data.txt").write_text("x\n" * 1000, encoding="utf-8")
    (tmp_path / "~").mkdir()
    (tmp_path / "~" / "data.txt").write_text("x\n", encoding="utf-8")
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    assert decision(run_hook(bash_event('cat "~/data.txt"', tmp_path), **env)) is None
    assert decision(run_hook(bash_event("cd '~' && cat data.txt", tmp_path), **env)) is None
    assert denied(run_hook(bash_event("cat ~/data.txt", tmp_path), **env))
