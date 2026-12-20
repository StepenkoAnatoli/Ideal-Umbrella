"""scripts/bulk_read.py: the request it sends, the answer it prints and every error path, against a
local fake of the Messages API (no network, no key spent)."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import ROOT, clean_env, load_module

SCRIPT = ROOT / "scripts" / "bulk_read.py"


class FakeAPI:
    def __init__(self, status=200, body=None):
        self.status = status
        self.body = body if body is not None else {
            "type": "message",
            "content": [{"type": "text", "text": "- big.py:12 `answer` is set here"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 40000, "output_tokens": 300},
        }
        self.requests = []

    def __enter__(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("content-length", 0))
                api.requests.append({"headers": dict(self.headers),
                                     "body": json.loads(self.rfile.read(length))})
                data = json.dumps(api.body).encode("utf-8")
                self.send_response(api.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/messages"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def run(args, url=None, key="test-key", **env_extra):
    env = clean_env()
    env.pop("ANTHROPIC_API_KEY", None)
    env.update(env_extra)
    if key is not None:
        env["IDEAL_UMBRELLA_API_KEY"] = key
    if url is not None:
        env["IDEAL_UMBRELLA_BULK_URL"] = url
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8")


@pytest.fixture
def big(tmp_path):
    f = tmp_path / "big.py"
    f.write_text("".join(f"value_{n} = {n}\n" for n in range(1, 501)), encoding="utf-8")
    return f


def test_sends_the_files_with_line_numbers_and_prints_only_the_answer(big):
    with FakeAPI() as api:
        result = run(["--question", "Where is value_12 set?", str(big)], url=api.url)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "- big.py:12 `answer` is set here"
    assert "claude-haiku-5-5" in result.stdout and "40000 tokens in" in result.stdout
    assert "$0.0042" in result.stdout          # 40000 * 0.10/1e6 + 300 * 0.50/1e6
    assert "value_300" not in result.stdout     # the file itself never reaches the output

    (request,) = api.requests
    headers = {k.lower(): v for k, v in request["headers"].items()}
    assert headers["x-api-key"] == "test-key"
    assert headers["anthropic-version"] == "2026-10-21"
    body = request["body"]
    assert body["model"] == "claude-haiku-5-5"
    assert body["thinking"] == {"type": "disabled"}
    for banned in ("temperature", "top_p", "top_k"):  # 400 on API version 2026-10-21
        assert banned not in body
    content = body["messages"][0]["content"]
    assert f'<file path="{big}">' in content
    assert "12\tvalue_12 = 12\n" in content
    assert "<question>Where is value_12 set?</question>" in content
    assert "bullet" in body["system"]


def test_model_comes_from_the_environment(big):
    with FakeAPI() as api:
        result = run(["--question", "q", str(big)], url=api.url,
                     IDEAL_UMBRELLA_BULK_MODEL="claude-sonnet-5-5")
    assert result.returncode == 0
    assert api.requests[0]["body"]["model"] == "claude-sonnet-5-5"
    assert "about $" not in result.stdout       # no price on file for it: no cost printed


def test_anthropic_api_key_is_the_fallback(big):
    with FakeAPI() as api:
        result = run(["--question", "q", str(big)], url=api.url, key=None, ANTHROPIC_API_KEY="other")
    assert result.returncode == 0
    assert {k.lower(): v for k, v in api.requests[0]["headers"].items()}["x-api-key"] == "other"


def test_no_key_is_a_usage_error(big):
    result = run(["--question", "q", str(big)], key=None)
    assert result.returncode == 2
    assert "IDEAL_UMBRELLA_API_KEY" in result.stderr


def test_dry_run_sends_nothing_and_needs_no_key(big):
    result = run(["--question", "q", "--dry-run", str(big)], key=None)
    assert result.returncode == 0, result.stderr
    assert "500 lines" in result.stdout and "dry run" in result.stdout


def test_too_many_characters_is_a_usage_error(big):
    result = run(["--question", "q", "--max-chars", "1000", str(big)])
    assert result.returncode == 2
    assert "--max-chars" in result.stderr


def test_missing_file_is_a_usage_error(tmp_path):
    result = run(["--question", "q", str(tmp_path / "nope.py")])
    assert result.returncode == 2
    assert "cannot read" in result.stderr


def test_empty_question_is_a_usage_error(big):
    assert run(["--question", "  ", str(big)]).returncode == 2


def test_http_error_prints_the_api_message(big):
    body = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    with FakeAPI(status=401, body=body) as api:
        result = run(["--question", "q", str(big)], url=api.url)
    assert result.returncode == 1
    assert "401" in result.stderr and "invalid x-api-key" in result.stderr
    assert result.stdout == ""


def test_unreachable_api_is_one_line(big):
    result = run(["--question", "q", str(big)], url="http://127.0.0.1:9/v1/messages")
    assert result.returncode == 1
    assert "could not be reached" in result.stderr
    assert "Traceback" not in result.stderr


def test_refusal_is_reported(big):
    body = {"content": [], "stop_reason": "refusal", "usage": {"input_tokens": 1, "output_tokens": 0}}
    with FakeAPI(body=body) as api:
        result = run(["--question", "q", str(big)], url=api.url)
    assert result.returncode == 1
    assert "declined" in result.stderr


def test_cut_answer_says_so(big):
    body = {"content": [{"type": "text", "text": "- big.py:1 partial"}], "stop_reason": "max_tokens",
            "usage": {"input_tokens": 1, "output_tokens": 2000}}
    with FakeAPI(body=body) as api:
        result = run(["--question", "q", str(big)], url=api.url)
    assert result.returncode == 0
    assert "cut at" in result.stdout


def test_non_utf8_file_is_sent_with_replacement_characters(tmp_path):
    f = tmp_path / "latin1.txt"
    f.write_bytes("caf\xe9\n".encode("latin-1"))
    with FakeAPI() as api:
        result = run(["--question", "q", str(f)], url=api.url)
    assert result.returncode == 0, result.stderr
    assert "caf\ufffd" in api.requests[0]["body"]["messages"][0]["content"]


def test_bad_json_answer_is_one_line(big):
    with FakeAPI(body="not a message") as api:
        result = run(["--question", "q", str(big)], url=api.url)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------- review round 1 (Codex, PR #45)

def test_a_big_file_is_refused_without_reading_it_whole(tmp_path, monkeypatch):
    bulk = load_module("bulk_read", "scripts/bulk_read.py")
    f = tmp_path / "huge.log"
    f.write_text("y" * 200_000 + "\n", encoding="utf-8")
    sizes = []
    real_open = open

    def spy_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        real_read = handle.read

        def read(n=-1):
            sizes.append(n)
            return real_read(n)
        handle.read = read
        return handle
    monkeypatch.setattr("builtins.open", spy_open)
    with pytest.raises(bulk.UsageError):
        bulk.load([str(f)], 1000)
    assert sizes and all(0 <= n <= 1001 for n in sizes)


def test_a_fifo_or_folder_is_refused(tmp_path):
    result = run(["--question", "q", "--dry-run", str(tmp_path)], key=None)
    assert result.returncode == 2 and "not a regular file" in result.stderr
    if not hasattr(os, "mkfifo"):
        return
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--question", "q", "--dry-run", str(fifo)],
                            cwd=ROOT, env=clean_env(), capture_output=True, text=True, encoding="utf-8",
                            timeout=20)
    assert result.returncode == 2 and "not a regular file" in result.stderr


def test_cost_uses_the_higher_tier_above_100k_input_tokens():
    bulk = load_module("bulk_read", "scripts/bulk_read.py")
    assert bulk.cost("claude-haiku-5-5", {"input_tokens": 120_000, "output_tokens": 2_000}) == pytest.approx(0.065)
    assert bulk.cost("claude-haiku-5-5", {"input_tokens": 40_000, "output_tokens": 300}) == pytest.approx(0.00415)
    assert bulk.cost("claude-haiku-5-5", {"input_tokens": 100_000, "output_tokens": 0}) == pytest.approx(0.01)
