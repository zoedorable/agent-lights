#!/usr/bin/env bash
# Agent light installer (README.md), per Mac and per Claude Code config dir:
#   ./install.sh [--claude-dir DIR ...]
# Builds the menu bar app, copies hook.sh and herdr.py into the state dir (the settings point at that copy, so the
# checkout may move), writes the config once, loads the LaunchAgent, adds the five hooks to each
# <claude-dir>/settings.json. Without --claude-dir: $CLAUDE_CONFIG_DIR, else ~/.claude. Run again to upgrade: the app
# rebuilt, hook.sh and herdr.py replaced, the LaunchAgent reloaded, the config kept as it is.
#   --print           print the settings block instead of changing settings.json files
#   --settings-only   only the settings step (a further Claude config dir on a Mac that has the rest; tests)
#   --no-app          no menu bar app and no LaunchAgent, as on Linux (tests)
#   --print-plist     print the LaunchAgent plist and exit, nothing written
# Linux: no menu bar app and no LaunchAgent; the hook and the push work.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${AGENT_LIGHT_DIR:-$HOME/.local/state/agent-light}"
LABEL=io.github.agent-light
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
MARKER=.agent-light  # marks the state dir as this tool's: hook.sh's cleanup and uninstall.sh --purge need it

claude_dirs=() print=0 settings_only=0 no_app=0 print_plist=0
while [ $# -gt 0 ]; do
  case "$1" in
    --claude-dir) [ $# -ge 2 ] || { echo "--claude-dir needs a directory" >&2; exit 2; }
                  claude_dirs+=("${2/#\~/$HOME}"); shift 2 ;;
    --print) print=1; shift ;;
    --settings-only) settings_only=1; shift ;;
    --no-app) no_app=1; shift ;;
    --print-plist) print_plist=1; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ ${#claude_dirs[@]} -gt 0 ] || claude_dirs=("${CLAUDE_CONFIG_DIR:-$HOME/.claude}")
mac=0
if [ "$(uname -s)" = Darwin ] && [ "$no_app" = 0 ]; then mac=1; fi

# the config a new install gets; an existing one is never overwritten. No push command: nothing leaves the machine
# until the user sets one.
default_config() {
  cat <<'EOF'
# Agent light config (README.md). KEY=value per line, read by hook.sh and the app, never sourced; the first line of
# a key counts, the environment wins over this file.
# Placeholders: {key} cc-<short hostname>-<session> (AGENT_LIGHT_KEY replaces cc-<short hostname>), {title}
# "Needs input" or "Finished", {label} the session's folder name reduced to A-Z a-z 0-9 . _ - , {priority} 1
# (waiting) or 0 (done). An empty AGENT_LIGHT_PUSH_CMD means no push; a delay of 0 turns one kind off (seconds
# after the session turned waiting or done; AGENT_LIGHT_PUSH_AFTER sets both kinds where their own key is not set).
# AGENT_LIGHT_PUSH_AFTER_WAITING=300
# AGENT_LIGHT_PUSH_AFTER_DONE=600
# AGENT_LIGHT_KEY=cc-mymac
#
# Push examples: uncomment one (it then comes before the empty line below, and the first line counts).
# A notification on this Mac, nothing leaves it (macOS has no way to take it back, so no clear command):
# AGENT_LIGHT_PUSH_CMD=osascript -e 'display notification "{label}" with title "Claude Code" subtitle "{title}"'
# A command on another machine over ssh; `notify` stands for whatever sends the push there. {label}, {title} and
# {key} leave this Mac, and {key} holds the short hostname unless AGENT_LIGHT_KEY is set:
# AGENT_LIGHT_PUSH_CMD=ssh -o BatchMode=yes -o ConnectTimeout=5 myhost "notify send --key {key} --priority {priority} --title '{title}' --text '{label}'"
# AGENT_LIGHT_CLEAR_CMD=ssh -o BatchMode=yes -o ConnectTimeout=5 myhost "notify clear --key {key}"
#
# Sessions on saved herdr machines (README.md, "Sessions on other machines"): off unless set to remote; the app reads
# AGENT_LIGHT_HERDR and the interval at its start. A list of machines (labels or ids, comma-separated) limits it.
# AGENT_LIGHT_HERDR=remote
# AGENT_LIGHT_HERDR_INTERVAL=5
# AGENT_LIGHT_HERDR_MACHINES=box
AGENT_LIGHT_PUSH_CMD=
AGENT_LIGHT_CLEAR_CMD=
EOF
}

# the LaunchAgent, written by plistlib so that no character in the state dir's path can break the XML
launch_agent_plist() {
  python3 - "$LABEL" "$DIR" <<'EOF'
import plistlib
import sys

label, state = sys.argv[1], sys.argv[2]
sys.stdout.buffer.write(plistlib.dumps({
    "Label": label,
    "ProgramArguments": [state + "/AgentLight"],
    "EnvironmentVariables": {"AGENT_LIGHT_DIR": state},
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},  # only after a crash: Quit in the menu stays quit until the next login
    "ProcessType": "Interactive",
    "StandardErrorPath": state + "/app.log",
}, sort_keys=False))
EOF
}

# the names this tool creates in the state dir (the same list is in uninstall.sh)
ours() {
  case "$1" in
    "$MARKER"|config|hook.sh|.hook.sh.new|AgentLight|.AgentLight.new|app.log|hook.log|hook.log.tmp.*) return 0 ;;
    claude-dirs|claude-dirs.new|*.json|*.pushed|.*.tmp.*|.DS_Store) return 0 ;;
    herdr.py|.herdr.py.new|herdr.state|herdr.lock|herdr.log|herdr.log.tmp.*) return 0 ;;
  esac
  return 1
}

marked() { [ -f "$DIR/$MARKER" ] && [ ! -L "$DIR/$MARKER" ]; }

# the state dir: created and marked; an existing one without the marker is taken over only when everything in it
# has one of this tool's names (an install from before the marker), otherwise the install stops
state_dir() {
  local f name
  case "$DIR" in
    ""|/|"$HOME"|"$HOME/") echo "refusing to use $DIR as the state dir (set AGENT_LIGHT_DIR)" >&2; exit 1 ;;
  esac
  if [ -e "$DIR" ] && ! marked; then
    [ -d "$DIR" ] || { echo "$DIR is not a directory: refusing to use it (set AGENT_LIGHT_DIR)" >&2; exit 1; }
    for f in "$DIR"/* "$DIR"/.[!.]* "$DIR"/..?*; do
      [ -e "$f" ] || [ -L "$f" ] || continue
      name="${f##*/}"
      if ! ours "$name" || { [ -d "$f" ] && [ ! -L "$f" ]; }; then
        echo "$DIR holds $name, which is not this tool's: refusing to use it as the state dir (set AGENT_LIGHT_DIR)" >&2
        exit 1
      fi
    done
  fi
  mkdir -p "$DIR"
  chmod 700 "$DIR"
  marked || printf '%s\n' "agent-light state dir (uninstall.sh --purge deletes this tool's files here)" \
    >"$DIR/$MARKER"
}

# a config dir the hooks went into, recorded in the state dir for uninstall.sh
record() {
  local abs
  marked || return 0
  abs=$(cd "$1" && pwd) || return 0
  touch "$DIR/claude-dirs"
  grep -Fxq -- "$abs" "$DIR/claude-dirs" || printf '%s\n' "$abs" >>"$DIR/claude-dirs"
}

command -v python3 >/dev/null || { echo "python3 not found (needed for the settings merge)" >&2; exit 1; }
if [ "$print_plist" = 1 ]; then launch_agent_plist; exit 0; fi
if [ "$mac" = 1 ] && [ "$settings_only" = 0 ] && ! command -v swiftc >/dev/null; then
  echo "swiftc not found: install the Command Line Tools with  xcode-select --install  and run this again" >&2
  exit 1
fi

if [ "$settings_only" = 0 ]; then
  state_dir
  cp "$HERE/hook.sh" "$DIR/.hook.sh.new" && chmod 755 "$DIR/.hook.sh.new" && mv -f "$DIR/.hook.sh.new" "$DIR/hook.sh"
  echo "hook: $DIR/hook.sh"
  # the herdr reader: inert unless AGENT_LIGHT_HERDR=remote (the app runs it then)
  cp "$HERE/herdr.py" "$DIR/.herdr.py.new" && chmod 755 "$DIR/.herdr.py.new" &&
    mv -f "$DIR/.herdr.py.new" "$DIR/herdr.py"
  echo "herdr reader: $DIR/herdr.py (used only with AGENT_LIGHT_HERDR=remote)"

  if [ ! -e "$DIR/config" ]; then
    (umask 077; default_config >"$DIR/config")
    echo "config: $DIR/config written (no push command set)"
  else
    echo "config: $DIR/config kept"
  fi

  if [ "$mac" = 1 ]; then
    echo "building the menu bar app (swiftc -O, about a minute the first time)"
    swiftc -O -o "$DIR/.AgentLight.new" "$HERE/AgentLight.swift"
    mv -f "$DIR/.AgentLight.new" "$DIR/AgentLight"
    domain="gui/$(id -u)"
    mkdir -p "$(dirname "$PLIST")"
    launch_agent_plist >"$PLIST.new"
    mv -f "$PLIST.new" "$PLIST"
    launchctl bootout "$domain/$LABEL" 2>/dev/null || true
    # bootout finishes asynchronously; a bootstrap right after it can fail with error 5
    for _ in 1 2 3 4 5; do
      launchctl bootstrap "$domain" "$PLIST" 2>/dev/null && break
      sleep 1
    done
    if launchctl print "$domain/$LABEL" >/dev/null 2>&1; then
      echo "menu bar app: loaded ($PLIST)"
    else
      echo "menu bar app: not loaded, try  launchctl bootstrap $domain $PLIST" >&2
    fi
  else
    echo "no menu bar app, no LaunchAgent (not macOS, or --no-app); the hook is installed"
  fi
fi

if [ "$print" = 1 ]; then
  python3 "$HERE/merge_settings.py" print "$DIR/hook.sh"
  echo "paste the block into each settings.json (merge with hooks already there)" >&2
else
  for d in "${claude_dirs[@]}"; do
    python3 "$HERE/merge_settings.py" add "$DIR/hook.sh" "$d/settings.json"
    record "$d"
  done
  echo "new Claude Code sessions load the hooks; running ones after /hooks or a restart"
fi
