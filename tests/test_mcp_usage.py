import json
import subprocess
import sys

import pytest

from conftest import ROOT, clean_env, load_module, write_jsonl


@pytest.fixture
def mcp_usage():
    return load_module("mcp_usage", "scripts/mcp_usage.py")


def call(uid, name, stamp="2026-12-01T10:00:00Z"):
    return {"type": "assistant", "uuid": uid, "timestamp": stamp,
            "message": {"content": [{"type": "tool_use", "id": "t" + uid, "name": name, "input": {}}]}}


@pytest.fixture
def setup(tmp_path):
    transcripts = tmp_path / "projects" / "p"
    transcripts.mkdir(parents=True)
    write_jsonl(transcripts / "s.jsonl", [
        call("1", "mcp__github__list_issues", "2026-12-01T10:00:00Z"),
        call("2", "mcp__github__get_pr", "2026-12-03T09:00:00Z"),
        call("2", "mcp__github__get_pr", "2026-12-03T09:00:00Z"),          # repeated uuid: once
        call("3", "mcp__my_server__ping", "2026-11-20T08:00:00Z"),         # "my.server" normalised
        call("4", "mcp__claude_ai_Gmail__search", "2026-12-02T08:00:00Z"),  # a connector
        call("5", "Bash"),
    ])
    claude_json = tmp_path / ".claude.json"
    claude_json.write_text(json.dumps({
        "mcpServers": {"github": {}, "figma": {}},
        "projects": {"/work/app": {"mcpServers": {"my.server": {}}}, "/work/other": {}},
    }), encoding="utf-8")
    project = tmp_path / "repo"
    project.mkdir()
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"db": {"command": "x"}}}), encoding="utf-8")
    return tmp_path / "projects", claude_json, project


def test_tool_prefix_matches_claude_code_names(mcp_usage):
    assert mcp_usage.tool_prefix("github") == "mcp__github__"
    assert mcp_usage.tool_prefix("my.server name") == "mcp__my_server_name__"


def test_report_counts_each_configured_server(mcp_usage, setup):
    folder, claude_json, project = setup
    servers = mcp_usage.configured(str(claude_json), [str(project)])
    assert sorted((s, scope) for s, scope, _ in servers) == [
        ("db", "project"), ("figma", "user"), ("github", "user"), ("my.server", "local")]
    sessions, calls, last = mcp_usage.mcp_calls(str(folder))
    assert sessions == 1
    rows, unclaimed = mcp_usage.report(servers, calls, last)
    by_name = {r[0]: r for r in rows}
    assert by_name["github"][3:] == (2, 2, "2026-12-03")
    assert by_name["my.server"][3:] == (1, 1, "2026-11-20")
    assert by_name["figma"][3:] == (0, 0, "never")
    assert by_name["db"][3:] == (0, 0, "never")
    assert unclaimed == {"claude_ai_Gmail": 1}


def test_main_prints_unused_and_unclaimed(mcp_usage, setup, capsys):
    folder, claude_json, project = setup
    assert mcp_usage.main([str(folder), "--claude-json", str(claude_json), "--project", str(project)]) == 0
    out = capsys.readouterr().out
    unused = out.split("Configured, never called:")[1].split("Called, not in these files")[0]
    assert "figma (user" in unused and "db (project" in unused and "github" not in unused
    assert "claude_ai_Gmail: 1" in out


def test_missing_config_files_are_empty_not_errors(mcp_usage, setup, tmp_path, capsys):
    folder, _, _ = setup
    assert mcp_usage.main([str(folder), "--claude-json", str(tmp_path / "none.json"),
                           "--project", str(tmp_path / "nowhere")]) == 0
    assert "0 configured servers" in capsys.readouterr().out


def test_odd_config_shapes_are_skipped(mcp_usage, tmp_path):
    path = tmp_path / "c.json"
    for body in ("[]", '{"mcpServers": []}', '{"projects": []}', '{"projects": {"/a": {"mcpServers": 3}}}'):
        path.write_text(body, encoding="utf-8")
        assert mcp_usage.configured(str(path), []) == []


@pytest.mark.parametrize("body", [b"not json", b"[" * 100000, b"\xff\xfe\x00"])
def test_a_damaged_config_is_one_line(mcp_usage, setup, tmp_path, body, capsys):
    folder, _, _ = setup
    bad = tmp_path / "bad.json"
    bad.write_bytes(body)
    assert mcp_usage.main([str(folder), "--claude-json", str(bad)]) == 1
    assert capsys.readouterr().err.startswith("error: cannot read")


def test_bad_folders(mcp_usage, tmp_path, capsys):
    assert mcp_usage.main([str(tmp_path / "missing"), "--claude-json", str(tmp_path / "x")]) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert mcp_usage.main([str(empty), "--claude-json", str(tmp_path / "x")]) == 1
    assert "no *.jsonl" in capsys.readouterr().err


def test_claude_config_dir_moves_the_default(mcp_usage, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert mcp_usage.default_claude_json() == str(tmp_path.resolve() / ".claude.json")


def test_runs_isolated(setup):
    folder, claude_json, _ = setup
    result = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "mcp_usage.py"), str(folder),
                             "--claude-json", str(claude_json)], capture_output=True, env=clean_env(), timeout=60)
    assert result.returncode == 0, result.stderr
    assert b"figma" in result.stdout


def test_a_call_goes_to_the_longest_matching_server_only(mcp_usage):
    # Codex P2 on #46: with servers "foo" and "foo__bar", mcp__foo__bar__ping matched both,
    # so the unused "foo" was reported as used.
    servers = [("foo", "user", "u"), ("foo__bar", "user", "u")]
    calls = mcp_usage.collections.Counter({"mcp__foo__bar__ping": 2})
    rows, unclaimed = mcp_usage.report(servers, calls, {})
    by_name = {row[0]: row[3] for row in rows}
    assert by_name == {"foo": 0, "foo__bar": 2}
    assert not unclaimed


def test_one_server_in_two_scopes_gets_the_call_in_both(mcp_usage):
    servers = [("db", "user", "u"), ("db", "project", "p")]
    calls = mcp_usage.collections.Counter({"mcp__db__query": 1})
    rows, _ = mcp_usage.report(servers, calls, {})
    assert [row[3] for row in rows] == [1, 1]
