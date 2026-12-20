"""Ask a cheap model a question about big files and print only its answer.

    python -I scripts/bulk_read.py --question "Where is the settings file written?" config/install.py

The files go to the model (Claude Haiku 5.5 by default) with line numbers; the answer comes
back as short bullets, each starting with path:line or an exact name, and only that answer
lands in Claude Code's context. The whole files never do. hooks/read_guard.py points Claude
here when it stops a whole read of a big file.

Use it to learn something about code: where a thing is, what a function does, which lines
matter. Do not use it for text you will edit or quote: the bullets are a cheaper model's
summary, so read the lines they point to (Read with offset and limit) before an edit.

Key: IDEAL_UMBRELLA_API_KEY, else ANTHROPIC_API_KEY. Prefer the first. If ANTHROPIC_API_KEY
is set where Claude Code itself runs, Claude Code may use it and bill your API account for
the whole session instead of your subscription.

Cost: Haiku 5.5 is $0.10 per million input tokens and $0.50 per million output tokens for
prompts up to 100K tokens (prices checked 2026-12-18; $0.50 / $2.50 above 100K). --max-chars
(default 350,000, about 90K tokens) keeps one call under that line. The footer line prints
the tokens the call used and what it cost.

Options: --model (or IDEAL_UMBRELLA_BULK_MODEL), --max-tokens, --max-chars, --dry-run (print
what would be sent, with no network call). Stdlib only; run with `python -I`. Exit 0 on an
answer, 1 on any error, 2 on a usage error.
"""
import argparse
import json
import os
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MAX_TOKENS = 2000
DEFAULT_MAX_CHARS = 350_000
TIMEOUT_SECONDS = 120
# $ per million tokens (input, output) for prompts up to TIER_TOKENS input tokens, then above
# it; checked 2026-12-18.
TIER_TOKENS = 100_000
PRICES = {"claude-haiku-5-5": ((0.10, 0.50), (0.50, 2.50))}

SYSTEM = (
    "You answer questions about the files given to you, for a coding agent that has not read "
    "them. Answer with short bullet points only, no introduction and no closing remarks. Start "
    "each bullet with path:line (the line numbers are at the start of each line of the files) "
    "or with an exact name from the files (a function, class, key or command). Give only what "
    "the question asks for. Quote code only when the exact text matters, and keep quotes short. "
    "If the files do not answer the question, say so in one bullet; never guess."
)


class UsageError(Exception):
    pass


def numbered(text):
    return "".join(f"{n}\t{line}" for n, line in enumerate(text.splitlines(keepends=True), 1))


def load(paths, max_chars):
    """[(path, text with line numbers, line count)], or UsageError."""
    loaded = []
    total = 0
    too_many = UsageError(
        f"the files come to more than {max_chars:,} characters; ask about fewer files at a "
        f"time or raise --max-chars (above about 100K tokens the price per token goes up)")
    for name in paths:
        path = Path(name)
        try:
            if not stat.S_ISREG(os.stat(path).st_mode):
                raise UsageError(f"{name} is not a regular file")   # a FIFO would hang the read
            budget = max_chars - total
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read(budget + 1)       # never more than the limit allows, plus one
        except OSError as exc:
            raise UsageError(f"cannot read {name}: {exc.strerror or exc}") from None
        if len(text) > budget:
            raise too_many
        body = numbered(text)
        total += len(body)
        if total > max_chars:
            raise too_many
        loaded.append((name, body, text.count("\n") + (0 if text.endswith("\n") or not text else 1)))
    return loaded


def build_request(question, loaded, model, max_tokens):
    files = "\n".join(f'<file path="{name}">\n{body}</file>' for name, body, _ in loaded)
    return {
        "model": model,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
        "system": SYSTEM,
        "messages": [{"role": "user", "content": f"{files}\n\n<question>{question}</question>"}],
    }


def call(request, key, url):
    data = json.dumps(request).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "x-api-key": key,
        "anthropic-version": API_VERSION,
        "content-type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
        raw = response.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as exc:    # noqa: BLE001 - bad UTF-8, bad JSON, or JSON nested too deep
        raise ValueError(f"the answer is not JSON ({type(exc).__name__})") from None


def api_error(exc):
    """One line for an HTTP error, from the API's own message where it gives one."""
    try:
        body = json.loads(exc.read().decode("utf-8", errors="replace"))
        message = body["error"]["message"]
    except Exception:       # noqa: BLE001 - any odd body falls back to the status line
        message = exc.reason
    return f"the API answered {exc.code}: {message}"


def cost(model, usage):
    tiers = PRICES.get(model)
    if tiers is None:
        return None
    tokens_in = usage.get("input_tokens", 0)
    price = tiers[0] if tokens_in <= TIER_TOKENS else tiers[1]
    return (tokens_in * price[0] + usage.get("output_tokens", 0) * price[1]) / 1e6


def answer_text(response):
    return "".join(block.get("text", "") for block in response.get("content", [])
                   if isinstance(block, dict) and block.get("type") == "text").strip()


def footer(model, response):
    usage = response.get("usage") or {}
    line = (f"[bulk_read: {model}, {usage.get('input_tokens', '?')} tokens in, "
            f"{usage.get('output_tokens', '?')} out")
    spent = cost(model, usage)
    if spent is not None:
        line += f", about ${spent:.4f}"
    return line + "]"


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--question", required=True, help="what you need to know about the files")
    parser.add_argument("files", nargs="+", help="the files to ask about")
    parser.add_argument("--model", default=os.environ.get("IDEAL_UMBRELLA_BULK_MODEL") or DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    parser.add_argument("--dry-run", action="store_true", help="print what would be sent and stop")
    return parser.parse_args(argv)


def run(args):
    if not args.question.strip():
        raise UsageError("--question is empty")
    loaded = load(args.files, args.max_chars)
    request = build_request(args.question, loaded, args.model, args.max_tokens)
    if args.dry_run:
        chars = len(request["messages"][0]["content"]) + len(SYSTEM)
        lines = sum(count for _, _, count in loaded)
        print(f"[bulk_read dry run: {len(loaded)} file(s), {lines:,} lines, {chars:,} characters, "
              f"about {chars // 4:,} input tokens; up to {args.max_tokens:,} output tokens; "
              f"model {args.model}]")
        return 0
    key = os.environ.get("IDEAL_UMBRELLA_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise UsageError("no API key: set IDEAL_UMBRELLA_API_KEY (or ANTHROPIC_API_KEY)")
    url = os.environ.get("IDEAL_UMBRELLA_BULK_URL") or API_URL
    try:
        response = call(request, key, url)
    except urllib.error.HTTPError as exc:
        print(f"bulk_read: {api_error(exc)}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError) as exc:
        print(f"bulk_read: the API could not be reached: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"bulk_read: {exc}", file=sys.stderr)
        return 1
    if not isinstance(response, dict):
        print("bulk_read: the API answered with something that is not a message", file=sys.stderr)
        return 1
    stop = response.get("stop_reason")
    if stop == "refusal":
        print("bulk_read: the model declined this request; read the lines you need instead",
              file=sys.stderr)
        return 1
    text = answer_text(response)
    if not text:
        print("bulk_read: the model returned no answer", file=sys.stderr)
        return 1
    print(text)
    if stop == "max_tokens":
        print(f"[bulk_read: the answer was cut at {args.max_tokens} tokens; ask a narrower question]")
    print(footer(args.model, response))
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run(args)
    except UsageError as exc:
        print(f"bulk_read: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
