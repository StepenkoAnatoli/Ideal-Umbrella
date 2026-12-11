# Grok validation

The adapter has its own tests and does not reuse Claude or OpenAI token or price assumptions.
Run from `grok/`:

```bash
python -m unittest discover -s tests -v
python -m compileall -q umbrella.py grok_umbrella
```

The suite covers the three usage shapes (Grok Build `usage.json`, xAI Responses, Chat
Completions), subset accounting, reasoning reported outside output, recorded-cost pass-through,
partial/incomplete/subagent warnings, copied-session and streamed-response deduplication,
privacy of reports, reminder bands and compaction resets, unsafe session IDs, installer
round-trip with a BOM and CRLF `config.toml`, preservation of existing tables and of the user's
own hooks and rules files, rollback, edited-file preservation, a corrupt backup, an install
record naming files outside the namespace, isolated installed execution, and the installed hook
run through `sh -c` (POSIX) or PowerShell (Windows) with a home path containing spaces.

From the repository root, `python -m pytest -q tests/test_grok_entrypoint.py` runs the suite,
checks the separate entry point, the platform table in the root README, deeply nested JSON,
and Unicode output paths. The root CI runs it on Python 3.12+ on Ubuntu and Windows; the 3.10
job skips Grok execution.

Only synthetic fixtures are committed. The fixtures follow the field names in Grok Build's
public source (see [research](grok-research.md)); they were not captured from a live Grok
Build session, because none was run for this change. A real `usage.json` and `signals.json`
from the installed CLI should be checked before trusting the numbers.

These checks do not establish savings, task quality, account-wide usage, or subscription credit
changes. For an effectiveness measurement, compare matching tasks with the same model, effort,
repository state, tool access, and acceptance checks, recording total usage, correctness,
completion time, and cache conditions together.
