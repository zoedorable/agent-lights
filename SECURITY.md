# Security

agent-lights runs on your own Mac: a hook script that Claude Code calls, a menu bar app, and an optional reader
for herdr. By default nothing leaves the machine: the hook and the app read and write files in the state dir and
open no network connection. Two settings change that, and the README's "What leaves the machine" says exactly
how: `AGENT_LIGHT_HERDR=remote` lets herdr ask your saved machines for their agent lists over SSH, and
`AGENT_LIGHT_PUSH_CMD` runs the command you configured.

## Supported versions

The `main` branch. There are no maintained older versions.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use "Report a vulnerability" on this repository's
Security tab (GitHub's private vulnerability reporting), with:

- what you did, and what happened that should not have,
- the macOS and Claude Code versions,
- the keys you set in `~/.local/state/agent-light/config`, without their values where a value is a secret.

A fix lands on `main`, and the advisory is published with it.

## What counts

- The hook or the installer running something the user did not configure, or writing outside its state dir, the
  LaunchAgent file and the Claude Code `settings.json` it says it merges.
- A session name, path or prompt reaching a place the README does not name.
- The installer or the uninstaller damaging `settings.json`.

A push command that you configured yourself doing what you told it to is not a vulnerability. Neither is a
repository you opened setting `AGENT_LIGHT_PUSH_CMD` through its own `.claude/settings.json`: that is the trust a
project's hooks already have, as the README says.
