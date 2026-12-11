"""Offline inventories and xAI API request advice. No network or credential access."""
import hashlib
import json
from pathlib import Path

# File names Grok Build loads as rules in each directory (docs: AGENTS.md / project rules).
RULE_NAMES = ("AGENTS.md", "Agents.md", "AGENT.md", "CLAUDE.md", "Claude.md", "CLAUDE.local.md")


def inventory(folder):
    root, result = Path(folder), []
    if not root.is_dir():
        raise ValueError("audit path must be a directory")
    for path in root.rglob("*.md"):
        relative = path.relative_to(root)
        if path.is_symlink() or any(part in (".git", "node_modules", ".venv") for part in relative.parts):
            continue
        if path.name == "SKILL.md":
            kind = "skill"
        elif path.name in RULE_NAMES:
            kind = "instructions"
        elif path.parent.name == "rules":
            kind = "rule"
        else:
            continue
        text = path.read_text(encoding="utf-8-sig")
        result.append({"path": relative.as_posix(), "characters": len(text), "kind": kind})
    return {"files": sorted(result, key=lambda x: x["characters"], reverse=True),
            "note": "Source-file sizes, not measured injected context. Grok Build loads rules files in full; "
                    "run 'grok inspect' to see which files a session actually finds and their approximate tokens."}


def history(request):
    """The conversation list a request sends: Responses 'input' or Chat Completions 'messages'."""
    for key in ("input", "messages"):
        value = request.get(key)
        if isinstance(value, list):
            return key, value
    return None, None


def request_audit(requests):
    reports, previous = [], None
    canonical = lambda x: json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    for request in requests:
        if not isinstance(request, dict):
            raise ValueError("request must be a JSON object")
        tools = request.get("tools", [])
        if not isinstance(tools, list) or any(not isinstance(t, dict) for t in tools):
            raise ValueError("tools must be an array of objects")
        key, items = history(request)
        stable = {"model": request.get("model"), "instructions": request.get("instructions"), "tools": tools,
                  "reasoning": request.get("reasoning"), "reasoning_effort": request.get("reasoning_effort")}
        digest = hashlib.sha256(canonical(stable).encode()).hexdigest()
        notes = []
        if not request.get("prompt_cache_key"):
            notes.append("No prompt_cache_key in the body. xAI recommends prompt_cache_key (or the x-grok-conv-id header, which a body file cannot show) to maximize cache hits.")
        if previous:
            changed = [name for name in stable if stable[name] != previous["stable"][name]]
            if changed:
                notes.append("Potential prefix changes: " + ", ".join(changed) + ". Inspect cached_tokens in the responses; this is not proof of a miss.")
            old = previous["items"]
            if key and key == previous["key"] and old is not None and "previous_response_id" not in request:
                if len(items) < len(old) or any(canonical(a) != canonical(b) for a, b in zip(old, items)):
                    notes.append("Earlier messages differ from the previous request. xAI serves only an unchanged leading prefix from cache; append new messages instead of editing, removing, or reordering.")
        if "previous_response_id" in request and isinstance(items, list) and len(items) > 1:
            notes.append("Check for replayed history: previous_response_id chaining normally sends only new input.")
        if key == "input" and "previous_response_id" not in request and isinstance(items, list):
            replays = any(isinstance(i, dict) and i.get("role") == "assistant" for i in items)
            include = request.get("include") if isinstance(request.get("include"), list) else []
            has_reasoning = any(isinstance(i, dict) and i.get("type") == "reasoning" for i in items)
            if replays and not has_reasoning and "reasoning.encrypted_content" not in include:
                notes.append("History is replayed without reasoning items or reasoning.encrypted_content; for reasoning models the cache can match only up to the first turn that lost its reasoning.")
        reports.append({"model": request.get("model"), "tools": len(tools),
                        "tool_schema_characters": len(canonical(tools)), "prefix_settings_fingerprint": digest[:16],
                        "recommendations": notes})
        previous = {"stable": stable, "key": key, "items": items}
    return {"requests": reports, "note": "Offline heuristics only. Request contents are never included in this report."}
