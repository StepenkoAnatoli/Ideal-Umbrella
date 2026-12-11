"""Read Grok Build session usage files and saved xAI API responses. Never emit chat text."""
from collections import Counter, defaultdict
import json
from pathlib import Path
from .storage import read_json
from .usage import KEYS, normalize, enrich, estimate

TICKS_PER_USD = 10_000_000_000  # Grok Build stores cost as USD ticks, 1e10 per USD
MAX_FILE_BYTES = 64 * 1024 * 1024


def discover(paths, latest=None):
    """A directory yields its Grok Build session usage.json files; a file is taken as given."""
    files = set()
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_file():
            files.add(p.resolve())
        elif p.is_dir():
            files.update(x.resolve() for x in p.rglob("usage.json") if not x.is_symlink() and x.is_file())
        else:
            raise ValueError(f"not a file or directory: {p}")
    ordered = sorted(files, key=lambda p: (p.stat().st_mtime_ns, str(p)), reverse=True)
    if latest is not None:
        if latest <= 0:
            raise ValueError("latest must be positive")
        ordered = ordered[:latest]
    if not ordered:
        raise ValueError("no usage files found")
    return ordered


def values(path, warnings):
    if path.stat().st_size > MAX_FILE_BYTES:
        warnings["files_over_64_mib_skipped"] += 1
        return
    if path.suffix == ".jsonl":
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except (ValueError, RecursionError):
                    warnings["malformed_json_lines"] += 1
        return
    try:
        yield read_json(path)
    except (ValueError, RecursionError, UnicodeDecodeError):
        warnings["malformed_json_files"] += 1


def is_session_file(value):
    return isinstance(value, dict) and isinstance(value.get("session"), dict) and "inputTokens" in value["session"]


def number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def signals_for(path):
    """Numeric fields of the sibling signals.json; tool names, never tool inputs or results."""
    signals = path.with_name("signals.json")
    try:
        data = read_json(signals) if signals.is_file() and not signals.is_symlink() else None
    except (OSError, ValueError, RecursionError, UnicodeDecodeError):
        return None, True
    if not isinstance(data, dict):
        return None, data is not None
    tools = data.get("toolsUsed")
    return {"context_tokens": number(data.get("contextTokensUsed")),
            "context_window": number(data.get("contextWindowTokens")) or None,
            "compactions": number(data.get("compactionCount")),
            "tool_calls": number(data.get("toolCallCount")),
            "tool_failures": number(data.get("toolFailureCount")),
            "tools_used": sorted({t for t in tools if isinstance(t, str)}) if isinstance(tools, list) else []}, False


def analyze(files, rates=None):
    if rates is not None and not isinstance(rates, dict):
        raise ValueError("rates must be an object keyed by model ID")
    warnings, tool_sessions = Counter(), Counter()
    sessions, responses, details = {}, {}, {}
    for path in files:
        for value in values(path, warnings):
            if is_session_file(value):
                session_id = value.get("sessionId") if isinstance(value.get("sessionId"), str) and value["sessionId"] else path.parent.name
                try:
                    total = normalize(value["session"])
                except (ValueError, TypeError, AttributeError):
                    warnings["invalid_session_usage"] += 1
                    continue
                summary = value["session"]
                model = summary.get("primaryModelId") if isinstance(summary.get("primaryModelId"), str) and summary["primaryModelId"] else "unknown"
                per_model = {}
                raw_models = summary.get("modelUsage")
                if isinstance(raw_models, dict) and raw_models:
                    try:
                        per_model = {str(m): normalize(u) for m, u in raw_models.items()}
                    except (ValueError, TypeError, AttributeError):
                        warnings["invalid_model_usage_attributed_to_primary_model"] += 1
                        per_model = {}
                    if per_model and any(sum(u[k] for u in per_model.values()) != total[k] for k in ("input", "output")):
                        warnings["model_usage_differs_from_session_total_using_session_total"] += 1
                        per_model = {}
                if not per_model:
                    per_model = {model: total}
                ticks = summary.get("costUsdTicks")
                ticks = ticks if isinstance(ticks, int) and not isinstance(ticks, bool) else None
                if summary.get("costIsPartial") is True:
                    warnings["reported_cost_is_partial"] += 1
                if summary.get("usageIsIncomplete") is True:
                    warnings["usage_marked_incomplete_by_grok_build"] += 1
                calls = number(summary.get("modelCalls")) or 0
                previous = sessions.get(session_id)
                # Repeated copies of one session count once; keep the largest known total.
                if previous and total["input"] + total["output"] <= previous["total"]["input"] + previous["total"]["output"]:
                    warnings["duplicate_session_files_counted_once"] += 1
                    continue
                if previous:
                    warnings["duplicate_session_files_counted_once"] += 1
                sessions[session_id] = {"total": total, "by_model": per_model, "ticks": ticks, "calls": calls}
                signals, broken = signals_for(path)
                if broken:
                    warnings["unreadable_signals_files"] += 1
                subagents = path.with_name("subagents")
                if subagents.is_dir() and not subagents.is_symlink() and any(subagents.iterdir()):
                    warnings["sessions_with_subagents_totals_may_overlap_child_sessions"] += 1
                turns = value.get("turns")
                details[session_id] = {"session": session_id, "model": model, "model_calls": calls,
                                       "turns": len(turns) if isinstance(turns, list) else None,
                                       "last_context_estimate": signals["context_tokens"] if signals else None,
                                       "context_window": signals["context_window"] if signals else None,
                                       "compactions": signals["compactions"] if signals else None,
                                       "tool_calls": signals["tool_calls"] if signals else None,
                                       "tool_failures": signals["tool_failures"] if signals else None}
                for name in (signals or {}).get("tools_used", []):
                    tool_sessions[name] += 1
                continue
            items = value if isinstance(value, list) else [value]
            for item in items:
                if not isinstance(item, dict) or "usage" not in item:
                    warnings["records_without_usage_skipped"] += 1
                    continue
                identity = item.get("id")
                if not isinstance(identity, str) or not identity:
                    warnings["usage_records_without_response_id_skipped"] += 1
                    continue
                try:
                    u = normalize(item["usage"])
                except (ValueError, TypeError, AttributeError):
                    warnings["invalid_usage_records"] += 1
                    continue
                model = item.get("model") if isinstance(item.get("model"), str) and item["model"] else "unknown"
                old = responses.get(identity)
                # Final streaming counts replace earlier partial counts; don't sum them.
                if old and any(u[k] < old[1][k] for k in KEYS):
                    warnings["non_monotonic_duplicate_usage"] += 1
                elif not old or any(u[k] > old[1][k] for k in KEYS):
                    responses[identity] = (model, u)
    totals, by_model = Counter(), defaultdict(Counter)
    for record in sessions.values():
        totals.update(record["total"])
        for model, u in record["by_model"].items():
            by_model[model].update(u)
    for model, u in responses.values():
        totals.update(u)
        by_model[model].update(u)
    if not sessions and not responses:
        warnings["no_supported_usage_found"] += 1
    ticks = [r["ticks"] for r in sessions.values() if r["ticks"] is not None]
    model_calls = sum(r["calls"] for r in sessions.values()) + len(responses)
    result = {"schema_version": 1, "files": len(files), "sessions": len(sessions),
              "response_records": len(responses), "model_calls": model_calls,
              "usage": enrich({k: totals[k] for k in KEYS}),
              "by_model": {m: enrich({k: u[k] for k in KEYS}) for m, u in by_model.items()},
              "reported_cost": {"usd": round(sum(ticks) / TICKS_PER_USD, 6) if ticks else None,
                                "sessions_with_cost": len(ticks), "sessions_without_cost": len(sessions) - len(ticks)},
              "tools_used_in_sessions": dict(tool_sessions.most_common()),
              "session_details": list(details.values()), "warnings": dict(warnings),
              "notes": ["Cached input is a subset of input, and output includes reasoning; neither is added twice.",
                        "reported_cost is Grok Build's own recorded figure (costUsdTicks), not a price this tool computes; it is absent when Grok Build recorded none.",
                        "Subagent spend can fold into its coordinator session; including child sessions as well may count it twice.",
                        "Session files are a version-dependent interface; unknown shapes are reported, never counted as zero.",
                        "No subscription credit conversion or measured savings is inferred."]}
    if rates is not None:
        estimates = {}
        for model, u in by_model.items():
            try:
                if model.startswith("unknown"):
                    raise ValueError("model attribution unavailable")
                estimates[model] = {"usd": estimate(u, rates.get(model, {}))}
            except ValueError as error:
                estimates[model] = {"unavailable": str(error)}
        result["api_list_price_estimates"] = estimates
    return result


def compare(before, after):
    """Normalize measured usage per model call; not a causal savings claim."""
    b, a = before.get("model_calls"), after.get("model_calls")
    if not isinstance(b, int) or not isinstance(a, int) or not b or not a:
        raise ValueError("comparison needs reports with a nonzero model_calls count")
    metrics, totals = {}, {}
    for key in ("input", "cached", "write", "ordinary_input", "output", "reasoning"):
        old, new = before["usage"][key] / b, after["usage"][key] / a
        metrics[key + "_per_model_call"] = {"before": round(old, 2), "after": round(new, 2),
                                            "change_percent": round((new / old - 1) * 100, 2) if old else None}
        old_total, new_total = before["usage"][key], after["usage"][key]
        totals[key] = {"before": old_total, "after": new_total,
                       "change_percent": round((new_total / old_total - 1) * 100, 2) if old_total else None}
    warnings = []
    if before.get("warnings") or after.get("warnings"):
        warnings.append("Input reports contain accounting/coverage warnings; inspect them before interpreting changes.")
    if set(before.get("by_model", {})) != set(after.get("by_model", {})):
        warnings.append("The model sets differ.")
    return {"totals": totals, "model_calls": {"before": b, "after": a}, "metrics": metrics, "warnings": warnings,
            "note": "Descriptive comparison only. Total work can rise even if average call size falls. Match task, model, effort, tools, quality, and cache warmth before attributing a change to Umbrella."}
