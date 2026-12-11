"""Normalize Grok usage without adding cached input twice.

Three shapes are accepted, each documented by its source:
- Grok Build's per-session usage.json summary (camelCase): inputTokens, outputTokens,
  cachedReadTokens, cacheCreationTokens, reasoningTokens. Grok Build's own total is
  input + output, and its output includes reasoning.
- xAI Responses API usage: input_tokens, output_tokens, input_tokens_details.cached_tokens,
  output_tokens_details.reasoning_tokens.
- xAI Chat Completions usage: prompt_tokens, completion_tokens,
  prompt_tokens_details.cached_tokens, completion_tokens_details.reasoning_tokens.
Cached reads are a subset of input. When an API response's own total_tokens equals
input + output + reasoning, reasoning was reported outside output and is added to it, so
"output" always includes reasoning here.
"""
import math

KEYS = ("input", "cached", "write", "output", "reasoning")


def integer(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**63:
        raise ValueError("token counts must be non-negative integers")
    return value


def _details(raw, key):
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return value


def normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError("usage must be an object")
    if "inputTokens" in raw and "outputTokens" in raw:
        values = (raw["inputTokens"], raw.get("cachedReadTokens", 0), raw.get("cacheCreationTokens", 0),
                  raw["outputTokens"], raw.get("reasoningTokens", 0))
        total = None
    elif "input_tokens" in raw and "output_tokens" in raw:
        details, out = _details(raw, "input_tokens_details"), _details(raw, "output_tokens_details")
        values = (raw["input_tokens"], details.get("cached_tokens", 0), 0,
                  raw["output_tokens"], out.get("reasoning_tokens", 0))
        total = raw.get("total_tokens")
    elif "prompt_tokens" in raw and "completion_tokens" in raw:
        details, out = _details(raw, "prompt_tokens_details"), _details(raw, "completion_tokens_details")
        values = (raw["prompt_tokens"], details.get("cached_tokens", 0), 0,
                  raw["completion_tokens"], out.get("reasoning_tokens", raw.get("reasoning_tokens", 0)))
        total = raw.get("total_tokens")
    else:
        raise ValueError("missing input/output token counts")
    u = dict(zip(KEYS, map(integer, values)))
    if total is not None:
        total = integer(total)
        if u["reasoning"] and total == u["input"] + u["output"] + u["reasoning"]:
            u["output"] += u["reasoning"]  # reported outside output; fold it in once
    if u["cached"] + u["write"] > u["input"] or u["reasoning"] > u["output"]:
        raise ValueError("usage subsets exceed their total")
    return u


def enrich(u):
    return {**u, "ordinary_input": u["input"] - u["cached"] - u["write"],
            "total": u["input"] + u["output"],
            "cache_read_fraction": round(u["cached"] / u["input"], 4) if u["input"] else None}


def estimate(u, rates):
    """Caller supplies per-million rates for the exact model; nothing is assumed."""
    if not isinstance(rates, dict):
        raise ValueError("model rates must be an object")
    components = {"input": u["input"] - u["cached"] - u["write"], "cached_input": u["cached"],
                  "cache_write": u["write"], "output": u["output"]}
    total = 0.0
    for key, count in components.items():
        if not count:
            continue
        rate = rates.get(key)
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
            raise ValueError(f"missing/invalid rate: {key}")
        total += count * rate / 1_000_000
    return round(total, 8)
