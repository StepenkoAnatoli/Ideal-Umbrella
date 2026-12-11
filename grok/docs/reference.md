# Grok Umbrella reference

[Back to the beginner guide](../README.md). Run commands from the repository's `grok/` directory.

## Rules, instruction and skill inventory

```bash
python -I umbrella.py audit /path/to/your/project --output output/rules.json
```

This ranks the files Grok Build reads as rules (`AGENTS.md`, `Agents.md`, `AGENT.md`,
`CLAUDE.md`, `Claude.md`, `CLAUDE.local.md`, and `*.md` directly in a `rules/` folder) and
`SKILL.md` files by characters. Grok Build loads rules files in full with no size cap, so a
large one costs context in every session. It does not measure which files a particular session
loaded; `grok inspect` lists those with approximate token counts.

## Compare after a matching task

```bash
python -I umbrella.py analyze ~/.grok/sessions/ENCODED-CWD/SESSION-ID --output output/after.json
python -I umbrella.py compare output/before.json output/after.json
```

`compare` divides each total by the model-call count Grok Build recorded. For a meaningful
experiment use the same task, repository state, model, reasoning effort, tool access, and
acceptance checks. Compare cold and warm cache runs separately. Record completion time and
correctness alongside tokens. A smaller prompt that causes more retries can cost more overall.

## What the analyzer reads

Each Grok Build session folder holds a `usage.json` (`session` totals, `turns`, and
`modelUsage` per model) and a `signals.json` (context tokens used, context window,
compaction and tool counters). The analyzer reads only numeric fields and tool names from
them, never `updates.jsonl`, `chat_history.jsonl` or the system prompt. Cost is
Grok Build's own `costUsdTicks` (10^10 ticks per US dollar), reported as recorded; partial
or missing cost is flagged, never filled in. A copied session folder is counted once.
Subagent spend can fold into its coordinator session, so totals that also include the child
sessions can count it twice; the report warns when a session has subagents.

Saved xAI API responses (`.json`, or `.jsonl` with one response per line) are also accepted.
Both Responses (`input_tokens`, `input_tokens_details.cached_tokens`) and Chat Completions
(`prompt_tokens`, `prompt_tokens_details.cached_tokens`) usage shapes are read, deduplicated
by response `id`, keeping the final streamed counts.

## Hook and continuity

Only one hook is installed: `PostToolUse` with no matcher, in `hooks/grok-umbrella.json`.
Grok Build discards `additionalContext` from a `UserPromptSubmit` hook that allows the prompt,
so a prompt-time note would never reach the model; a `PostToolUse` note arrives next to the
tool result instead. The cost is one short Python process per tool call. The hook reads the
session's `signals.json` (found by the event's `sessionId` under `sessions/`, at most 1 MiB),
and writes state only when the reminder band changes. Below the threshold (default 75%) it adds
nothing. A new 10% band, or a compaction, allows one more reminder. It never blocks, starts a
session, compacts, or calls a model. All hook errors exit successfully with a short diagnostic.

The estimate is the session's last recorded context use; the next request can be larger.
Session files are an unstable compatibility interface. If the window is absent or zero, the
reminder stays quiet rather than guessing a model's capacity. State is one small file per
session under `~/.grok/grok-umbrella/state/`, retained until you delete it.

Grok Build also auto-compacts as the window fills (`[session] auto_compact_threshold_percent`).
The reminder is meant to land before that, so the checkpoint survives compaction. See the
[checkpoint template](../templates/checkpoint.md).

## Optional API tools

```bash
python -I umbrella.py analyze saved-response.json --rates my-model-rates.json
python -I umbrella.py audit-requests request-1.json request-2.json
```

Rates are supplied per million tokens and keyed by the exact model ID:

```json
{
  "your-model-id": {
    "input": 1,
    "cached_input": 0.1,
    "output": 5,
    "cache_write": 1.25
  }
}
```

**Those are illustrative numbers, not xAI prices.** Supply the rates for your model from xAI's
pricing page. Cached reads are a subset of input; output includes reasoning (an API response
that reports reasoning outside `completion_tokens`, as its own `total_tokens` shows, has it
added once). Missing required rates produce an unavailable estimate. API estimates do not
predict Grok subscription credits.

The request audit changes no requests and makes no API calls. It flags a missing
`prompt_cache_key`, earlier messages that differ from the previous request (xAI caches only an
unchanged leading prefix), history replayed alongside `previous_response_id`, and replayed
history that dropped reasoning items. It is advisory; check `cached_tokens` in real responses
before acting on a suggestion.

## Undo and recovery

```bash
python -I umbrella.py uninstall --dry-run
python -I umbrella.py uninstall
```

`--home ABSOLUTE_PATH` selects a Grok home for install, verify, uninstall, hook, or default
analysis. The installer refuses linked target paths, malformed configuration, an existing
`rules/grok-umbrella.md` or `hooks/grok-umbrella.json` it did not create, and untracked runtime
files. It journals backups before applying changes, rolls back ordinary write failures, and
leaves a pending record after abrupt interruption; run uninstall to recover that pending
transaction before reinstalling.

Mutating commands use an exclusive `grok-umbrella/mutation.lock`. After an abrupt process
crash, inspect the recorded process ID and confirm no installer is running before removing a
stale lock. Recorded file and backup paths are restricted to the installer's owned namespace.

Edited config blocks and edited owned files are left in place with a notice. If the hooks file
changed, the runtime is retained so an edited hook is not left pointing at deleted code.

## Validation

```bash
python -m unittest discover -s tests -v
python -m compileall -q umbrella.py grok_umbrella
```

See [Grok-specific research](grok-research.md), [validation notes](validation.md), and
[attribution](../NOTICE.md). No percentage savings is claimed without matched measurements.
