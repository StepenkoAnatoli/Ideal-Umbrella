# Ideal-Umbrella

Make me waste fewer tokens while we work.

Rules and small tools for reducing repeated context overhead. Choose the implementation for your coding agent:

| Platform | Start here | Configuration directory |
| --- | --- | --- |
| Claude Code | [Claude quick start](#quick-start), using the existing `config/`, `hooks/`, and `scripts/` | `~/.claude` |
| [GPT / OpenAI Codex](gpt/README.md) | Separate **GPT Umbrella** implementation in [`gpt/`](gpt/), with its own installer, usage analyzer, tests, and research | `~/.codex` or `CODEX_HOME` |

[![GPT Umbrella preview: focus work, keep continuity, and measure usage.](gpt/assets/gpt-umbrella-preview.png)](gpt/README.md)

New to Codex setup? Follow the [GPT beginner guide](gpt/README.md#install-step-by-step).
The image illustrates the GPT workflow; it is not a measured savings comparison.

**The rest of this README describes Claude Code.** Its settings, prices, and measured savings do not apply to GPT/Codex. The GPT adapter targets local Codex and saved OpenAI API data; it does not modify ordinary ChatGPT chats. Read the [GPT setup and limitations](gpt/README.md) before installing it.

## Why

In the three largest Claude Code transcripts for this project (2,226 API responses, read 2026-10-23), list-price cost at Opus 5.5 rates was **43% cache reads, 37% cache writes and 20% output**. (That reading left out subagent transcripts, which `scripts/usage_breakdown.py` now counts with their session; with them the split may differ, and has not been measured again yet.) The cache writes were 100% 1-hour writes (`$8/MTok`), not 5-minute writes (`$5/MTok`). Every call re-reads the whole context, so the lever is a smaller context per call, not shorter wording.

Earlier versions of this README said 58% cache reads / 27% cache writes / 15% output. That was wrong: `scripts/usage_breakdown.py` priced every cache write at the 5-minute rate. The script now splits the two TTLs and prices each separately; the command to reproduce the split is under [Measured numbers](#measured-numbers).

## Quick start

Needs Python 3.10 or later and nothing outside the standard library (CI runs 3.10, 3.12, 3.13 and 3.14 on Ubuntu and 3.12 on Windows; the keyline tools also need `tiktoken`).

```bash
# 1. Clone and install user-level config. The installer is idempotent and backs up files it replaces.
git clone https://github.com/StepenkoAnatoli/Ideal-Umbrella.git
cd Ideal-Umbrella
python -I config/install.py

# 2. Open a NEW Claude Code session and verify.
claude -p "Call get_usage and list every context category with its tokens."

# 3. Optional: give a repository's cloud sessions the hook and the two keys.
python -I config/add_to_repo.py /path/to/your/repo
# Then, in that repository, git add the files its last line names ("Commit ... in that repository.") and commit.
```

Then turn off the three app switches by hand: **Settings -> Claude Code -> Browser**, **Claude.ai connectors**, and **Prompt suggestions**. These are account/app settings, not JSON keys; the installer cannot change them. The Browser switch is the largest measured win in the table below.

## What is applied to every session

| Piece | Where | Measured effect |
|---|---|---|
| Compact at 250k instead of ~1M | `autoCompactWindow: 250000` in `~/.claude/settings.json` | window 1,000,000 at 97% -> 250,000 at 87% |
| Half-size skills list | `skillListingBudgetFraction: 0.005` in `~/.claude/settings.json` | Skills 9,913 -> 4,919 tokens |
| Shell output capped at 12,000 characters | `bashOutputMaxChars: 12000` in `~/.claude/settings.json` (Claude Code 2.1.261+; older versions ignore it) | default is ~30,000 inline; `python -I scripts/top_waste.py` on 3 project folders: shell results over 12k were 25% of shell-result characters (the 12-30k bucket, 696 of 20,034 results); the 8-12k bucket is left alone. Past the cap the model gets a file path and a preview and reads back only what it needs. Cloud sessions (`config/repo-settings.json`) keep the default cap |
| Unused claude.ai connectors off | Settings -> Claude Code (app setting, account-wide) | new session 96,690 -> 81,423 tokens (-15.8%) |
| Code Browser off | Settings -> Claude Code -> Browser (app setting) | new session 82,504 -> 71,396 tokens (-11,108, -13.5%); no built-in browser or dev-server preview |
| Never-used tools dropped: Artifact, ScheduleWakeup, ReportFindings, SearchPlugins, SuggestPluginInstall, SuggestSkills (0 calls in 60 chats) | `permissions.deny` in `~/.claude/settings.json` (via `config/user-settings.json`) | fresh chat first call 65,483 -> 49,423 tokens (-25%). **Visualize cannot be denied this way**: the desktop app adds it outside the deny filter (checked 2026-10-19). |
| Prompt suggestions off | Settings -> Claude Code (app setting) | one fewer model request after every reply |
| Short reports from side sessions and subagents | `~/.claude/CLAUDE.md` (`config/CLAUDE.md` as a marked section; your own text in the file stays) | reports from other sessions averaged **5,126 characters (baseline; no after-size measured yet)** |
| Long chats: resume point in a file, then offer a fresh session past 150k tokens | same `~/.claude/CLAUDE.md` | the rules cost 341 tokens per session (`cl100k_base` via tiktoken on `config/CLAUDE.md`; 224 before the learnings rule, 288 before the effort rules), and the two marker lines around them about 18 more (counted with tiktoken `cl100k_base`, not measured in a session); a fresh session starts near 71k instead of carrying up to ~217k |
| Restarts: the resume point is updated at the end of each task (replaced, not appended) | same `~/.claude/CLAUDE.md` | a restart loses at most the task in progress; start a fresh chat from the resume point rather than reopening a long chat, because the prompt cache lives 1 hour |
| Finished side sessions are archived once their result is checked | same `~/.claude/CLAUDE.md` | keeps the sidebar clean; archived chats can be reopened |
| Effort: stop after 3 failed attempts at one fix and say so; a small, clear change goes straight to the build | same `~/.claude/CLAUDE.md` (`# Effort`, two lines) | stops a loop of retries that re-reads the same context on every call; +53 tokens per session (`cl100k_base` via tiktoken on `config/CLAUDE.md`, counted not measured in a session) |
| Learnings file: what the code cannot tell the next session (a choice and why; an approach dropped and why; a bug's cause found after failed attempts; a correction from you) | `notes/learnings.md` in the repository, started from `config/learnings.md` by `add_to_repo.py`; the rule that says when to write one is in the same `~/.claude/CLAUDE.md` | three Keyline lines under `decided`, `tried and ruled out`, `watch out`; read on demand, not every session; the template is 76 tokens, this repo's own file 341 |
| Hand-off reminder that does not rely on Claude noticing | `UserPromptSubmit` hook `hooks/context_check.py` (installed to `~/.claude/ballast/`) | reads real context size from transcript; on every prompt it shows you a savings line (`Ideal-Umbrella: floor 40k, now 42k`, and `saved 31k vs baseline` when `IDEAL_UMBRELLA_BASELINE` is set) that costs the model nothing; past 150k it tells Claude to offer a fresh session; repeats only every +25k, resets after compaction; ~1 s per message, 0 tokens to the model below 150k |

The install steps below reproduce the settings, `CLAUDE.md` and hook rows. The connectors, Browser and prompt-suggestion rows are app switches and must be set by hand; the table says which measured state each switch produced.

### Security model of the hook

`hooks/context_check.py` runs on every prompt you send, so it does as little as it can. It runs under `python -I` (no `PYTHON*` variables, no script folder on `sys.path`), uses the standard library only, starts no process and opens no network connection. It reads the hook event Claude Code sends on stdin and the last 4 MB of the transcript file that event names (`IDEAL_UMBRELLA_TAIL_BYTES`); the session id becomes a file name only after everything but letters, digits and `-` is dropped. It writes only a small state file per session under `~/.claude/ballast/state/` (removed after 30 days) and an error log, `~/.claude/ballast/context_check.log`, capped at about 1 MB (both follow `CLAUDE_CONFIG_DIR`). It never blocks a prompt: every error is caught and logged and the script exits 0, the installed command adds `|| exit 0` for a missing file or interpreter, and the hook entry has a 15 s timeout. The cloud copy written by `add_to_repo.py` exits at once unless `CLAUDE_CODE_REMOTE=true`.

## Install (automated)

```bash
python -I config/install.py              # install or update
python -I config/install.py --verify-only  # check only
python -I config/install.py --force        # also replace values you set yourself
python -I config/uninstall.py --dry-run    # preview the undo
python -I config/uninstall.py              # undo
```

The installer is **idempotent** and merges instead of replacing:

- Existing keys, `permissions.allow`, `permissions.ask`, custom `deny` rules and unrelated hooks are kept.
- An existing Ideal-Umbrella hook is updated in place; sibling hooks in the same entry stay. The installer and the uninstaller recognise the hook by its installed path: a command in an event the template names (`UserPromptSubmit`) that runs `ballast/context_check.py` (`add_to_repo.py`: `.claude/hooks/context_check.py`) is Ideal-Umbrella's. A hook of your own that names some other `context_check.py` (`my_context_check.py`, `~/tools/context_check.py`), or sits in another event (`Stop`), is left alone; `--verify-only` reports one in `UserPromptSubmit` as pointing elsewhere only when no Ideal-Umbrella hook sits beside it. A hook you wired by hand to `ballast/context_check.py` in another event (`PostToolUse`) is left by uninstall with a note, since uninstall deletes the file it runs: remove it from `settings.json` yourself.
- The hook command records the Python executable that ran the installer, so it does not depend on `python3` being on `PATH` (the Windows Store alias is often broken).
- In `~/.claude/CLAUDE.md` the installer owns only the lines between `<!-- Ideal-Umbrella rules: begin -->` and `<!-- Ideal-Umbrella rules: end -->`; your own text above or below them is never changed. A file without the markers gets the section added at the end (after a backup). A section you edited is backed up before it is replaced. Marker lines inside a code fence (``` or ~~~), and a copy of the rules inside one, are an example, not the section; an opening fence line that is never closed is ordinary text. If you later close a stray fence line below the section, the installer still finds the section, because it holds exactly the rules the install record names; since that is also what a fenced example of the section looks like after you delete the live one, no tool changes such a section: install leaves it (and stops, before any write, when the rules have changed), `--verify-only` warns, and uninstall leaves it and asks you to close the fence above it if it is the installed section. Marker lines that are broken (a begin without an end, two sections, an end before the begin) stop the install before anything is written. A file the earlier whole-file installer wrote is turned into the section, and an unmarked copy of the rules (left by that installer or copied by hand) is wrapped in the markers rather than added twice (a copy in a file that mixes LF and CRLF line endings, or one at the very end of the file without its final line break, is added once more as a section instead, which uninstall removes again). When the rules change, a copy you made by hand is updated in place and the installer says so; uninstall then leaves the new rules there, and your file from before the first install is in the backup it names. A marked section you added by hand before the first install ("Manual install" step 2) stays yours the same way: the installer updates its rules when they change and names the backup of your file, and uninstall leaves the section whole. Line endings (LF or CRLF) and a BOM are kept. Backups are named `<file>.bak-YYYYMMDD-HHMMSS` and are created with the file's own mode (a 0600 `settings.json` gets a 0600 backup; no temp file is ever more open than the file it replaces); a run repeated after a failure reuses one of those that already holds the same bytes (one it cannot read is skipped), and never a `.bak-` file you named yourself; a backup name in the install record is used only when it has that form, so uninstall never deletes another file the record names (a `CLAUDE.md` whose record names a backup without that form is left as is, with a note). The install record is written before the other files and keeps the record it replaces until the last write is done, so an install or update stopped by a failed write (a full disk) is still undone completely by the uninstaller or by running the installer again: for a change that never landed, the earlier record, which still describes the files, is used. A record that cannot be read (a hand edit that broke it, or a file only root may open after a `sudo` run) stops install and uninstall before anything is written (`--verify-only` does not check the record); fix it rather than delete it, since it holds what uninstall puts back (a UTF-8 BOM added by an editor is fine; a file saved as UTF-16, as PowerShell 5's `>` and `Out-File` do, is refused as not UTF-8). A rerun with nothing left to change still writes the record once without the one it kept, and the backup of an edited section made just before a failed `CLAUDE.md` write is deleted by uninstall (`CLAUDE.md` still holds the same edits). A folder the run cannot look into (`~/.claude` or `~/.claude/ballast` left by a `sudo` run, or the target folder of a linked `settings.json`) stops install, uninstall and add_to_repo with "cannot look at <path>" before anything is written (so does a `--home`, `CLAUDE_CONFIG_DIR` or `~` home inside such a folder, and add_to_repo's repo folder), and `--verify-only` with the same error, never "Missing" or "Nothing to undo". A `settings.json` that cannot be opened (no read permission, a folder in its place), nested more than 100 levels deep, holding a lone surrogate such as `\ud800` (valid JSON that UTF-8 cannot encode), or a number such as `1e400` that Python would write back as `Infinity` (not JSON), or a key given twice in one object (the rewrite would keep only the last), stops the installers before anything is written, and so does a home folder whose path is not UTF-8 (possible on Linux), which the hook command in `settings.json` could not hold. Verification compares only the section.
- A differing `settings.json` is backed up before it is replaced.
- Existing scalar settings are kept unless you pass `--force`. A value an earlier install wrote and you have not changed is updated when the template changes (for example after a `git pull`), without `--force`. Verification compares against the current template and prints a warning for each kept value, but still passes. A missing value fails verification.
- Everything is read and checked before anything is written, and `settings.json` is written after the hook file and `CLAUDE.md` (the install record comes first, naming every change the run makes, as described above), so an install that fails while reading or checking (for example a `CLAUDE.md` that is not UTF-8, or any of the four files, or a folder above one of them such as `~/.claude`, `~/.claude/ballast` or a `CLAUDE_CONFIG_DIR`, being a symlink to a missing target) changes nothing; so does a read-only file the run would write (it is refused before the first write, not at its own). A backup keeps the file's dates but not a read-only bit, so uninstall can delete it later. Every file is written whole or not at all (to a temp file beside it, then renamed over it), so a write that fails part way (disk full, a folder in the way) leaves the old file as it was and no hook entry in `settings.json`; the error message lists the backups and files written before it (a backup of `settings.json` made just before its write failed is deleted again, since it is a copy of the file as it still is).
- A symlinked `settings.json`, `CLAUDE.md` or hook file (dotfiles, stow) is written through; the link stays a link. A link to a read-only file (home-manager's Nix store) stops install and uninstall at that file with "read-only" and the path it points at: take the section out in the source, or replace the link with a file, then run again. A hard-linked file becomes a new file: the other links keep the old content. A file linked to one of the installer's own backups (put back with `ln -s`) gets a backup of its own, so the rules are never written into the only copy of your file.
- `CLAUDE_CONFIG_DIR`, when set, is where the files go (it is where Claude Code reads them), and no home folder is needed then; `--home` overrides it, with a warning on stderr from install, `--verify-only` and uninstall, since Claude Code still reads the variable's folder and not `<home>/.claude`. It must be an absolute path: Claude Code takes the value as it is (it does not expand `~`, an empty value is not unset, and a relative one is read from each project folder), so any other value stops the run. If you installed with a `~` or a relative value before, set it to the absolute path it was taken for (the expanded `~`, or the relative path from the folder you installed from) to uninstall.
- Verification also checks that the Python the hook command names still exists (a deleted venv or a pyenv bump leaves a command that `|| exit 0` silences); run `install.py` again to point it at the current Python.
- `--home` may be relative or `~`; it is turned into an absolute path, because Claude Code runs the hook from the project folder. An empty `--home`, a `~` or `~name` whose home folder is not there (on Windows `~name` is the folder beside your own home), no home folder at all, or a `HOME` (`USERPROFILE` on Windows) that is empty or not an absolute path (also behind `--home ~`), or, with no `HOME`, an empty home in your passwd entry, stops the run with a one-line error before anything is written; a `HOME` that is a symlink to a missing folder stops it as `--home` does. Only a leading `~` is expanded: `./~name` is a folder named `~name` in the current folder.

### Manual install

1. Merge `config/user-settings.json` into `~/.claude/settings.json`. Replace `python3` in the hook command with the Python executable on your machine, or use the automated installer.
2. Add `config/CLAUDE.md` to `~/.claude/CLAUDE.md` between a line `<!-- Ideal-Umbrella rules: begin -->` and a line `<!-- Ideal-Umbrella rules: end -->` (create the file if there is none). The installer and the uninstaller recognise the section by those two lines.
3. Copy `hooks/context_check.py` to `~/.claude/ballast/context_check.py`.
4. Settings -> Claude Code -> turn off **Browser**.
5. Settings -> Claude Code -> turn off **Claude.ai connectors**. The `disableClaudeAiConnectors` setting has no effect in the desktop app.
6. Settings -> Claude Code -> turn off **Prompt suggestions**.

## Cloud sessions

Cloud sessions don't read `~/.claude/`; they only read the repository's committed `.claude/settings.json`, and the repo-level hook only runs in single-repository cloud sessions.

### Single-repository cloud sessions

1. Run `python -I config/add_to_repo.py <repo>`.
2. Commit what its last line names ("Commit ... in that repository."): usually `.claude/settings.json`, `.claude/hooks/context_check.py` and, when the repository had none, `notes/learnings.md` (the learnings template); symlinks on the way are named too, and a file cloud sessions could not see gets a `note:` instead.
3. The hook runs only when `CLAUDE_CODE_REMOTE=true` (cloud), so local sessions are unaffected.

A repository's own symlinks are not trusted with your files: when `.claude/settings.json` or `.claude/hooks/context_check.py` is a symlink to a file of another name (`~/.bashrc`, `README.md`), or either one, through any link, lands in Claude Code's own folder (`~/.claude` or `CLAUDE_CONFIG_DIR`, which `config/install.py` looks after), `add_to_repo.py` stops before anything is written; replace the link with a plain file. A repository that itself lies inside that folder (a plugin marketplace clone) is refused with a message that says so instead; run `add_to_repo.py` on a repository outside it. A link to a file of the same name (a dotfiles copy) is still written through. The repository's own git settings run nothing: the git commands `add_to_repo.py` runs there turn off `core.fsmonitor` (a command an archive's or a shared drive's `.git/config` may name); the `git add` you run afterwards does not, so look at that folder's `.git/config` first when it did not come from a plain `git clone`.

`add_to_repo.py` keeps non-ASCII text as written, makes no backup (the repository's git history holds the earlier file; an untracked `.claude/settings.json` has no copy, so commit it or copy it first), and preserves other keys and hooks, updates an existing Ideal-Umbrella hook in place, and changes nothing on a second run. A scalar value the repository already sets (its own `autoCompactWindow`, say) is kept and reported; pass `--force` to replace it. `notes/learnings.md` is copied from `config/learnings.md` only when the repository has none; from then on it is the repository's own file, and later runs (`--force` included) leave it. It is a courtesy: when it cannot be written (a `notes` file in the way, a dangling `notes` link, a link into a folder it may not search) the run says so in a `note:` and still exits 0, and when git ignores `notes/` it is not copied, since cloud sessions would never see it. A hook or settings file that git ignores, or that lands outside the repository (through a folder symlink, or in a submodule, checked out or not, a nested repository or `.git`), is written all the same (local sessions use it), gets a `note:` on every run and is left out of the commit hint; the learnings file is not copied in either case. The note for an ignored file names the paths to pass to `git add -f`, quoted for the shell (the real path behind any link, and every ignored link on the way). A file reached through a symlink inside the repository is named in the hint by the path git knows, together with the link itself (`docs/learnings.md and notes` for `notes -> docs`). A link breaks in a clone when git ignores it, when its target is absolute or, walked on disk, climbs above the repository, or when it passes with `..` through a folder a clone lacks (ignored, untracked, nested); such a link gets a `note:` like an ignored file. When git cannot say whether a file or such a folder is ignored (an exit status other than 0 or 1, git missing in a repository), or cannot list what it records on the way, a `note:` says so. On Windows the `git add -f` paths are double-quoted; a `$`, `` ` `` or `%` in them gets a warning, since PowerShell or cmd may expand it.

To give one repository its own hand-off threshold, add `--handoff-at 120000` (tokens, a whole number above 0). It writes `"env": {"IDEAL_UMBRELLA_HANDOFF_AT": "120000"}` into `.claude/settings.json`; Claude Code passes `env` to the session and its hooks, and the hook reads that variable instead of the default 150,000. Other `env` keys stay. A different value already there is kept and reported unless you pass `--force`; running without `--handoff-at` leaves an existing value alone.

### Multi-repository cloud sessions (limitation)

In multi-repo cloud sessions the repo-level compact window and hook are not applied. Workaround: set `CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000` in the cloud environment's environment variables (claude.ai/code -> environment selector -> settings icon -> Environment variables). That applies the compact window to all cloud sessions regardless of repository count.

### Cloud setup script

`config/cloud-setup.sh` writes the rules into `CLAUDE.md` inside the cloud session (cloud sessions don't read your local one), in the folder Claude Code reads (`CLAUDE_CONFIG_DIR`, else `~/.claude`), as a section between the same markers `install.py` uses, found the same way (whole lines, trailing whitespace or a CRLF line end ignored, none inside a code fence): text the image or an earlier setup step put in the file stays as written, blank lines included (the blank lines on both sides of the old section become one gap, the larger of the two), a byte order mark included (a file that is only one gets the section right after it), a rerun replaces the section, a linked file stays a link (a link into a missing folder, or a link loop, is left alone with a note; a dangling link is followed by hand where `readlink -f` will not, as on busybox), an unreadable file is left alone with a "cannot read it" note, a file owned by another user or group or with a hard link is written in place so it keeps them, and a file with broken markers (an end before the begin, a second section) is left alone with a note on stderr. The new file is built beside the old one (a new temp file at mode 0600, so it is never more open than the file it copies; it takes that file's mode, read with `stat`, so busybox keeps it too, once it is whole, so a read-only `CLAUDE.md` gets the rules too and stays read-only) and moved over it, so a write cut short (a full disk) leaves `CLAUDE.md` as it was, with a note on stderr, and the setup step still exits 0. A file that cannot be replaced that way (a bind mount, a folder the session may not write) is written in place instead; a file that cannot be opened for writing either is left as it was with a "not written" note, and should the in-place write stop short, the note names the temp file that holds the whole text. No other run leaves a temp file behind. A folder in `CLAUDE.md`'s place is left alone with a note. It holds the rules from `config/CLAUDE.md` plus one cloud-only line: commit and push the progress file before offering a fresh session, because the cloud machine is discarded. Paste it into the cloud environment's setup script: it runs in a subshell with noclobber (`set -C`) off, so its own exits end only that part, it writes under a host script's `set -C` too, and the rest of the setup script runs on, under `set -e` too.

## Verify

Open a **new** Claude Code session and run:

```text
Call get_usage and list every context category with its tokens.
```

Expected: context categories include `cache_read`, `cache_creation`, `input`, `output` with totals reflecting the 250k compact window and reduced skill listing.

## Retry guard (opt-in)

`config/CLAUDE.md` asks Claude to stop after 3 failed attempts at one fix, but a rule is advice the model can skip. `hooks/retry_guard.py` makes it hold for shell commands: when exactly the same command has failed 3 times in a row with nothing changed in between, the next run is denied once, with a reason asking Claude to say what fails or to change something first. Each retry costs a full read of the context, so a stuck loop is one of the quickest ways to spend tokens for nothing.

A run that worked, any other shell command, a file edit, a compaction or any other tool ends the streak; `Read`, `Grep`, `Glob`, `LS` and `TodoWrite` do not, since they change nothing, and neither does a command another Ideal-Umbrella guard denied, since it never ran. A call still running beside the command (an edit in the same batch, or another run of the same command) also ends it, because it may already have changed something. The hook tells its own call apart by the event's `tool_use_id`; when an event has none and a run of the same command is still pending, it cannot tell, so it lets the call through. A call started before the failures that is still running (a slow build in the background) also lets it through, since it may yet change what the command reads. Only the newest 200 tool calls are looked at. When Claude asks again right after a deny, the call goes through, so a command that really must repeat (waiting for a server) is never stuck. Subagents are counted on their own.

It is not part of `config/install.py`. To turn it on, print the hook entry and merge it into `~/.claude/settings.json` (or a project's `.claude/settings.json`):

```bash
python -I hooks/retry_guard.py --print-config
```

The paths in the printed command are quoted for the shell, so a folder name with `$`, a backtick or a quote still works. On Windows, where Claude Code runs hooks with bash inside double quotes, a path holding `$`, a backtick or a leading `\\` is refused with a note to write the command by hand.

`IDEAL_UMBRELLA_RETRY_LIMIT` sets the number of failures (default 3) and `IDEAL_UMBRELLA_RETRY_GUARD=off` turns it off. It keeps no state, starts no process and opens no network connection: it reads the event on stdin and the last 4 MB of the transcript, and writes only an error log, `~/.claude/ballast/retry_guard.log`. Any error lets the call through.

To see whether it would help you, count the calls it would have asked about in your own transcripts (read-only):

```bash
python -I scripts/retry_count.py            # ~/.claude/projects; or name folders, and --limit N
```

It replays each transcript line by line, so a call is judged as the hook judges it: on its own message (the calls beside it in the same batch) and the lines before it, never a later result, with the hook's read window and call limit. It reads one line at a time. A resumed session's transcript can repeat the history of the one it continues; a line whose uuid was already read is replayed, so the next calls are judged with it, but counted once. A transcript that cannot be replayed is named on stderr and the others are still counted. It prints the number of transcripts and Bash calls, how many the guard would have denied, and the commands retried most, by a short hash and the program name only, because a command can hold a password or a token. `--hash-only` leaves the program name out too, for a report you pass on. `--show-commands` adds the command text with likely secrets masked; the masking is best effort, not a way to clean a transcript, so keep that output to yourself. No number is given here: it has not been run on real transcripts yet. The idea of watching for an agent stuck in a loop comes from gstack's runaway-stopper (MIT); no code was copied.

## Savings line

The hook prints one line to you on every prompt, as a `systemMessage` that Claude Code shows and never sends to the model:

```text
Ideal-Umbrella: floor 40k, now 42k
```

The floor is the context of the session's first main-chain call (input, cache write and cache read: the system prompt, the tools and the first message); `now` is the context after the last call. Set `IDEAL_UMBRELLA_BASELINE` to the floor of a session without Ideal-Umbrella (the numbers under [Measured numbers](#measured-numbers) put it near 71k on this setup) and the line ends in `, saved 31k vs baseline`, or `, 2k over baseline` when the floor is above it. Unset or 0, no saving is shown; a value under 1000 is ignored with a warning. The floor includes the first message, so the comparison holds only after a short first prompt. The floor is looked for within 4 times `IDEAL_UMBRELLA_TAIL_BYTES` of the transcript start, and a record of `IDEAL_UMBRELLA_TAIL_BYTES` or more is read in pieces of that size, which do not parse: set it below the size of the first turn and the line is left out. The line is left out until the transcript holds a first call (the hook runs before the first model call of a session), and on `PostToolUse`, where it would repeat on every tool call. Right after a compaction `now` is the compacted conversation without the system prompt and the tools, so it can be below the floor until the next call; the line then reads `now 20k after compaction`. The saving is taken from the shown thousands, so the line adds up. Past the hand-off threshold the same line carries the notice: `Ideal-Umbrella: floor 40k, now 152k; over 150k, a fresh session is due at the next step boundary.` The note for the model goes in `additionalContext` on `UserPromptSubmit` and `PostToolUse` only; a hook wired to another event (`Stop`) sends the notice to the user alone, since that event's output has no such field.

## Learnings file

`notes/learnings.md` is where a session leaves what the code cannot tell the next one: a choice and why under `decided`; an approach dropped and why under `tried and ruled out`; a bug's cause found after failed attempts, or you correcting how something is done here, under `watch out`. One Keyline line per heading, items split by semicolons, no markdown; `keyline/keyline_lint.py` accepts the file. The template is `config/learnings.md`; `add_to_repo.py` copies it when the repository has none, and the rule that says when to write a line is in `config/CLAUDE.md` and in `keyline/CLAUDE-snippet.md`. This repo's own file is `notes/learnings.md`.

## Big-file reads (opt-in)

A file read whole stays in the context, and every later call of the session pays for it again as a cache read. Read results are 30% of tool-result characters in the sessions measured under "Measured numbers". `hooks/read_guard.py` is a PreToolUse hook that stops a whole read of a big file before it happens: a Read, or a plain `cat`, `nl`, `head`, `tail`, `less`, `more` or `bat` in Bash, that would put more than 350 lines of one file into the context is denied, and the reason tells Claude what to do instead:

- to learn something about the file, ask a cheap model with `scripts/bulk_read.py` (offered only when a key is set), which prints only bullets that start with `path:line`;
- to edit or quote exact text, find the lines with Grep or the bullets and Read only those, with `offset` and a `limit` of 350 or less (a part read is enough for Edit).

A rule in `CLAUDE.md` saying the same is advice the model may skip; a denied call is not. Spotify's "shunt" plugin found the same and reports about 90% fewer tokens on its Java monorepo; the code here is written from scratch, none of it is copied.

What passes untouched: a Read with a `limit` of 350 or less, or one starting so near the end that the rest is short; a missing, binary, image, PDF or notebook file. In Bash only two shapes are judged, `READER FILE...` and `cd DIR && READER FILE...`, where the reader is `cat` (with options that still print every line), `nl`, `head`, `tail`, `less`, `more` or `bat`; anything else passes, because a list, condition, wrapper, assignment prefix (`FOO=1`), `cd` that `CDPATH` may redirect, pipe, redirect, script, quoting the guard cannot follow, `$(...)`, a variable or glob in a file name, `-c` or `-f` can change whether the reader runs, where, or how much it prints. Any error lets the call through (exit 0, no output). The hook reads the event and the named file, writes nothing and opens no connection.

It is not part of `config/install.py`, because the cheap-model half needs an API key and spends money. To turn it on, print the hook entry and add it to the `hooks` of `~/.claude/settings.json` or a repository's `.claude/settings.json`:

```bash
python -I hooks/read_guard.py --print-config
```

Settings: `IDEAL_UMBRELLA_READ_MAX_LINES` (default 350), `IDEAL_UMBRELLA_READ_GUARD=off` to turn it off, `IDEAL_UMBRELLA_API_KEY` for `bulk_read.py` (it falls back to `ANTHROPIC_API_KEY`, but where Claude Code runs that variable can make Claude Code itself bill your API account instead of your subscription), `IDEAL_UMBRELLA_BULK_MODEL` (default `claude-haiku-5-5`).

`bulk_read.py` sends the files with line numbers to Claude Haiku 5.5 ($0.10 per million input tokens, $0.50 per million output tokens up to 100K tokens per prompt; checked 2026-12-18) and stops at 350,000 characters so one call stays under that price line. `--dry-run` shows what would be sent without a network call. The answer is a cheaper model's summary: read the lines it points to before an edit.

Measured on 2026-12-18 on `config/install.py` (1,458 lines; token counts are characters / 4, a directional estimate, because tiktoken was not available):

```bash
python -I scripts/bulk_read.py --dry-run --question "Where does install.py write settings.json?" config/install.py
```

- A whole Read puts 82,369 characters (about 20,600 tokens, line numbers included) into the context. The dry run sends 79,004 characters (about 19,750 tokens) to Haiku instead.
- What enters the context in its place is the answer, at most 2,000 tokens (`--max-tokens`), so at least 90% fewer tokens stay in the context; a 60-line part read for an edit adds about 680 tokens.
- At list prices with a 1-hour cache, the whole read costs about $0.165 to write into the cache and about $0.0041 on every later call. The Haiku call costs at most $0.003 (19,750 input tokens and 2,000 output tokens), so it pays for itself by the first later call.
- Not measured: a live call (no key was used), so the length and the quality of a real answer are unknown. Check your own: the footer line of every answer prints the tokens used and the cost.

## Undo

Run `python -I config/uninstall.py` (add `--dry-run` to preview). The installer records what it changed in `~/.claude/ballast/install-record.json`; the uninstaller uses that to put back values that were there before (including ones replaced with `--force`), remove only the `permissions.deny` tools it added, remove its hook entry (sibling hooks stay), delete the copied hook, and remove the Ideal-Umbrella section from `CLAUDE.md`. It compares against the values the install wrote, so a `git pull` that changes the templates in between does not get in the way. Values you changed after installing are left alone and reported, and a key you deleted by hand stays deleted, even after another install put it back (also one a `--force` install had replaced; a note then names the value from before the install). In `CLAUDE.md` only the marked section goes; the blank line the installer put before it goes too when nothing follows the section (also when an editor or git changed the file's line endings since, and when a line was then added with the old ones; a line added with CRLF above a text that ends in a bare CR keeps that CR (a text that is only that CR, or a line break and that CR, reads as blank lines you typed and loses it; a text that is only that CR, with that blank line also deleted, reads as a line with no final line break converted to CRLF, and loses the CR and the line break typed before it), unless you also deleted that blank line and a text with LF line ends ends in a line break and that CR: those two bytes then read as the installer's LF and a CRLF blank line you typed, and go (a text the install wrote with CRLF keeps them, with one of the installer's CRLF left); when you deleted that blank line, the line break your text ended with stays), and stays when you added text after it. Your own text stays byte for byte, with one exception: some files read two ways, and uninstall picks one. A CR just before the last two line breaks is kept as the text's own unless the file still holds a CRLF and the install wrote CRLF. So after a conversion to CRLF, a deleted blank line and a blank LF line added above the section, a CR is kept (the bytes also read as a text ending in a bare CR with CRLF lines added), and a CRLF text ending in a bare CR keeps that CR when converted to LF, also with the blank line then deleted (one of the installer's LF may stay; a CRLF blank line typed after such a conversion is then kept too). A text holding CR CR LF still loses its last CR when converted to LF, since the conversion leaves a CRLF; with the blank line then deleted it also loses the line break before that CR when the text ends in a line break and that CR, and keeps the CR (with one of the installer's LF left) when it does not. A section you edited is left in place and reported. A file the install created and that holds nothing else is deleted; a symlinked one (dotfiles, stow) is emptied through the link instead, so the file the link points at does not keep the rules. After an upgrade from the whole-file installer, a file holding nothing but the section is replaced by the backup that installer made; if that backup has been deleted, `CLAUDE.md` is left in place and reported. The backup the installer made before adding the section, and the whole-file installer's backup, are deleted once the file is back to the same bytes; one that differs (you changed your own text since) is kept and named, also by the rerun of an uninstall that stopped part way, when `CLAUDE.md` is gone, and next to the note on a section you edited. A backup that `CLAUDE.md` is a link to (put back with `ln -s`) is the file itself: it is never deleted or named as a copy to delete, the section is taken out of it through the link, and one from before the first install that holds nothing but the section is left as is with a note; and a folder or link with a backup's name is not taken for a backup. A section you added by hand before the first install is left whole. A `settings.json`, `CLAUDE.md`, hook file or install record that is a symlink to a missing target, or sits in a folder that is (a dotfiles folder moved or not mounted), stops uninstall with a one-line error before anything is written, as it stops install: put the folder back and run it again, since a missing file would lose its undo for good. `settings.json` is backed up before it is rewritten; a `settings.json` the install created and that the undo leaves empty is deleted instead, as long as it is still that file: one that held the Ideal-Umbrella hook entry, a key the install added or replaced with the value it wrote, or every `permissions.deny` tool it added (a record from an install before this was recorded keeps it as `{}`, and so does a file you wrote after deleting the created one, `{}` included). A file the install created that it leaves as `{}` (it held none of those, because you took them out) stays, with a note (naming the backup when the undo rewrote it); delete it if you do not want it. The check looks only at what the file holds, so it cannot tell a file you wrote that holds an installer value (such as `{"autoCompactWindow": 250000}`, written after you deleted the created one) from the installer's file: that file counts as created, and is deleted when the undo leaves it empty. One that is missing at uninstall time is left for a later run, with a note: the record keeps its part, so running the uninstaller again once the file is back finishes the undo. A `settings.json` the install created that is gone is the exception: its part of the record goes instead (with a value a `--force` install replaced in it, which went with the file), and a file you make later is not undone against it. An install that finds the created `settings.json` gone starts that part of the record afresh, and a file it writes is marked as created. One that finds it holding none of those (one you wrote, or the created one you took them out of) does not mark it as created, nor count your `permissions.deny` tools as the installer's, but keeps the keys and values the install wrote, which uninstall compares by value, so a value from before a `--force` install is still put back; the `permissions.deny` tools the install added to such a file stay, since they can no longer be told from yours. An install run while a `settings.json` the install did not create is away writes a new one, with a note, without marking it as created and keeping the values from before the first install recorded for the uninstall once your file is back. A read-only `settings.json`, `CLAUDE.md` or install record that the run would change stops it before the first write; one it leaves as is may stay read-only. An uninstall stopped by a failed write or delete (a full disk) is finished by running it again, also for an install from before the record existed (`settings.json` is written after the `CLAUDE.md` step and the hook file is deleted last, so a rerun still finds the install); a backup of the installer's, the hook or the log that is read-only (set by an earlier version, by you or by a sync tool) is deleted, its read-only bit cleared first only where the delete is refused (Windows), so a log another user owns (left by `sudo claude`) is deleted on Linux and macOS without a change of mode; a delete that is still refused (often because the folder is not writable) is the error shown, not the failed change of mode. Afterwards the record stays as a marker, so running the uninstaller again changes nothing and says "Nothing to undo." (unless `settings.json` was missing at that run, as above), plus a note for anything it leaves as is (a value you changed, a section it did not write). A record field of the wrong type (hand-edited) stops the installer and the uninstaller with a one-line error before anything is written. Installs made before the record existed: the two keys are removed only if they still hold the template values and the Ideal-Umbrella hook is installed, `CLAUDE.md` is backed up before the section (or the whole file, from a whole-file install) is removed, the hook is removed, and `permissions.deny` is left for you; a `CLAUDE.md` with no section that is not the rules is left as is, with a note when an install is found.

By hand: delete the three keys (`autoCompactWindow`, `skillListingBudgetFraction`, `bashOutputMaxChars`), remove the Ideal-Umbrella `hooks.UserPromptSubmit` entry, remove the six `permissions.deny` tools, remove the lines from `<!-- Ideal-Umbrella rules: begin -->` to `<!-- Ideal-Umbrella rules: end -->` in `~/.claude/CLAUDE.md`, and delete `~/.claude/ballast/context_check.py`, `~/.claude/ballast/install-record.json` and what the hook wrote while it ran: `~/.claude/ballast/state/` and `~/.claude/ballast/context_check.log`. Backups written by the installer are named `*.bak-YYYYMMDD-HHMMSS`.

Thresholds can be tuned with `IDEAL_UMBRELLA_HANDOFF_AT` (default 150000; each of these takes a whole number in ASCII digits, and any other value is ignored with a warning) and `IDEAL_UMBRELLA_HANDOFF_STEP` (default 25000); `IDEAL_UMBRELLA_BASELINE` (unset by default) is the floor the savings line compares against; `IDEAL_UMBRELLA_TAIL_BYTES` (default 4 MB) sets how much of the transcript end the hook reads, and the floor is looked for within 4 times that from its start. Folder-level `.claude/settings.local.json` files override user settings.

## Re-read guard (opt-in)

`hooks/reread_guard.py` stops Claude from reading a file again when nothing has changed. It hashes the file just before and just after each `Read` and, when the two match, notes that SHA-256 for the session (a file that changed while it was read is not noted); when the same `Read` (same file, same `offset`, `limit` and `pages`, same subagent) comes again, the file still hashes the same and the transcript holds no compaction since, it denies the call once and tells Claude the earlier result is still current. A second identical `Read` goes through, so a result Claude no longer has (cleared tool results, a summary) is never out of reach. A file over 32 MB is never denied. The installer does not add it; to try it, print the hook entries and merge them into `~/.claude/settings.json` by hand:

```bash
python -I hooks/reread_guard.py --print-config
```

`IDEAL_UMBRELLA_REREAD_GUARD=off` turns it off without removing it. State goes to `~/.claude/ballast/state/reread-<session>.json` (or `IDEAL_UMBRELLA_STATE_DIR`), files older than 30 days are deleted, and errors go to `~/.claude/ballast/reread_guard.log` (or `IDEAL_UMBRELLA_REREAD_LOG`); the hook never blocks anything on its own error. Whether it pays off depends on how often your sessions re-read: `python -I scripts/top_waste.py ~/.claude/projects/<project-folder> 60` prints an "unchanged re-reads" line with the count and characters. The idea comes from [Squeez](https://github.com/claudioemmanuel/squeez) (Apache-2.0) and [token-optimizer-mcp](https://github.com/ooples/token-optimizer-mcp) (MIT); no code was copied. It has not been measured on real transcripts yet.

## MCP servers you never call

```bash
python -I scripts/mcp_usage.py ~/.claude/projects/<project-folder> --project /path/to/repo
```

Every MCP server you configure loads its tool list into each session. The script reads `~/.claude.json` (or `CLAUDE_CONFIG_DIR/.claude.json`; `--claude-json` for another file) for user and local servers and each `--project` folder's `.mcp.json` for project servers, counts the `mcp__<server>__` calls in the transcripts, and lists the servers that were never called, with `claude mcp remove <name> --scope <scope>` for each. Servers that were called but are not in those files (a plugin, a claude.ai connector, the app) are listed apart, since the command cannot remove them. The idea comes from [Skills Janitor](https://github.com/khendzel/skills-janitor) (MIT); no code was copied.

## What did not work

- **Invented machine-only language**: Glyphs and emoji cost more tokens than English words; gzip+base64 costs 2.8x prose. Terse English is ~0.5x prose and lossless. Hebrew costs 1.4x-3.3x English for the same content.
- **Keyline note format on an already terse progress file**: -2%.
- **`disableClaudeAiConnectors` setting**: No effect in the Claude desktop app. Use the app UI: Settings -> Claude Code -> turn off "Claude.ai connectors".
- **Disabling unused plugins**: No measurable change so far (the skills list is capped anyway).
- **Gist tokens**: Need the model itself trained. LLMLingua-2 could plug in through a PostToolUse hook (`updatedToolOutput`), but tool results are only 30% of context and file reads must stay exact for Edit; estimated gain ~7%.
- **A hook that trims long shell output** (`hooks/bash_trim.py`): not built. `scripts/top_waste.py` shows the shell results over 12,000 characters (25% of shell characters) are what `bashOutputMaxChars` already cuts; results of 2,000-8,000 characters are 42% of shell characters but are spread over 5,011 results, mostly small outputs where a hook would save little per call and risks hiding the line Claude needs. Revisit if a run of `top_waste.py` shows many 3,000-10,000 character build or test logs.
- **Headroom** (`headroom-ai`, Apache-2.0, a context compression proxy): not added. It needs Python 3.11+ and optional PyTorch or ONNX models, which breaks the stdlib-only rule and the 3.10 support, and it sits as a proxy in front of all model traffic. Its own figure is about 20% fewer tokens for coding agents, from the vendor's scenarios; not measured here.
- **A cheap-model code-writing skill** (the other half of Spotify's shunt): not built. Spotify did not measure what it saves, and Claude still has to read the written code before it trusts it.
- **Sampling temperature for `bulk_read.py`**: Spotify ran its reader at 0.2. Claude Haiku 5.5 rejects a non-default temperature, and API version `2026-10-21` rejects the field on every model, so the script sends none.
- **Visualize tool**: Cannot be denied via `permissions.deny`; the desktop app adds it outside the deny filter. No workaround currently; track upstream or file a feature request with Anthropic.

## Biggest costs still left

- In two long sessions: one large skill load 15% of context characters, 55 reports from other sessions 15%, another skill load 6%, Bash output 15%.
- Fixed load of a new session is **71,396 tokens** (get_usage, Code Browser off, 2026-10-19; `research/measurements.jsonl` line 1), mostly the app's own tools (System tools ~39.6k, MCP tools ~15.0k). A Claude Code update can move it: measure again in a new session and record it with `python -I scripts/ledger.py --fixed-tokens N --cc-version V`, which appends a line and prints the change since the last one.

## Contents

- `config/` - settings snippet (`user-settings.json`, `repo-settings.json`), `CLAUDE.md` rule, learnings template (`learnings.md`), cloud setup script (`cloud-setup.sh`), repo installer (`add_to_repo.py`), user installer and undo (`install.py`, `uninstall.py`), token calibration (`verify-tokens.py`)
- `notes/` - this repo's `learnings.md` (Keyline; what the code cannot tell the next session)
- `.claude/settings.json` - this repo's cloud settings (the hook runs only in cloud sessions)
- `hooks/` - the long-chat hand-off reminder and the savings line (stdlib Python); `hooks/read_guard.py`, the opt-in big-file read guard (see "Big-file reads"); `hooks/reread_guard.py`, the opt-in re-read guard (see [Re-read guard](#re-read-guard-opt-in))
- `keyline/` - Keyline note format: fact checker, lint, PostToolUse hook, tests (`python -I keyline/tests/run_tests.py`, needs `tiktoken`)
- `research/` - the full progress log, the 13-agent panel results, and the resume point for the PR clean-up (`pr-cleanup-progress.md`), and the Trail-Code floor measurement (`trail-code-floor-2026-10-26.md`: +1,900 tokens per fresh session, not adopted)
- `scripts/` - `bulk_read.py` (asks a cheap model about big files; see "Big-file reads") and measurement scripts (token counts, transcript breakdowns). `lint_validate.py` and `plugin_cost.py` take their input folder as an argument (defaults: the folder holding this repo, and the Claude app folder for your OS or `CLAUDE_APP_DIR`). `lint_validate.py` does not follow folder links or enter hidden folders and `node_modules`, and stops at 400 files. `unused_tools.py` counts tool calls in transcripts and flags denied tools that were used; it exits with an error when the folder is missing, holds no transcripts, or holds a transcript or folder it cannot read (`usage_breakdown.py` does the same; `keyline/measure.py` names each file or folder it cannot read). `unused_tools.py` compares `permissions.deny` entries with tool names exactly, so a pattern entry (`mcp__server`, `Tool(pattern)`) always shows 0 calls; the shipped deny list holds plain names only. The transcript scripts count a line whose `uuid` was already read once, so a resumed session that repeats earlier history is not counted twice; `usage_breakdown.py` takes the largest count of each usage field across the streamed lines of one response. `ttl_whatif.py` prices the cache part of the bill with the real TTL and with a 5-minute TTL and lists cache busts; `top_waste.py` ranks tool results by tool, buckets shell result sizes, lists repeated shell commands and counts unchanged re-reads (the same `Read` arguments returning the same result with no compaction between); `skill_bill.py` gives each skill's always-on listing cost and per-use cost (tiktoken proxy) flags a `model` override and a user-only skill (`disable-model-invocation: true`, no always-on cost; per the skills docs its description stays out of context); all three read transcripts or skill folders and change nothing. `scripts/mcp_usage.py` lists the MCP servers in your Claude Code config and each folder's project config with how often transcripts called each one, and names the ones never called with the `claude mcp remove` command for each; it reads and changes nothing. `ledger.py` appends a measurement to `research/measurements.jsonl` (run by hand; nothing runs it for you).
- `CONTRIBUTING.md`, `CLAUDE.md` and `.github/PULL_REQUEST_TEMPLATE.md` - the rules every change follows, the short working rules a coding agent loads here, and the PR checklist
- `tests/` - pytest coverage for the hook, installers, cost model and calibration path

## Measured numbers

The cost split comes from the three largest transcripts of one project folder under `~/.claude/projects/` on 2026-10-23:

```bash
python -I scripts/usage_breakdown.py ~/.claude/projects/<project-folder> 3
```

It reports 2,226 API responses, `cache_creation_5m_input_tokens: 0`, `cache_creation_1h_input_tokens: 8,674,673`, and the 43/37/20 split. The old script printed 50/27/23 because it priced all 8.67M 1-hour writes at $5/MTok instead of $8/MTok.

Cache TTL and shell output, on 2026-11-03 on one Windows machine: `ttl_whatif.py` on the 60 largest sessions of two project folders (60 and 17 sessions, 25,000 API responses), `top_waste.py` on three project folders (71.9M tool-result characters):

```bash
python -I scripts/ttl_whatif.py ~/.claude/projects/<project-folder> 60
python -I scripts/top_waste.py ~/.claude/projects/<project-folder> 60
```

- Pricing every cache write at the 5-minute rate and rewriting the prefix after any gap over 5 minutes would have cost 16% and 19% more cache dollars at list price than the 1-hour writes actually used. 94% and 96% of responses (one figure per folder) followed a gap under 5 minutes; the rest cost the difference. The what-if prices a read after a gap over 5 minutes as a rewrite; on an API key that already runs on 5 minutes the real bill had those rewrites, so read the figure as the cost of moving from 1 hour to 5 minutes. Plan limits are not dollars, so this is a direction, not a bill.
- Bash and PowerShell results are 66% of tool-result characters, Read 30%. Shell results of 8,000-12,000 characters are 16% of shell result characters, 12,000-30,000 are 25%, none exceed 30,000 (the output is already capped there).

Cache TTL is left alone: `promptCacheTtl` (`"5m"` or `"1h"`, Claude Code 2.1.242+, or `CLAUDE_CODE_PROMPT_CACHE_TTL`) is not set by `config/user-settings.json`. On a subscription within its included usage the main conversation already gets 1 hour; API-key and cloud users default to 5 minutes, and the numbers above come from sessions that ran on 1 hour and show what 5 minutes would have cost there. `ttl_whatif.py` cannot price moving a 5-minute stream to 1 hour (it shows +0% for one), so on an API key judge from your own gap table: many gaps of 5-60 minutes mean 1-hour writes (2x input instead of 1.25x) likely pay off. Then set `"promptCacheTtl": "1h"` yourself; that is an opt-in, not part of the install.

To check that a change helps, measure with and without it instead of trusting the savings line: record the fixed load of a session without the setup with `python -I scripts/ledger.py --fixed-tokens N --tag holdout`, a session with it with `--tag treated`, and the next run prints the change against the line before. `/usage` also shows a "Prompt cache" line for the main conversation (Claude Code 2.1.251+). The `saved ... vs baseline` figure in the hook's line is an estimate against a baseline you set by hand in `IDEAL_UMBRELLA_BASELINE`, not a measurement.

Token counts use tiktoken `o200k_base` / `cl100k_base` as a proxy; **Claude's tokenizer is not public**, so treat token and percentage counts as directional. See `config/verify-tokens.py` to calibrate against Anthropic's `count_tokens` endpoint.

## Calibrating token counts

```bash
export ANTHROPIC_API_KEY=sk-ant-...
python -I config/verify-tokens.py --model <current-model-id>
```

`--model` (or `ANTHROPIC_MODEL`) is required because `count_tokens` is model-specific and model ids change. With no files, the script uses the keyline test fixtures. It prints the ratio between each tiktoken proxy and Claude's count so you can convert proxy counts to estimates.

## Keyline (machine notes)

`keyline/` provides a terse `key: item; item` note format with:

- **Fact checker** (`keyline_check.py`): verifies that dates, numbers, identifiers, proper nouns, hedges and negations survive a rendering (Hebrew, prose, etc.). A source with no extractable invariant and no hedge is `INCONCLUSIVE`, not `PASS`.
- **Style linter** (`keyline_lint.py`): flags markdown furniture and *invented* abbreviations; real tech terms are allowed via `keyline-allow.txt`.
- **Token measure** (`measure.py`): o200k_base/cl100k_base counts.
- **PostToolUse hook** (`keyline_hook.py`): runs lint + check on write/edit in `notes/` or `plans/` of the project (a file outside the project is ignored); `--print-config` generates a ready-to-paste hook entry.

Run tests: `python -I keyline/tests/run_tests.py` (needs `tiktoken`: `python -m pip install -r keyline/requirements.txt`). The suite has 36 checks on Windows and 35 elsewhere (one path check is Windows only); see `keyline/README.md` for details and honest limits.

## Tests

```bash
python -m pip install -r keyline/requirements.txt -r requirements-dev.txt
python -m pyflakes $(git ls-files '*.py')
python -m pytest -q
python -I keyline/tests/run_tests.py
for f in $(git ls-files '*.json'); do python -m json.tool "$f" > /dev/null; echo "ok $f"; done
```

The pytest suite covers the cost model, the installers and uninstaller, the hand-off hook and its savings line, the learnings template, the calibration fixture path, and the docs that repeat a source file (`tests/test_docs_match_source.py`: the cloud setup script against `config/CLAUDE.md`, the README settings table against `config/user-settings.json`, the "Contents" paths, and these commands against CI). GitHub Actions (`.github/workflows/ci.yml`) runs every command above for every pull request and push to `main` (with read-only token permissions, actions pinned by commit, and tiktoken's o200k_base download cached), on Ubuntu with Python 3.10, 3.12, 3.13 and 3.14 and on Windows with 3.12. Run them before opening a pull request; `CONTRIBUTING.md` has the rest of the checklist.

## Research

`research/panel-results.md` - 13-agent panel (tokenizer, information, systems, linguist, skeptic, wildcard) stress-tested 24 ideas; 10 survived with measured token savings. `research/progress-log.md` - full progress log.
