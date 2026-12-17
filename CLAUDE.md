# CLAUDE.md

The project description and working rules live in AGENTS.md, shared with other coding agents:

@AGENTS.md

## Claude Code notes

- The owner's SSH key and commit signing use a YubiKey that needs a touch; there's no private key file on disk, only `~/.ssh/id_ed25519_sk_yubikey.pub`, and the session's default agent (gpg-agent) can't use it. Commits and pushes work when the owner gives the path of their running ssh-agent socket (it changes between sessions, under `~/.ssh/agent/`): `export SSH_AUTH_SOCK=<path>` in the same command as `git commit`/`git push`. Without one, stage the changes and give the owner the command to run with the `!` prefix.
- New SSH connections to the server need a touch the owner has to be ready for, so ask them to open a shared connection with `! ssh -fN -o ControlMaster=yes -o ControlPersist=30m -o ControlPath=/tmp/claude-1000/ssh-%C servah` (with `SSH_AUTH_SOCK=<path>` in front if needed), then use `-o ControlPath=/tmp/claude-1000/ssh-%C` and close it with `-O exit` when done. The login shell is zsh, which doesn't word-split unquoted variables, so don't build ssh options in a variable.
- Don't put the server's address, the owner's email or any `.env` value in these files.
