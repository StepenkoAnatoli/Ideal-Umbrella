# Grok-specific research — 2026-12-11

Scope: local Grok Build (the `grok` CLI) first; xAI API advice is separate and is not
silently applied to Grok Build or grok.com. Findings use xAI's Grok Build and API documentation
opened on this date, and the public `xai-org/grok-build` source at commit
`2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8` (2026-09-29). That source can lag the CLI you have
installed; where the two could differ, the implementation reports unknown shapes instead of
guessing.

## What changes from the Claude and GPT editions

The approach is the same: short working rules, a checkpoint reminder near the context limit,
output budgets, and measurements read from local files. Claude's settings, prices and measured
percentages, and OpenAI's token fields, cannot establish what helps Grok, so this is a separate
implementation over the files and hooks Grok Build documents.

| | Claude edition | GPT edition | Grok edition |
| --- | --- | --- | --- |
| Home | `~/.claude` | `~/.codex` / `CODEX_HOME` | `~/.grok` / `GROK_HOME` |
| Rules | section of `CLAUDE.md` | section of `AGENTS.md` | own file in `rules/` |
| Hook | `UserPromptSubmit` | `UserPromptSubmit` | `PostToolUse` (see 2) |
| Budget | `bashOutputMaxChars` | `tool_output_token_limit`, skills budget | `[toolset.bash] output_byte_limit`, `[mcp] max_output_bytes` |
| Usage source | transcripts | rollout JSONL | session `usage.json` + `signals.json` |

## 1. Rules: own file, loaded globally

Grok Build loads every `*.md` directly in `$GROK_HOME/rules/` as a global rule in every project,
before the project's `AGENTS.md` files, and loads rules files in full with no size cap; `grok
inspect` lists each with an approximate token count.
[AGENTS.md / project rules](https://x.ai/docs/build/features/project-rules) ·
[user guide](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/docs/user-guide/12-project-rules.md).

Implemented: `rules/grok-umbrella.md`, a file the installer owns outright, so no user file is
edited. Short rules, because every session pays for them.

## 2. Reminder: PostToolUse, because UserPromptSubmit context is dropped

Global hooks in `$GROK_HOME/hooks/*.json` are always trusted. Events include
`UserPromptSubmit`, `PostToolUse`, `PreCompact` and `PostCompact`; stdin is JSON with
`sessionId`, `cwd` and `hook_event_name`. The user guide's porting notes say an allowing
`UserPromptSubmit` hook's stdout and `additionalContext` are discarded rather than added as
context, while a `PostToolUse` hook's `additionalContext` is delivered to the model next to the
tool result. [Hooks](https://x.ai/docs/build/features/hooks) ·
[hooks user guide](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/docs/user-guide/10-hooks.md).

Implemented: one `PostToolUse` hook, no matcher, 5-second timeout, fail-open. Trade-off: a short
process per tool call instead of per prompt. Alternative not taken: a `Stop` hook's
`additionalContext` keeps the agent working, which would change behavior, not just remind.

## 3. Context estimate from signals.json

Sessions live in `$GROK_HOME/sessions/<encoded-cwd>/<session-id>/`. `signals.json` carries
`contextTokensUsed`, `contextWindowTokens` and `compactionCount`.
[Sessions](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/docs/user-guide/17-sessions.md) ·
[`SessionSignals`](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/signals.rs).

Implemented: the hook finds the file by `sessionId` (validated; no path segments), uses the
reported window only, and resets its band on a new compaction count.

## 4. Output budgets

`[toolset.bash] output_byte_limit` caps captured shell output (built-in default 30,000 bytes) and
`[mcp] max_output_bytes` caps inline MCP output (built-in default 20,000 bytes).
[Config reference](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/docs/user-guide/26-config-reference.md) ·
[shell default](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell-terminal/src/lib.rs) ·
[MCP default](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-tools/src/util/mcp_truncate.rs).

Implemented: both set to 12,000 by the balanced preset, only when the table is absent; the
Claude edition's shell ceiling is 12,000 characters. Not measured for Grok. A lower cap can hide
the line that matters, which is why the rules ask for logs in files.

## 5. Usage and cost accounting

`usage.json` holds per-session and per-turn `inputTokens`, `outputTokens`, `cachedReadTokens`,
`cacheCreationTokens`, `reasoningTokens`, `modelCalls`, `modelUsage` per model, and
`costUsdTicks` (10^10 per USD), with `costIsPartial` and `usageIsIncomplete` flags; Grok Build's
total is input + output. `grok usage <session-id>` prints the same file.
[`usage_file.rs`](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/usage_file.rs) ·
[`usage.rs`](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-chat-state/src/usage.rs) ·
[`usage_cmd.rs`](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-pager/src/usage_cmd.rs).

Implemented: subsets kept separate, copied sessions counted once, recorded cost passed through
(no prices assumed), partial/incomplete flags surfaced. Limit: subagent spend can fold into the
coordinator session; the report warns instead of guessing which child sessions overlap.

## 6. xAI API: cache the unchanged prefix

xAI caches the unchanged leading part of a request automatically and recommends
`prompt_cache_key` (or the `x-grok-conv-id` header). Editing, removing or reordering an earlier
message breaks the cache from that message on. For reasoning models, keep reasoning items (with
`include: ["reasoning.encrypted_content"]`) or use `previous_response_id`. Cached tokens appear
in `usage.input_tokens_details.cached_tokens` (Responses) or
`usage.prompt_tokens_details.cached_tokens` (Chat Completions).
[Prompt caching](https://x.ai/docs/developers/advanced-api-usage/prompt-caching) ·
[What breaks caching](https://x.ai/docs/developers/advanced-api-usage/prompt-caching/multi-turn) ·
[Usage & pricing](https://docs.x.ai/developers/advanced-api-usage/prompt-caching/usage-and-pricing).

Implemented: the offline request audit checks for these. No prices are included; rates are
caller-supplied.

## Not done, and why

- No compaction tuning (`auto_compact_threshold_percent`, `compaction_mode`): no Grok measurement
  shows a better setting, and compaction trades cache reuse for size.
- No model or effort routing: a quality trade-off that needs matched task evaluations first.
- No tool-output ranking: it would need `updates.jsonl`, whose line format is not documented; the
  analyzer stays on documented numeric files.
- No savings figure: needs matched tasks with the same model, effort, repository state and checks.
