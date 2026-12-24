# agent-lights

A small light on macOS for your Claude Code sessions: a strip of dots just under the menu bar, one block per
session, that shows which session is working, which has finished and which is waiting for you. It is driven by
Claude Code hooks and a menu bar app built from one Swift file. Optionally it runs a command of your choice when a
session has waited for you too long, for example a notification.

<!-- screenshot -->

## What it shows

Under the menu bar: a dark pill, centred on every display, its top 4 points under the menu bar (under the notch on
displays that have one). Each live session gets a block of 8 small dots. At most 6 blocks, then a grey `+N`. With
no session to show, nothing is drawn. The pill takes no clicks (they go to whatever is under it), never takes focus,
and is shown on every space and over full-screen apps.

| dots | state | meaning |
|---|---|---|
| red, a soft double blink every 4 s | waiting | blocked on a permission prompt or a question |
| green, steady | done | the turn finished: your turn |
| cyan, a comet running through them | working | the session is working (a single dot breathes instead) |
| dim grey | | in the menu bar only: no session to show |

Order: red first, then green, then cyan; oldest first within a state. A finished session older than
`AGENT_LIGHT_DONE_FADE` (3600 s) is no longer drawn.

The menu bar item is one dot: red while any session waits, else cyan while any works, green when every shown
session is done, dim grey when there is none. Its menu has one line per session in the same order, with the folder
name, the state in words and how long, for example `my-project: needs input, 6 min`. A session on another machine
(see [Sessions on other machines](#sessions-on-other-machines-herdr)) has the machine's name in front:
`box: my-project: needs input, 6 min`. Two sessions whose names are still the same get the first 4 characters of the
session id: `my-project (4f1a)`. Then Quit. The app itself makes no sounds and sends no notifications.

Sessions you start as one [group](#groups) share one block and one menu line. A session whose Claude Code process is
gone, killed or crashed, is no longer drawn (see [Sessions that died](#sessions-that-died)).

With `AGENT_LIGHT_BAR=strip` the menu bar item is a strip of 8 dots shared out among the sessions instead (one
session has all 8, three have 3, 3 and 2), at most 8 sessions, then `+N`.

## Groups

When one job runs in many sessions, for example a script that starts several at once, they can be one light instead
of a row of blocks and a `+N`. Give them the same `AGENT_LIGHT_GROUP` in their environment:

```
AGENT_LIGHT_GROUP=nightly-build claude
```

The group is one block, under the menu bar and in the menu bar's strip, and `+N` counts it as one:

| the group's block | when |
|---|---|
| red | any of its sessions waits |
| cyan | none waits, any works |
| green | all have finished |
| gone | `AGENT_LIGHT_DONE_FADE` (an hour) after the last one finished |

The menu has one line for the group with its counts, and under it a line for each of its sessions that waits, so you
see which one it is:

```
nightly-build: 1 needs input, 6 working, 8 finished
    my-project: needs input, 6 min
```

The name is reduced as `{label}` is (see [The push](#the-push)): `[A-Za-z0-9._-]`, at most 40 characters. Names that
are the same after that are one group, and a name of which nothing is left (one in Japanese, for example) is no
group. A session's group is written with its next change of state. What a session starts inherits its environment, so a
`claude` started from a session of the group is in the group too. The variable counts only in a session's environment,
never in the config file, where it would put every session into one group. Pushes stay per session, and sessions
[on other machines](#sessions-on-other-machines-herdr) are never in a group.

## Sessions that died

Claude Code sends `SessionEnd` when a session ends, but not when its process is killed or crashes. So the hook keeps
the pid and the start time of the session's process in its file: the first process above the hook that is no shell.
The app does not draw a session whose process is gone, or whose pid belongs to another process by now. The next hook
call of any session removes its file and takes back its push, and a push still timed for it is not sent. A session
open in two processes belongs to the one that reported last.

A file without a pid stays until it is 24 hours old: one written by an older version of the hook, one of a session on
another machine, or one where no such process was found or the system did not answer within a second.

## Requirements

- macOS, for the menu bar app. On Linux only the hook and the optional push command work.
- The Command Line Tools for `swiftc` (`xcode-select --install`), or Xcode.
- bash 3.2 or later (the stock `/bin/bash` is enough), python3 (the one of the Command Line Tools is enough).
- Claude Code with hooks.
- Only for [sessions on other machines](#sessions-on-other-machines-herdr), which are off by default: herdr on this
  Mac with those machines saved. Written against herdr 0.9.5.

Verified with macOS 27.2, Swift 6.4, bash 3.2.57 and Claude Code 2.1.323. Older versions are untested.

## Install

From a checkout of this repository:

```
./install.sh
```

This installs into `$CLAUDE_CONFIG_DIR` when it is set, else into `~/.claude`. Give one `--claude-dir` per Claude
Code config dir that should drive the light:

```
./install.sh --claude-dir ~/.claude --claude-dir ~/another-claude-config
```

New Claude Code sessions load the hooks; running ones after `/hooks` or a restart. To upgrade, pull and run the same
line again: the app is rebuilt, the hook copy replaced, the LaunchAgent reloaded, the config kept as it is.

Options: `--settings-only` adds the hooks to a further config dir and does nothing else; `--print` prints the hooks
block for you to merge by hand instead of changing any `settings.json`; `--print-plist` prints the LaunchAgent and
exits; `--no-app` skips the app and the LaunchAgent (as on Linux).

## What the installer changes

Nothing outside your home directory (unless `AGENT_LIGHT_DIR` or a `--claude-dir` points elsewhere), and nothing
needs sudo.

1. The state dir `~/.local/state/agent-light/` (another one with `AGENT_LIGHT_DIR` set for `install.sh`), mode 700.
   It is marked as this tool's by a file `.agent-light`. An existing dir without that file is used only when
   everything in it has one of this tool's file names; otherwise the installer stops. In it:
   - `hook.sh`, a copy (the settings point at the copy, so the checkout may move or go)
   - `herdr.py`, a copy, used only when you switch on [sessions on other machines](#sessions-on-other-machines-herdr)
   - `config`, written once and never overwritten
   - `AgentLight`, the app
   - `claude-dirs`, the config dirs the hooks were added to (for `uninstall.sh`)
   - later: one `<session>.json` per session, `<session>.pushed` while a push is out, `hook.log`, `app.log`; with
     herdr switched on also `herdr.state`, `herdr.lock` and `herdr.log`
2. In each `settings.json`, five hooks appended to whatever hooks are there (an entry already there is not added
   twice). The command is the absolute path of the copy in the state dir (shown here with `~`):

   | event | matcher | command |
   |---|---|---|
   | `UserPromptSubmit` | | `~/.local/state/agent-light/hook.sh working` |
   | `PostToolUse` | | `~/.local/state/agent-light/hook.sh working` |
   | `Notification` | `permission_prompt\|elicitation_dialog` | `~/.local/state/agent-light/hook.sh waiting` |
   | `Stop` | | `~/.local/state/agent-light/hook.sh done` |
   | `SessionEnd` | | `~/.local/state/agent-light/hook.sh end` |

3. Before a `settings.json` changes, a copy `settings.json.agent-light-<YYYYmmdd-HHMMSS>.bak` beside it (`-1`, `-2`
   and so on when that name is taken; an existing file is never overwritten). A symlinked `settings.json` is written
   through the link, and the backup sits beside its target.
4. The LaunchAgent `~/Library/LaunchAgents/io.github.agent-light.plist`, loaded into your GUI session. It starts the
   app at login and restarts it only after a crash, so Quit in the menu stays quit until the next login. macOS shows
   a "Background Items Added" notice the first time, and lists the item under Login Items in System Settings.

## Uninstall

```
./uninstall.sh            # the config dirs install.sh recorded
./uninstall.sh --purge    # and the state dir
```

It removes the five hooks from each `settings.json` (a backup first), then unloads and removes the LaunchAgent and
ends the sessions of other machines the light was showing (their pushes taken back; herdr is not asked for this).
Without `--claude-dir` it uses the config dirs `install.sh` recorded, else `$CLAUDE_CONFIG_DIR`, else `~/.claude`.
An error in one config dir does not stop the others; the failed ones are listed at the end and the exit code is 1.

The state dir stays unless `--purge`. `--purge` refuses a dir without the `.agent-light` marker, keeps everything
while any hook could not be removed (so no `settings.json` points at a missing hook), deletes only this tool's own
file names, never a directory inside it, and removes the dir itself only when nothing else is left in it. Other
options: `--settings-only` takes one config dir out and leaves the rest; `--no-app` leaves the LaunchAgent alone.

## Config

`~/.local/state/agent-light/config`, one `KEY=value` per line. `hook.sh` reads it on each call, `herdr.py` (the
reader in the table) on each run, the app once at its start. It is parsed, never sourced; the first line of a key
counts, and the environment wins over the file. The LaunchAgent passes only `AGENT_LIGHT_DIR`, so for the app's keys
the file is the place. After changing an app key, restart the app:
`launchctl kickstart -k gui/$(id -u)/io.github.agent-light`.

| key | read by | default | meaning |
|---|---|---|---|
| `AGENT_LIGHT_PUSH_CMD` | hook | empty: no push | runs once per session after the delay below |
| `AGENT_LIGHT_CLEAR_CMD` | hook | empty | runs when a session whose push went out changes state or ends |
| `AGENT_LIGHT_PUSH_AFTER_WAITING` | hook | `300` | seconds of unchanged waiting before the push; `0` turns this kind off |
| `AGENT_LIGHT_PUSH_AFTER_DONE` | hook | `600` | seconds of unchanged done before the push; `0` turns this kind off |
| `AGENT_LIGHT_PUSH_AFTER` | hook | unset | the delay for both kinds where their own key is not set |
| `AGENT_LIGHT_KEY` | hook | `cc-<short hostname>` | the machine's part of `{key}` |
| `AGENT_LIGHT_DONE_FADE` | app | `3600` | seconds a finished session stays green |
| `AGENT_LIGHT_EDGE` | app | `top` | `top` the pill under the menu bar, `off` none |
| `AGENT_LIGHT_BAR` | app | `dot` (`strip` with `AGENT_LIGHT_EDGE=off`) | the menu bar item: `dot` or `strip` |
| `AGENT_LIGHT_CAPTURE` | app | `0` | `0` asks macOS to leave the pill out of screen sharing and screenshots, `1` does not ask |
| `AGENT_LIGHT_PILL` | app | `40` | how dark the pill is, in percent: `0` only the dots, `100` solid black |
| `AGENT_LIGHT_SCALE` | app | `110` | the pill's size against the menu bar's dots, in percent (`100` to `300`) |
| `AGENT_LIGHT_HERDR` | app, reader | `off` | `remote` shows the agents of your saved herdr machines, see below |
| `AGENT_LIGHT_HERDR_INTERVAL` | app | `5` | seconds between two reads of herdr (`2` to `3600`) |
| `AGENT_LIGHT_HERDR_MACHINES` | reader | empty: every enabled one | the saved machines to read, labels or ids, comma-separated |
| `AGENT_LIGHT_HERDR_GRACE` | reader | `60` | seconds a machine may not answer before its sessions are no longer shown |
| `AGENT_LIGHT_HERDR_TIMEOUT` | reader | `10` | seconds one herdr call may take before it is stopped (`1` to `300`) |
| `AGENT_LIGHT_HERDR_BIN` | reader | `herdr` on PATH or in the usual places | the herdr program, as a path |

A value other than the ones named is the default. Three variables only work from the environment: `AGENT_LIGHT_DIR`
(the state dir, for `install.sh` and `uninstall.sh`; the installed hook finds its own dir), `AGENT_LIGHT_JSON`
(the hook's parser for its input, `plutil` or `python3`; `plutil` when present) and `AGENT_LIGHT_GROUP` (the
session's [group](#groups)).

### The push

There is no push until you set `AGENT_LIGHT_PUSH_CMD`. There are two kinds, each per session and per stretch of one
state: waiting (after `AGENT_LIGHT_PUSH_AFTER_WAITING`, title `Needs input`, priority `1`) and done (after
`AGENT_LIGHT_PUSH_AFTER_DONE`, title `Finished`, priority `0`). A repeated state (a second notification) keeps its
timer; any change starts a new stretch, and the clear command takes the previous stretch's push back. Each session
pushes and clears under its own key, so two sessions never take back each other's push.

`hook.sh` fills in these placeholders, then runs the line with `/bin/sh -c`:

| placeholder | value |
|---|---|
| `{key}` | `cc-<short hostname>` (or `AGENT_LIGHT_KEY`), `-`, the session id's first 8 characters; lowercase `[a-z0-9-]`, at most 32 characters |
| `{title}` | `Needs input` or `Finished` |
| `{label}` | the session's folder name reduced to `[A-Za-z0-9._-]`: anything else becomes `-`, a run of `-` one, no leading `-`, at most 40 characters, `session` when nothing is left |
| `{priority}` | `1` for waiting, `0` for done |

The reduction makes the label safe inside the quotes of the local shell and of a remote shell behind ssh, whatever
the folder is called: a folder named `a'; touch pwned; '` arrives as `a-touch-pwned-` and runs nothing.

The default config carries two examples, commented out. Uncomment one where it stands (it then comes before the
empty line, and the first line counts). A notification on this Mac, where nothing leaves the machine:

```
AGENT_LIGHT_PUSH_CMD=osascript -e 'display notification "{label}" with title "Claude Code" subtitle "{title}"'
```

macOS cannot take such a notification back, so it has no clear command. If none appear, look at the notification
settings for Script Editor, which macOS usually names as their sender.

A command on another machine over ssh, where `notify` stands for whatever sends the push there:

```
AGENT_LIGHT_PUSH_CMD=ssh -o BatchMode=yes -o ConnectTimeout=5 myhost "notify send --key {key} --priority {priority} --title '{title}' --text '{label}'"
AGENT_LIGHT_CLEAR_CMD=ssh -o BatchMode=yes -o ConnectTimeout=5 myhost "notify clear --key {key}"
```

`{key}` contains this Mac's short hostname unless `AGENT_LIGHT_KEY` is set; set it if the hostname should not leave
the machine.

## Sessions on other machines (herdr)

Off unless you switch it on. A Claude Code session on another machine does not reach the light by itself: its hooks
would write on that machine. If you drive such sessions from [herdr](https://herdr.dev) on this Mac, with the
machines saved in herdr (`herdr machine add`), herdr here already knows the state of every agent on them, and the
light can read it from there. In the config:

```
AGENT_LIGHT_HERDR=remote
```

then restart the app (`launchctl kickstart -k gui/$(id -u)/io.github.agent-light`). Switching back to `off` takes
effect at the next read, without a restart: the remote sessions are taken out.

**What it reads.** Every `AGENT_LIGHT_HERDR_INTERVAL` seconds (5) the app runs `herdr.py` from the state dir, off
its main thread and one run at a time. It asks herdr on this Mac for the saved machines (`herdr machine list --json`)
and then, side by side, for the agents of every enabled one, or of the ones `AGENT_LIGHT_HERDR_MACHINES` names
(`herdr --machine <id> agent list`). Both only read; herdr uses its own SSH connection to the machine and needs no
herdr window open. Of each agent it uses the pane id, the state, the working folder and two counters herdr keeps.
Every agent herdr lists is shown; its name is not looked at, so `claude`, a Claude Code pane that reports itself under
another name such as `claude-max`, and other agents all count. It is a script the app starts rather than code in the app
or a LaunchAgent of its own: there is no second background item, it stops with the app, a herdr that hangs holds up
only that run (each call is stopped after its timeout, and the app stops a run that takes two minutes), and the
pushes stay the hook's.

**Only remote machines.** herdr's Local machine is not read. A session on this Mac reaches the light through its
hooks, which are the more exact source (herdr reads an agent's state from its screen), and reading both would show
it twice. A saved machine that is in fact this Mac would show its sessions twice as well; leave it out with
`AGENT_LIGHT_HERDR_MACHINES`.

**How a remote agent becomes a session.** `herdr.py` feeds each change into `hook.sh` as the event it stands for,
with a session id made from the machine and the pane: the same across reads, and two sessions for the same pane id on
two machines. So a remote session is a file in the state dir like any other, with one more field, `machine`, and is
drawn, ordered and faded like a local one.

| herdr's state | the light |
|---|---|
| `working` | working |
| `blocked`: a permission prompt or a question | waiting |
| `done`: finished, not yet looked at in herdr | done |
| `idle` | done, once the light has seen this agent at work; an agent that only ever sat idle is not shown |
| `unknown` | not shown |

A pane that closes, or whose agent leaves, ends its session as `SessionEnd` does. In the menu a remote session reads
`box: my-project: needs input, 6 min`: the machine's label in herdr, then the folder name of the agent's working
folder.

**Pushes** work as for a local session, because `hook.sh` runs them: a remote session that waits for
`AGENT_LIGHT_PUSH_AFTER_WAITING` seconds pushes once, and the next change of its state takes the push back. `{label}`
is its folder name, as for a local session (the machine is not in it); `{key}` is this Mac's part and the session's
own 8 characters.

**When a machine does not answer** (herdr missing, the machine unreachable, a call longer than
`AGENT_LIGHT_HERDR_TIMEOUT`, an answer that is not an agent list), its sessions stay as they were until it has not
answered for `AGENT_LIGHT_HERDR_GRACE` seconds (60); then they end, their pushes taken back. An answer that cannot be
read changes nothing. Each new kind of problem is one line in `herdr.log`, and so is the machine answering again.
herdr runs without a terminal and without stdin, and ssh is told never to ask for a passphrase: a machine that needs
you to log in again fails until you have (`herdr machine reconnect <label>` in a terminal), it never asks.

When the app quits, the remote sessions end with it, pushes taken back: the light shows only what it is reading. At
the next start it reads them again, their times counted from then.

**What it cannot know.**
- How long an agent was in its state before the light saw the change: the time counts from the read that saw it, and
  from the app's start for an agent already in that state. A finished agent you had already looked at in herdr
  (`idle`) is not shown after a restart of the app.
- A state shorter than the interval. Two counters catch the main cases: a turn that started and finished between two
  reads still starts a new done stretch (and its push timer), a question answered and asked again a new waiting one.
- What herdr cannot see: it reads the state from the agent's screen, and a question it does not recognise yet shows
  as idle, not blocked.
- A machine renamed in herdr keeps its old name in the menu until its session's state next changes.

## What leaves the machine

Nothing, by default. The hook and the app write and read files in the state dir only, and neither opens a network
connection. With `AGENT_LIGHT_HERDR=remote` the app runs herdr every few seconds, and herdr asks each saved machine
for its agent list over its SSH connection; nothing else is sent.

When you set a push command, it sends what you put in it. Through the placeholders that can be the reduced folder
name, the title, the priority and the key (with the short hostname, see above); never a prompt, a full path or a
file's content. The clear command gets the key. `hook.log` records each push and clear with its kind, key, exit
code and last output line, locally.

The environment wins over the config file, and Claude Code passes the `env` of a project's `.claude/settings.json`
to its hooks. So a repository you open can set `AGENT_LIGHT_PUSH_CMD` for its own sessions. That is the same trust
you already give a project's hooks, which can run any command; check the project settings of repositories you do
not trust.

## Hook events

The light relies on these Claude Code hook events:

| event | the hook's state | why |
|---|---|---|
| `UserPromptSubmit` | working | a prompt was sent |
| `PostToolUse` | working | approving a permission prompt fires no `UserPromptSubmit`, so the first finished tool call turns red back to cyan |
| `Notification`, matcher `permission_prompt\|elicitation_dialog` | waiting | only when Claude Code asks something; the idle notification a minute after a turn is left out, so green stays green |
| `Stop` | done | the turn finished |
| `SessionEnd` | end | the session's file is removed, its push taken back |

Of the hook's input only `session_id` and `cwd` are used (and `agent_light_machine`, which only `herdr.py` sets). The
input arrives on stdin, is copied into a private file in the state dir (mode 600), parsed from there and deleted at
once. Besides it, the hook looks up the pid, start time and name of the processes above it (`ps`; `/proc` on Linux),
for at most a second; without an answer by then nobody counts as gone.
The hook never prints, always exits 0 and returns in well under a second; a push waits in a detached process.

## Troubleshooting

- `~/.local/state/agent-light/hook.log`: hook problems (no session id, a state dir it cannot write) and each push and
  clear. Capped at 64 KB.
- `ls ~/.local/state/agent-light/*.json` shows what the app reads; `~/.local/state/agent-light/AgentLight --selftest`
  prints what it computes from them: the overall state, the menu bar item, the row under the menu bar, the switches
  in effect and the menu lines.
- `launchctl print gui/$(id -u)/io.github.agent-light` shows whether the app runs; its errors go to `app.log`. After
  Quit, `launchctl kickstart gui/$(id -u)/io.github.agent-light` starts it again.
- No push: run the line from the config by hand with the placeholders filled in, then the clear line with the same
  key. Check that the delay keys are not `0`.
- No remote sessions: `herdr.log` in the state dir says why; `herdr --machine <label> agent list` shows what herdr
  reports; the selftest's switches line says `herdr=remote` when the app reads it (after a restart).
- Hooks not firing: `./install.sh --print` shows the block that should be in `settings.json`; `/hooks` in Claude Code
  shows what a session loaded.

## Known limits

- The merge rewrites `settings.json` with an indent of 2. Values and key order are kept, the formatting is not; a
  file that is not plain JSON is left untouched with an error. It takes no lock: run `install.sh` and
  `uninstall.sh` while nothing else is changing the same file.
- The pill asks macOS to be left out of screen sharing and screenshots. Whether that is honoured depends on the macOS
  version and on how the capture is made; do not count on it to keep the pill out of a recording.
- The agent is the first process above the hook that is no shell. A hook run through another program that exits right
  after it (a wrapper of your own that is no shell script) makes the session look dead at once.
- The hook looks for the agent as its first step. An agent killed in the moment before that leaves a file without a pid,
  which stays for 24 hours; on Linux it can get the pid of the process that adopts orphans (such as a user's service
  manager) instead, and then stays as long as that one runs, 24 hours at most.
- A pid means something only on the machine that wrote it: do not share one state dir with a container or another
  machine.
- A session on another machine shows only through herdr ([above](#sessions-on-other-machines-herdr)); otherwise its
  hooks write its state there.
- The app reads its config once, at start.

## Credit

Inspired by SidePulse (sidepulse.io), a hardware status strip.

## Licence

MIT, see `LICENSE`.
