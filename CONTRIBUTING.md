# Contributing

Small fixes and ideas are welcome. The project is one hook script, one Swift file and one Python reader, and it
should stay that small: a change that needs a build system, a dependency at runtime or a network call of its own
will most likely be declined.

## Before you start

Open an issue first for anything larger than a fix, so nobody builds something that does not fit.

## Setup

```bash
git clone https://github.com/zoedorable/agent-lights
cd agent-lights
uv sync
```

Nothing here touches your real setup until you run `./install.sh`. The tests use a state dir of their own.

## Tests

```bash
uv run pytest -q
shellcheck hook.sh install.sh uninstall.sh
for s in hook.sh install.sh uninstall.sh; do /bin/bash -n "$s"; done
```

The scripts must run with the bash 3.2 that macOS ships, so no associative arrays, no `mapfile`, no `${var,,}`.
The workflow runs the tests with bash 3.2 and with bash 5, on macOS and on Linux (the app tests skip themselves
off macOS).

## What a change needs

- A test that fails without it.
- The README updated where behaviour or a config key changes: the README is the documentation.
- A new config key in the table under "Config", with its default and who reads it.
- Nothing that leaves the machine without the user having configured it. If a change sends anything anywhere, say
  so in "What leaves the machine".

## Pull requests

One change per pull request, with a description of what it does and how you checked it. GitHub Actions are pinned
to a commit; Dependabot proposes the updates.
