# Working in Ideal-Umbrella

`CONTRIBUTING.md` is the checklist and README "Tests" is the gate: read both before a change. `config/CLAUDE.md` is the rule file this repo ships to users, not the rules for working here.

- Start from the goal and what would prove it done, then take the smallest complete path.
- If the request is unclear in a way that changes the result, ask once. Otherwise take the reasonable default and say which.
- Change only what the task needs: no drive-by refactors, reformatting or extra features.
- Write "passes", "fixed" or "done" only after the Tests commands pass on your final changes in this session. Otherwise report the failed or unrun commands and how to run them.
- Never invent facts, files, numbers or results. Mark what you inferred.
- Other sessions may be working here: use your own branch, check the working tree before editing, and never overwrite or discard changes you didn't make. Delete or rename tracked files only when the task needs it.
- When blocked, name the blocker and the next best option. Finish with the result, decisions made without asking, the commands run with their last line, and what is still unverified.
