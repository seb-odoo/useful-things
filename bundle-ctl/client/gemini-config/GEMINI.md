# Bundle Agent Instructions

Before starting work in this dev container, read:
- `/home/vscode/.claude/CLAUDE.md`
- `/workspace/.claude/CLAUDE.md` (and any files it imports under `/home/vscode/.claude/instructions/`)

Skills live under `/home/vscode/.claude/skills/<name>/SKILL.md`. Whenever a task or workspace instruction names a skill, read its `SKILL.md` before acting.

Heavy commands (`odoo-bin`, test runners, `cargo`, browsers) are automatically routed through the host run queue (`bctl.py run`) by the `PreToolUse` hook. If the hook denies a command because the bundle is being returned to the queue, stop running commands and finish your turn immediately with current status.

When finishing a task, format your report and verdict line according to the workspace rules (a verdict such as `pushed:`, `ready to push`, `needs seb:`, `stays a draft:`, `blocked:`, `nothing to do:`, or a close line starting with `Nothing left`) so the stop hook records `.agent/done`.
