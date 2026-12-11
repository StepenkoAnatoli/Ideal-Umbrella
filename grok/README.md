# Grok Umbrella — for Grok Build

**Help Grok Build keep its working context focused, remember progress, and measure token usage.**

Grok Umbrella is the Grok Build edition of [Ideal-Umbrella](../README.md), built on the same
basis as the [GPT edition](../gpt/README.md). It installs working rules and a local checkpoint
reminder, and adds two output budgets. You can also run reports to see where context and tokens
go. It does not guarantee lower costs.

[Install](#install-step-by-step) · [Make Grok use it](#how-do-i-make-grok-use-it) ·
[Check usage](#run-your-first-usage-report) · [Troubleshooting](#troubleshooting) ·
[Technical reference](docs/reference.md)

## Is this for me?

Use this edition with **Grok Build, the `grok` terminal agent** (TUI, headless `grok -p`, or
ACP). You need **Python 3.11 or newer** and Git. Grok Umbrella itself needs no API key, paid API
call, or extra Python package. Your normal Grok sign-in is separate.

This does not install into grok.com or X chats, and it does not configure the Grok Build
desktop Agents Window. Claude Code users should follow the [Claude guide](../README.md); Codex
users the [GPT guide](../gpt/README.md). Keep the installers separate: `grok/umbrella.py` is
for Grok Build, `gpt/umbrella.py` for Codex, and the root `config/install.py` for Claude Code.

## What actually happens?

| Part | What it does | When it runs |
| --- | --- | --- |
| Working rules | Ask Grok to focus searches, bound tool output, and maintain a concise checkpoint. | Loaded as a global rule when Grok starts a session. |
| Optional budgets | Lower the shell and MCP output ceilings when those tables are not already set. | Applied through `config.toml` in the Grok home. |
| Checkpoint reminder | Reads the session's reported context use and can remind Grok to save progress. | After a tool call, when a usable estimate crosses a reminder band. |
| Usage reports | Report input, cached input, output and reasoning tokens, and Grok Build's recorded cost. | Only when you or your agent run an analysis command. |

A **checkpoint** is a short note with the objective, decisions, changed files, checks,
open issues, and next action. The reminder asks the agent to write it; it does not write
the note itself. Rules are guidance, not a guarantee of agent behavior.

## Install step by step

Open a terminal (or PowerShell on Windows). Check your tools:

```bash
python --version
git --version
grok version
```

If your system uses `python3`, substitute it for `python` in every command below. Install
Grok Build first if `grok` is missing: [Grok Build install](https://x.ai/docs/build/overview).

### 1. Download this edition

```bash
git clone https://github.com/StepenkoAnatoli/Ideal-Umbrella.git
cd Ideal-Umbrella/grok
```

Run the remaining commands from this `grok` directory.

### 2. Preview the changes

```bash
python -I umbrella.py install --dry-run
```

This lists what would change without installing anything. `-I` isolates Python from
Python environment variables and user site packages.

### 3. Install and check the files

```bash
python -I umbrella.py install
python -I umbrella.py verify
```

Look for `"files_match_install": true`. The installer backs up `config.toml` before changing
it, and preserves your model, reasoning effort, permissions, sandbox, and tool access.
See [what it installs](#what-files-does-it-change).

### 4. Load the setup in Grok

Start a **new** `grok` session so it reads the new rule, hook and config. Global hooks in the
Grok home are always trusted, so no `/hooks-trust` step is needed. Open **`/hooks`** and check
that the PostToolUse hook from `grok-umbrella.json` is listed.
[Grok Build hooks](https://x.ai/docs/build/features/hooks).

### 5. Confirm the rules are loaded

```bash
grok inspect
```

`grok inspect` lists each rules file Grok found with its approximate token count; look for
`rules/grok-umbrella.md`. You can also ask in a session:

> Check whether the Grok Umbrella rules are loaded. Summarize the active rules and keep a concise checkpoint for this task.

`verify` checks files; `inspect` checks what Grok discovers. Neither alone proves the hook
executed. The hook normally stays quiet below its reminder threshold.

## How do I make Grok use it?

**Install once for your Grok home. You do not need to paste this README into every session.**

Grok Build loads every `*.md` file in `~/.grok/rules/` as a global rule in every project,
before the project's own `AGENTS.md` files.
[How Grok loads rules](https://x.ai/docs/build/features/project-rules).

You can also ask directly:

> Use Grok Umbrella's workflow for this task. Keep searches focused, save long logs to files, and update the checkpoint after meaningful progress.

Grok Umbrella does not switch models, lower reasoning effort, disable tools, change
permissions, restart sessions, or compact history.

## What files does it change?

The Grok home defaults to `~/.grok` (`%USERPROFILE%\.grok` on Windows). If you set
`GROK_HOME`, that directory is used instead.

| Inside the Grok home | Purpose |
| --- | --- |
| `rules/grok-umbrella.md` | The working rules, as a file of their own. Your other rules are not touched. |
| `hooks/grok-umbrella.json` | The PostToolUse checkpoint monitor, as a hooks file of its own. |
| `config.toml` | Adds missing budgets with the balanced preset; preserves existing settings. |
| `grok-umbrella/runtime/` | Stores the Python code used by the hook. |
| `grok-umbrella/backups/` and `grok-umbrella/install-record.json` | Store backups and track installer ownership. |
| `grok-umbrella/state/` | Stores reminder bands and compaction counts, not chat text. |

The default **balanced** preset adds these values only when the table is absent:

```toml
[toolset.bash]
output_byte_limit = 12000

[mcp]
max_output_bytes = 12000
```

Grok Build's own defaults are 30,000 bytes for shell output and 20,000 bytes for MCP tool
output. 12,000 matches the shell ceiling the Claude edition ships (`bashOutputMaxChars`).
These are experimental starting budgets, not measured optimal settings, and output past them
is cut short for the model, so the rules ask Grok to send long logs to files. An existing
`[toolset]` or `[mcp]` table is preserved in full. On an uninstalled home, use
`python -I umbrella.py install --preset observe` to add the rules and the monitor without these
budgets. Observe still adds instructions; it is not a passive baseline.

## Run your first usage report

After a Grok session, return to `grok` and run:

```bash
python -I umbrella.py analyze --latest 3 --output output/usage.json
```

Open `output/usage.json` in a text editor, or ask Grok to explain it. It reports:

- Input and output tokens, with cached input and reasoning kept as subsets.
- The cost Grok Build itself recorded for each session, where it recorded one.
- Per session: model calls, turns, last context estimate and window, compactions, tool calls.
- Warnings about partial cost, incomplete usage, subagents, or malformed files.

This reads the `usage.json` file Grok Build keeps in each session folder under
`~/.grok/sessions/` (the same data `grok usage <session-id>` prints). It is not an account bill
or a complete history. Reports omit prompts, commands, and tool results, but contain session IDs,
model IDs, and tool names. Check their contents before sharing them.

[More commands: comparisons, rules/skill audits, xAI API request audits, and rates](docs/reference.md).

## Troubleshooting

| What you see | What to do |
| --- | --- |
| `python` is missing, or `tomllib` is not found | Install Python 3.11+, or use `python3` if that is your installation. |
| `umbrella.py` cannot be found | Enter the repository's `grok` directory. |
| No reminder appears | Check `/hooks`. Silence is normal below the threshold, before the first tool call, or when the session has no reported context window yet. |
| Rules are missing | Run `grok inspect`; check `GROK_HOME` and that `rules/grok-umbrella.md` exists. |
| `verify` reports a changed file | Inspect that file. Later edits by you or another tool change it; this is not automatically a broken hook. |
| No usage files are found | Complete a Grok session first, or pass a session folder or `usage.json` path. |
| An install was interrupted or a lock remains | Follow the [recovery notes](docs/reference.md#undo-and-recovery). |

## Update or remove it

Updates use uninstall then reinstall; there is no in-place upgrade command:

```bash
python -I umbrella.py uninstall --dry-run
python -I umbrella.py uninstall
```

To update, pull the latest source, then run `install` and `verify` again. To remove it, stop
after uninstall. Backups and reminder state are retained for inspection. Edited files are
preserved where the installer cannot safely restore them.

## Development and evidence

Version **0.1.0**. Standard-library runtime; no telemetry or network calls from the tool.
Run `python -m unittest discover -s tests -v` from `grok/` for its tests. The
[repository CI](../.github/workflows/ci.yml) also runs the suite on its Python 3.12+ jobs on
Windows and Ubuntu through `tests/test_grok_entrypoint.py`.

See [validation and limits](docs/validation.md), [Grok research](docs/grok-research.md),
[technical reference](docs/reference.md), and [attribution](NOTICE.md). No matched task
benchmark currently proves savings or better quality for Grok.
