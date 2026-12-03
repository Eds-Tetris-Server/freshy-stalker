# CLAUDE.md

The project description and working rules live in AGENTS.md, shared with other coding agents:

@AGENTS.md

## Claude Code notes

- The owner's SSH key and commit signing use a hardware security key that needs a touch, so `git commit`, `git push` and new SSH connections fail when Claude runs them. Stage the changes, then give the owner the command to run with the `!` prefix.
