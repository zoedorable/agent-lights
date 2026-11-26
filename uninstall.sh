#!/usr/bin/env bash
# Agent light uninstaller (README.md): reverses install.sh.
#   ./uninstall.sh [--claude-dir DIR ...] [--purge]
# Removes the five hooks from each <claude-dir>/settings.json (a backup first), then unloads and removes the
# LaunchAgent and ends the sessions herdr.py was showing. Without --claude-dir: the config dirs install.sh recorded,
# else $CLAUDE_CONFIG_DIR, else ~/.claude. An error in one config dir does not stop the others; the errors are summed
# up at the end (exit 1).
# The state dir (config, hook.sh and herdr.py copies, app, sessions, logs) stays unless --purge, which deletes this
# tool's files in it and then the dir when nothing else is left. It refuses a dir install.sh did not mark, and keeps
# everything while a settings.json still points at the hook.
#   --settings-only   only the settings step (one Claude config dir out, the rest stays)
#   --no-app          leave the LaunchAgent alone, as on Linux (tests)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="${AGENT_LIGHT_DIR:-$HOME/.local/state/agent-light}"
LABEL=io.github.agent-light
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
MARKER=.agent-light
LIST="$DIR/claude-dirs"

claude_dirs=() purge=0 settings_only=0 no_app=0
while [ $# -gt 0 ]; do
  case "$1" in
    --claude-dir) [ $# -ge 2 ] || { echo "--claude-dir needs a directory" >&2; exit 2; }
                  claude_dirs+=("${2/#\~/$HOME}"); shift 2 ;;
    --purge) purge=1; shift ;;
    --settings-only) settings_only=1; shift ;;
    --no-app) no_app=1; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [ ${#claude_dirs[@]} -eq 0 ] && [ -s "$LIST" ]; then
  while IFS= read -r d || [ -n "$d" ]; do
    if [ -n "$d" ]; then claude_dirs+=("$d"); fi
  done <"$LIST"
fi
[ ${#claude_dirs[@]} -gt 0 ] || claude_dirs=("${CLAUDE_CONFIG_DIR:-$HOME/.claude}")

# the names this tool creates in the state dir (the same list is in install.sh)
ours() {
  case "$1" in
    "$MARKER"|config|hook.sh|.hook.sh.new|AgentLight|.AgentLight.new|app.log|hook.log|hook.log.tmp.*) return 0 ;;
    claude-dirs|claude-dirs.new|*.json|*.pushed|.*.tmp.*|.DS_Store) return 0 ;;
    herdr.py|.herdr.py.new|herdr.state|herdr.lock|herdr.log|herdr.log.tmp.*) return 0 ;;
  esac
  return 1
}

# a config dir out of install.sh's list
unlist() {
  local abs
  [ -f "$LIST" ] || return 0
  abs=$(cd "$1" 2>/dev/null && pwd) || abs="$1"
  grep -Fxv -- "$abs" "$LIST" >"$LIST.new" || true
  mv -f "$LIST.new" "$LIST"
  if [ ! -s "$LIST" ]; then rm -f "$LIST"; fi
}

# this tool's files in the state dir, then the dir itself when nothing else is in it; never a directory inside it
purge_state_dir() {
  local f name left=""
  case "$DIR" in ""|/|"$HOME"|"$HOME/") echo "refusing to purge $DIR" >&2; return 1 ;; esac
  if [ ! -e "$DIR" ]; then echo "state dir: $DIR not there"; return 0; fi
  if [ ! -f "$DIR/$MARKER" ] || [ -L "$DIR/$MARKER" ]; then
    echo "refusing to purge $DIR: it has no $MARKER, so it is not known to be this tool's state dir" >&2
    return 1
  fi
  for f in "$DIR"/* "$DIR"/.[!.]* "$DIR"/..?*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    name="${f##*/}"
    [ "$name" = "$MARKER" ] && continue
    if ours "$name" && { [ ! -d "$f" ] || [ -L "$f" ]; }; then
      rm -f "$f" || left="$left $name"
    else
      left="$left $name"
    fi
  done
  if [ -n "$left" ]; then
    echo "state dir kept: $DIR, this tool's files deleted; not this tool's, so left there:$left"
    return 0
  fi
  rm -f "$DIR/$MARKER"
  rmdir "$DIR"
  echo "state dir removed: $DIR"
}

failed=""  # one config dir per line
for d in "${claude_dirs[@]}"; do
  if [ ! -e "$d/settings.json" ]; then
    echo "$d/settings.json: not there"
    unlist "$d" || true
  elif python3 "$HERE/merge_settings.py" remove "$DIR/hook.sh" "$d/settings.json"; then
    unlist "$d" || true
  else
    failed="$failed$d"$'\n'
  fi
done

status=0
if [ "$settings_only" = 0 ]; then
  if [ "$no_app" = 0 ] && [ "$(uname -s)" = Darwin ]; then
    if launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null; then echo "menu bar app: unloaded"; fi
    rm -f "$PLIST"
  fi
  # the app ends the remote sessions when it quits; without it (--no-app, or it was not running) herdr.py does here,
  # so no push of theirs is left timed. It calls no herdr for this.
  if [ -f "$DIR/herdr.state" ] && [ -f "$DIR/herdr.py" ] && command -v python3 >/dev/null; then
    AGENT_LIGHT_DIR="$DIR" python3 -I "$DIR/herdr.py" stop || true
  fi
  if [ "$purge" = 0 ]; then
    echo "state dir kept: $DIR (--purge removes it)"
  elif [ -n "$failed" ]; then
    echo "state dir kept: $DIR (the hooks below still point at its hook.sh; fix them and run this again)" >&2
  else
    purge_state_dir || status=1
  fi
fi

if [ -n "$failed" ]; then
  echo "hooks not removed from (see the errors above):" >&2
  printf '%s' "$failed" | sed 's/^/  /' >&2
  status=1
fi
exit "$status"
