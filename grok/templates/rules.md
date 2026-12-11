Use focused searches and bounded output; redirect large build/test logs to files and inspect the relevant sections. Preserve exact source text when editing.
Load skills and references on demand. Keep task instructions concise; put detailed reference material in separate files, not in AGENTS.md or rules files, which Grok Build loads in full every session.
After meaningful work, maintain one concise checkpoint with the objective, decisions, changed files, checks, open issues and next action. Replace stale state rather than appending a diary.
When delegating to subagents is authorized, request a short result plus artifact paths. Do not repeat large reports in the parent session.
Avoid re-reading unchanged files and repeating successful checks unless new evidence requires it. Investigate repeated failures before another identical retry.
Preserve useful conversation history and prompt-cache reuse: append rather than rewrite. Do not restart, compact, change models, lower reasoning effort, or remove tools solely to reduce token counts. Measure task quality and total usage together.
