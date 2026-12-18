# Big-file read guard: resume point

Branch `bulk-read-hook`, 2026-12-18.

Done:
- `hooks/read_guard.py`: PreToolUse hook for Read and Bash; denies a whole read of more than 350 lines; `--print-config`; fails open.
- `scripts/bulk_read.py`: Haiku 5.5 reader with line numbers, bullet answers, cost footer, `--dry-run`.
- Tests: `tests/test_read_guard.py`, `tests/test_bulk_read.py` (local fake API, no network).
- README "Big-file reads (opt-in)", "What did not work" (Headroom, code-writing skill, temperature), Contents, CHANGELOG, `notes/learnings.md`.

Open:
- No live Haiku call was made (no key in the build session): answer length and quality on real questions are unmeasured. First live run: `python -I scripts/bulk_read.py --question "..." config/install.py` and note the footer.
- Windows was not run locally; CI covers it.
- pyflakes and the keyline suite were not run locally (not installed in the build session); CI covers them.
- Token counts in the README measurement are characters / 4; re-run with tiktoken or `config/verify-tokens.py` for a closer figure.
