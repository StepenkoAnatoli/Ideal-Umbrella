import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from grok_umbrella.analyze import analyze, compare, discover
from grok_umbrella.audit import inventory, request_audit
from grok_umbrella.install import install, uninstall, verify, hook_entries, HOOKS, RULES
from grok_umbrella.monitor import handle, run, session_context
from grok_umbrella.storage import home_path, read_json, write_json
from grok_umbrella.usage import normalize, estimate


def summary(i=1000, c=500, w=0, o=100, r=20, model="grok-test", **extra):
    """Grok Build's usage.json session summary (camelCase, as written by Grok Build)."""
    return {"inputTokens": i, "outputTokens": o, "cachedReadTokens": c, "cacheCreationTokens": w,
            "reasoningTokens": r, "modelCalls": 2, "primaryModelId": model, **extra}


class Temporary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def session(self, session_id="s1", usage=None, signals=None, group="%2Fhome%2Fme%2Fproject", turns=1):
        folder = self.root / "sessions" / group / session_id
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "usage.json", {"sessionId": session_id, "updatedAt": "2026-12-11T00:00:00Z",
                                           "session": usage or summary(), "turns": [{"turnNumber": n + 1} for n in range(turns)]})
        if signals is not None:
            write_json(folder / "signals.json", signals)
        return folder / "usage.json"

    def signals(self, used=1000, window=2000, compactions=0, **extra):
        return {"contextTokensUsed": used, "contextWindowTokens": window, "compactionCount": compactions,
                "toolCallCount": 4, "toolFailureCount": 1, "toolsUsed": ["read_file", "run_terminal_command"], **extra}


class UsageTests(unittest.TestCase):
    def test_grok_build_summary_subsets_not_added(self):
        u = normalize(summary(w=200))
        self.assertEqual(u, {"input": 1000, "cached": 500, "write": 200, "output": 100, "reasoning": 20})
        self.assertEqual(estimate(u, {"input": 2, "cached_input": 0.2, "cache_write": 2.5, "output": 10}), 0.0022)

    def test_responses_and_chat_completions_shapes(self):
        responses = normalize({"input_tokens": 125, "output_tokens": 48, "total_tokens": 173,
                               "input_tokens_details": {"cached_tokens": 98}, "output_tokens_details": {"reasoning_tokens": 0}})
        chat = normalize({"prompt_tokens": 125, "completion_tokens": 48, "total_tokens": 173,
                          "prompt_tokens_details": {"cached_tokens": 98}})
        self.assertEqual(responses, chat)
        self.assertEqual(responses["cached"], 98)

    def test_reasoning_reported_outside_output_is_folded_in_once(self):
        u = normalize({"prompt_tokens": 32, "completion_tokens": 9, "total_tokens": 135,
                       "completion_tokens_details": {"reasoning_tokens": 94}})
        self.assertEqual((u["output"], u["reasoning"]), (103, 94))

    def test_missing_rate_refused(self):
        with self.assertRaises(ValueError):
            estimate(normalize(summary(w=1)), {"input": 1, "cached_input": 0.1, "output": 2})

    def test_invalid_counts(self):
        for bad in (True, -1, 1.5, "5", float("nan")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize(summary(i=bad))
        with self.assertRaises(ValueError):
            normalize(summary(c=1001))
        with self.assertRaises(ValueError):
            normalize(summary(r=101))
        with self.assertRaises(ValueError):
            normalize({"tokens": 5})


class AnalysisTests(Temporary):
    def test_session_files_and_signals(self):
        self.session(signals=self.signals())
        self.session("s2", summary(i=3000, c=1000, o=200, r=0, costUsdTicks=12_345_000_000), turns=3)
        result = analyze(discover([self.root / "sessions"]))
        self.assertEqual(result["sessions"], 2)
        self.assertEqual(result["usage"]["input"], 4000)
        self.assertEqual(result["usage"]["total"], 4300)
        self.assertEqual(result["model_calls"], 4)
        self.assertEqual(result["reported_cost"], {"usd": 1.2345, "sessions_with_cost": 1, "sessions_without_cost": 1})
        detail = {d["session"]: d for d in result["session_details"]}
        self.assertEqual(detail["s1"]["context_window"], 2000)
        self.assertEqual(detail["s2"]["turns"], 3)
        self.assertEqual(result["tools_used_in_sessions"], {"read_file": 1, "run_terminal_command": 1})

    def test_model_usage_split(self):
        models = {"grok-a": summary(i=600, c=300, o=60, r=10), "grok-b": summary(i=400, c=200, o=40, r=10)}
        self.session(usage=summary(modelUsage=models))
        result = analyze(discover([self.root]))
        self.assertEqual(result["by_model"]["grok-a"]["input"], 600)
        self.assertEqual(result["by_model"]["grok-b"]["output"], 40)

    def test_mismatched_model_usage_falls_back_to_session_total(self):
        self.session(usage=summary(modelUsage={"grok-a": summary(i=1, c=0, o=1, r=0)}))
        result = analyze(discover([self.root]))
        self.assertEqual(result["by_model"], {"grok-test": result["usage"]})
        self.assertIn("model_usage_differs_from_session_total_using_session_total", result["warnings"])

    def test_copied_session_counts_once(self):
        a = self.session(group="a")
        b = self.session(group="b", usage=summary(i=2000))
        self.assertEqual(analyze([a, b])["usage"]["input"], 2000)
        self.assertEqual(analyze([b, a])["usage"]["input"], 2000)

    def test_flags_and_subagents_are_warnings(self):
        path = self.session(usage=summary(costIsPartial=True, usageIsIncomplete=True))
        (path.parent / "subagents" / "child").mkdir(parents=True)
        warnings = analyze([path])["warnings"]
        for key in ("reported_cost_is_partial", "usage_marked_incomplete_by_grok_build",
                    "sessions_with_subagents_totals_may_overlap_child_sessions"):
            self.assertIn(key, warnings)

    def test_report_is_private(self):
        self.session(signals=self.signals(lastPrompt="PRIVATE-PROMPT"))
        (self.root / "sessions" / "%2Fhome%2Fme%2Fproject" / "s1" / "updates.jsonl").write_text("PRIVATE-PROMPT\n")
        self.assertNotIn("PRIVATE-PROMPT", json.dumps(analyze(discover([self.root]))))

    def test_saved_api_responses_deduplicated(self):
        path = self.root / "responses.jsonl"
        partial = {"id": "r1", "model": "grok-api", "usage": {"input_tokens": 100, "output_tokens": 5}}
        final = {"id": "r1", "model": "grok-api", "usage": {"input_tokens": 100, "output_tokens": 50}}
        other = {"id": "r2", "model": "grok-api", "usage": {"prompt_tokens": 10, "completion_tokens": 1}}
        path.write_text("\n".join(json.dumps(v) for v in (partial, final, other)) + "\n{broken\n")
        result = analyze([path])
        self.assertEqual(result["response_records"], 2)
        self.assertEqual(result["usage"]["output"], 51)
        self.assertEqual(result["warnings"]["malformed_json_lines"], 1)

    def test_rates_are_caller_supplied(self):
        self.session()
        rates = {"grok-test": {"input": 1, "cached_input": 0.1, "output": 2}}
        result = analyze(discover([self.root]), rates)
        self.assertEqual(result["api_list_price_estimates"]["grok-test"]["usd"], 0.00075)
        self.assertIn("unavailable", analyze(discover([self.root]), {})["api_list_price_estimates"]["grok-test"])

    def test_compare(self):
        self.session()
        result = analyze(discover([self.root]))
        self.assertEqual(compare(result, result)["metrics"]["input_per_model_call"]["change_percent"], 0)
        with self.assertRaises(ValueError):
            compare({**result, "model_calls": 0}, result)

    def test_empty_discovery_errors(self):
        with self.assertRaises(ValueError):
            discover([self.root])


class MonitorTests(Temporary):
    def event(self, session_id="s1", **extra):
        return {"hookEventName": "post_tool_use", "hook_event_name": "PostToolUse", "sessionId": session_id,
                "toolName": "run_terminal_command", "toolInput": {"command": "DO-NOT-STORE"}, **extra}

    def test_below_threshold_no_context(self):
        self.session(signals=self.signals(used=1000))
        self.assertEqual(handle(self.event(), self.root), {})
        state = list((self.root / "grok-umbrella/state").glob("*.json"))
        self.assertEqual(len(state), 1)
        self.assertNotIn("DO-NOT-STORE", state[0].read_text())

    def test_reminder_deduplicated_and_reset(self):
        self.session(signals=self.signals(used=1500))
        result = handle(self.event(), self.root)
        self.assertEqual(result["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("75%", result["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(handle(self.event(), self.root), {})
        self.session(signals=self.signals(used=1000))
        handle(self.event(), self.root)
        self.session(signals=self.signals(used=1500))
        self.assertIn("hookSpecificOutput", handle(self.event(), self.root))

    def test_higher_band_reminds_again(self):
        self.session(signals=self.signals(used=1500))
        handle(self.event(), self.root)
        self.session(signals=self.signals(used=1700))
        self.assertIn("hookSpecificOutput", handle(self.event(), self.root))

    def test_compaction_resets_band(self):
        self.session(signals=self.signals(used=1500))
        handle(self.event(), self.root)
        self.session(signals=self.signals(used=1500, compactions=1))
        self.assertIn("hookSpecificOutput", handle(self.event(), self.root))

    def test_unknown_window_or_session_is_quiet(self):
        self.session(signals=self.signals(window=0))
        self.assertIsNone(session_context(self.root, "s1"))
        for bad in ("../escape", "", None, "a/b", ".."):
            with self.subTest(bad=bad):
                self.assertEqual(handle(self.event(bad), self.root), {})
        self.assertEqual(handle(self.event("missing"), self.root), {})

    def test_other_events_ignored(self):
        self.session(signals=self.signals(used=1900))
        self.assertEqual(handle({"hook_event_name": "UserPromptSubmit", "sessionId": "s1"}, self.root), {})
        self.assertFalse((self.root / "grok-umbrella").exists())

    def test_fail_open(self):
        with patch("sys.stdin", io.StringIO("{bad")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run(self.root), 0)


class InstallTests(Temporary):
    def setUp(self):
        super().setUp()
        self.home = self.root / "Grok home with spaces"

    def test_roundtrip_and_idempotence(self):
        self.home.mkdir()
        original = b'\xef\xbb\xbf# Mine\r\n[models]\r\ndefault = "unchanged"\r\n'
        (self.home / "config.toml").write_bytes(original)
        install(self.home)
        self.assertEqual(verify(self.home), [])
        config = tomllib.loads((self.home / "config.toml").read_bytes().decode("utf-8-sig"))
        self.assertEqual(config["models"], {"default": "unchanged"})
        self.assertEqual(config["toolset"]["bash"]["output_byte_limit"], 12000)
        self.assertEqual(config["mcp"]["max_output_bytes"], 12000)
        self.assertIn(b"\r\n# Grok Umbrella bash output: begin\r\n", (self.home / "config.toml").read_bytes())
        hooks = read_json(self.home / HOOKS)
        self.assertEqual(list(hooks), ["hooks"])
        self.assertEqual(list(hooks["hooks"]), ["PostToolUse"])
        self.assertIn("checkpoint", (self.home / RULES).read_text())
        self.assertEqual(install(self.home)["changes"], [])
        uninstall(self.home)
        self.assertEqual((self.home / "config.toml").read_bytes(), original)
        self.assertFalse((self.home / HOOKS).exists())
        self.assertFalse((self.home / RULES).exists())
        self.assertFalse((self.home / "grok-umbrella/runtime/umbrella.py").exists())

    def test_existing_tables_preserved(self):
        self.home.mkdir()
        config = '[toolset.bash]\ntimeout_secs = 120.0\n\n[mcp]\nmax_output_bytes = 50000\n'
        (self.home / "config.toml").write_text(config)
        result = install(self.home)
        self.assertEqual(len(result["notices"]), 2)
        self.assertEqual((self.home / "config.toml").read_text(), config)
        uninstall(self.home)
        self.assertEqual((self.home / "config.toml").read_text(), config)

    def test_user_hooks_and_rules_untouched(self):
        own = self.home / "hooks" / "mine.json"
        own.parent.mkdir(parents=True)
        own.write_text('{"hooks": {"Stop": []}}')
        rule = self.home / "rules" / "mine.md"
        rule.parent.mkdir(parents=True)
        rule.write_text("my rule")
        install(self.home)
        uninstall(self.home)
        self.assertEqual(own.read_text(), '{"hooks": {"Stop": []}}')
        self.assertEqual(rule.read_text(), "my rule")

    def test_existing_untracked_owned_file_refused(self):
        (self.home / "rules").mkdir(parents=True)
        (self.home / RULES).write_text("someone else's")
        with self.assertRaises(ValueError):
            install(self.home)
        self.assertFalse((self.home / "config.toml").exists())

    def test_post_install_edits_survive(self):
        install(self.home)
        with (self.home / "config.toml").open("a") as f:
            f.write('\n[models]\ndefault = "mine"\n')
        with (self.home / RULES).open("a") as f:
            f.write("New user rule\n")
        result = uninstall(self.home)
        self.assertEqual(tomllib.loads((self.home / "config.toml").read_text()), {"models": {"default": "mine"}})
        self.assertIn("New user rule", (self.home / RULES).read_text())
        self.assertTrue(any(RULES in n for n in result["notices"]))

    def test_dry_run_writes_nothing(self):
        install(self.home, dry_run=True)
        self.assertFalse(self.home.exists())

    def test_observe_does_not_create_config(self):
        install(self.home, preset="observe")
        self.assertFalse((self.home / "config.toml").exists())
        self.assertTrue((self.home / HOOKS).exists())

    def test_malformed_config_stops_before_write(self):
        self.home.mkdir()
        (self.home / "config.toml").write_text("broken TOML")
        with self.assertRaises(ValueError):
            install(self.home)
        self.assertFalse((self.home / RULES).exists())

    def test_write_failure_rolls_back(self):
        from grok_umbrella import install as module
        original = module.atomic_write
        def failing(path, data):
            if Path(path) == self.home / HOOKS:
                raise OSError("simulated disk failure")
            original(path, data)
        with patch.object(module, "atomic_write", failing), self.assertRaises(OSError):
            install(self.home)
        self.assertFalse((self.home / "config.toml").exists())
        self.assertFalse((self.home / RULES).exists())
        self.assertFalse((self.home / "grok-umbrella/install-record.json").exists())

    def test_edited_hook_retains_runtime(self):
        install(self.home)
        hooks = read_json(self.home / HOOKS)
        hooks["hooks"]["PostToolUse"][0]["hooks"][0]["timeout"] = 7
        write_json(self.home / HOOKS, hooks)
        result = uninstall(self.home)
        self.assertTrue(result["notices"])
        self.assertTrue((self.home / "grok-umbrella/runtime/umbrella.py").exists())
        self.assertTrue((self.home / HOOKS).exists())

    def test_corrupt_backup_refuses_undo(self):
        self.home.mkdir()
        (self.home / "config.toml").write_text("[models]\n")
        install(self.home)
        record = read_json(self.home / "grok-umbrella/install-record.json")
        (self.home / record["files"]["config.toml"]["backup"]).write_text("corrupted")
        with self.assertRaises(ValueError):
            uninstall(self.home)
        self.assertEqual(verify(self.home), [])

    def test_record_cannot_name_other_files(self):
        install(self.home)
        path = self.home / "grok-umbrella/install-record.json"
        record = read_json(path)
        record["files"]["../elsewhere"] = record["files"][RULES]
        write_json(path, record)
        with self.assertRaises(ValueError):
            uninstall(self.home)

    def test_relative_home_refused(self):
        with self.assertRaises(ValueError):
            home_path("relative/path")
        with patch.dict(os.environ, {"GROK_HOME": str(self.home)}):
            self.assertEqual(home_path(), self.home)

    def test_installed_cli_runs_under_isolation(self):
        install(self.home)
        proc = subprocess.run([sys.executable, "-I", str(self.home / "grok-umbrella/runtime/umbrella.py"), "verify", "--home", str(self.home)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipIf(os.name == "nt", "POSIX shell hook command")
    def test_installed_hook_runs_through_a_shell(self):
        install(self.home)
        folder = self.home / "sessions" / "group" / "s1"
        folder.mkdir(parents=True)
        write_json(folder / "signals.json", {"contextTokensUsed": 1600, "contextWindowTokens": 2000})
        command = hook_entries(self.home)["PostToolUse"]["hooks"][0]["command"]
        event = {"hook_event_name": "PostToolUse", "sessionId": "s1"}
        proc = subprocess.run(["sh", "-c", command], input=json.dumps(event), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("additionalContext", json.loads(proc.stdout)["hookSpecificOutput"])

    @unittest.skipUnless(os.name == "nt", "Windows hook command")
    def test_powershell_hook_with_spaces(self):
        install(self.home)
        folder = self.home / "sessions" / "group" / "s1"
        folder.mkdir(parents=True)
        write_json(folder / "signals.json", {"contextTokensUsed": 1600, "contextWindowTokens": 2000})
        command = hook_entries(self.home)["PostToolUse"]["hooks"][0]["command"]
        event = {"hook_event_name": "PostToolUse", "sessionId": "s1"}
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], input=json.dumps(event), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hookSpecificOutput", json.loads(proc.stdout))


class AuditTests(Temporary):
    def test_inventory_kinds(self):
        (self.root / "AGENTS.md").write_text("a" * 10)
        (self.root / ".grok" / "rules").mkdir(parents=True)
        (self.root / ".grok" / "rules" / "style.md").write_text("b" * 20)
        (self.root / "skills" / "x").mkdir(parents=True)
        (self.root / "skills" / "x" / "SKILL.md").write_text("c" * 30)
        (self.root / "notes.md").write_text("ignored")
        files = inventory(self.root)["files"]
        self.assertEqual([(f["path"], f["kind"]) for f in files],
                         [("skills/x/SKILL.md", "skill"), (".grok/rules/style.md", "rule"), ("AGENTS.md", "instructions")])

    def test_request_advice_is_private(self):
        first = {"model": "grok-x", "input": [{"role": "system", "content": "secret"}, {"role": "user", "content": "q1"}]}
        edited = {"model": "grok-x", "prompt_cache_key": "k",
                  "input": [{"role": "system", "content": "secret EDITED"}, {"role": "user", "content": "q1"},
                            {"role": "assistant", "content": "a1"}, {"role": "user", "content": "q2"}]}
        reports = request_audit([first, edited])["requests"]
        self.assertTrue(any("prompt_cache_key" in n for n in reports[0]["recommendations"]))
        self.assertTrue(any("Earlier messages differ" in n for n in reports[1]["recommendations"]))
        self.assertTrue(any("reasoning" in n for n in reports[1]["recommendations"]))
        self.assertNotIn("secret", json.dumps(reports))

    def test_appending_is_not_flagged(self):
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "q1"}]
        a = {"model": "m", "prompt_cache_key": "k", "messages": base}
        b = {"model": "m", "prompt_cache_key": "k", "messages": base + [{"role": "assistant", "content": "x"}, {"role": "user", "content": "q2"}]}
        self.assertEqual([r["recommendations"] for r in request_audit([a, b])["requests"]], [[], []])


if __name__ == "__main__":
    unittest.main()
