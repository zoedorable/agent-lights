#!/usr/bin/env bash
# Agent light: Claude Code hook (README.md). One argument, the event; the hook's JSON on stdin.
#   working (UserPromptSubmit, PostToolUse)  waiting (Notification)  done (Stop)  end (SessionEnd)
# Writes one JSON file per session into the state dir, which the menu bar app reads. When a push command is set,
# after AGENT_LIGHT_PUSH_AFTER_WAITING (300) seconds of unchanged waiting or AGENT_LIGHT_PUSH_AFTER_DONE (600) of
# unchanged done it runs it once for that session; the clear command takes the push back at the session's next state
# change (the user is back: working; done turning into waiting; the session ends).
# herdr.py feeds the agents of saved herdr machines through here too, as the same events, with `agent_light_machine`
# in the input (written into the session's file as `machine`), so their files, pushes and clears are these.
# AGENT_LIGHT_GROUP in a session's environment is written into its file as `group`: the app draws all sessions of one
# group as one block. The file also keeps the agent's process (`pid`, `started`), so that a session whose process is
# gone without a SessionEnd is no longer drawn, and is removed here.
# Never prints to stdout, always exits 0 (Claude Code waits for hooks and may show their output).
# Bash 3.2 (stock macOS), coreutils, plutil (macOS) or python3 (elsewhere) for the hook JSON.

exec >/dev/null 2>&1
umask 077  # the state dir, the session files, the log and the copy of the input: readable by the user only
input=""   # the private copy of stdin, removed on the way out
look=""    # and what the look at the processes wrote (look_start)
trap '[ -z "$input$look" ] || rm -f ${input:+"$input"} ${look:+"$look"}; exit 0' EXIT

SELF="${BASH_SOURCE[0]}"
# the state dir: AGENT_LIGHT_DIR, else the dir of this copy when install.sh marked it (so a state dir chosen at
# install time needs no variable in Claude Code's environment), else the default
if [ -n "${AGENT_LIGHT_DIR:-}" ]; then DIR="$AGENT_LIGHT_DIR"
elif [ -f "${SELF%/*}/.agent-light" ] && [ ! -L "${SELF%/*}/.agent-light" ]; then DIR="${SELF%/*}"
else DIR="$HOME/.local/state/agent-light"; fi
LOG="$DIR/hook.log"
STALE_MIN=1440   # state files and markers older than 24 h are removed
MARKER="$DIR/.agent-light"  # written by install.sh; only a dir that has it is ever cleaned up

log() {
  # capped at 64 KB: past that, keep the last 200 lines
  local size
  size=$(wc -c <"$LOG" 2>/dev/null | tr -d ' ')
  if [ "${size:-0}" -gt 65536 ]; then
    tail -n 200 "$LOG" >"$LOG.tmp.$$" && mv -f "$LOG.tmp.$$" "$LOG"
  fi
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

# KEY=value lines of $DIR/config, parsed, never sourced. The environment wins over the file, also when it sets a key
# to the empty string. The key is always one of this script's own names; anything else gives nothing.
config() {
  local key="$1" line
  case "$key" in ''|[!A-Za-z_]*|*[!A-Za-z0-9_]*) return ;; esac
  if [ -n "${!key+x}" ]; then printf '%s' "${!key}"; return; fi
  [ -r "$DIR/config" ] || return
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in "$key="*) printf '%s' "${line#"$key="}"; return ;; esac
  done <"$DIR/config"
}

# {key}: the machine's part (cc-<short hostname> or AGENT_LIGHT_KEY), -, the session id's first 8 characters;
# lowercase [a-z0-9-], at most 32 characters, the machine's part shortened, never the session's
push_key() {
  local k s
  s=$(printf '%s' "${1:0:8}" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr '_' '-' | LC_ALL=C tr -cd 'a-z0-9-')
  k=$(config AGENT_LIGHT_KEY)
  [ -n "$k" ] || k="cc-$(hostname -s 2>/dev/null || hostname)"
  k=$(printf '%s' "$k" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr ' _.' '---' |
    LC_ALL=C tr -cd 'a-z0-9-' | tr -s '-')
  k="${k#-}"; k="${k:0:$(( 31 - ${#s} ))}"; k="${k%-}"
  printf '%s-%s' "${k:-cc}" "$s"
}

# a name reduced to [A-Za-z0-9._-] (anything else -, a run of - as one, no leading -), at most 40 characters; empty
# when nothing is left
safe_name() {
  local l
  l=$(printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9._-' '-' | tr -s '-')
  while [ "${l#-}" != "$l" ]; do l="${l#-}"; done
  printf '%s' "${l:0:40}"
}

# {label}: the folder name as a safe_name (no leading -, so the receiving command cannot take it for an option),
# `session` when nothing is left. Safe inside the push command's quotes in the local shell and in a remote shell behind
# ssh, whatever the folder is called.
safe_label() {
  local l
  l=$(safe_name "$1")
  printf '%s' "${l:-session}"
}

# seconds before the push for waiting or done: the kind's own key, else AGENT_LIGHT_PUSH_AFTER (both kinds), else
# 300 (waiting) or 600 (done); 0 turns that kind off
push_after() {
  local n kind
  kind=$(printf '%s' "$1" | tr '[:lower:]' '[:upper:]')
  n=$(config "AGENT_LIGHT_PUSH_AFTER_$kind")
  case "$n" in ''|*[!0-9]*) n=$(config AGENT_LIGHT_PUSH_AFTER) ;; esac
  case "$n" in ''|*[!0-9]*) if [ "$1" = waiting ]; then n=300; else n=600; fi ;; esac
  printf '%s' "$n"
}

# runs a configured command for a session with {key}, {title}, {label} and {priority} filled in (the label is
# safe_label's already, the title one of two fixed strings); logs its exit code and last output line, never the text
run_cmd() {
  local name="$1" cmd="$2" sid="$3" kind="${4:-}" label="${5:-session}" key title="" priority=0 out rc
  key=$(push_key "$sid")
  case "$kind" in
    waiting) title="Needs input" priority=1 ;;
    done) title="Finished" priority=0 ;;
  esac
  cmd="${cmd//\{key\}/$key}"; cmd="${cmd//\{title\}/$title}"
  cmd="${cmd//\{label\}/$label}"; cmd="${cmd//\{priority\}/$priority}"
  out=$(/bin/sh -c "$cmd" </dev/null 2>&1); rc=$?
  log "$name${kind:+ $kind} key=$key rc=$rc ${out##*$'\n'}"
  return "$rc"
}

# "state since" of a session file, empty when missing
read_state() {
  local c
  c=$(cat "$1" 2>/dev/null) || return
  [[ $c =~ \"state\":\"([a-z]+)\",\"since\":([0-9]+) ]] && printf '%s %s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
}

# "<pid> TAB <start> TAB <parent> TAB <name>" for each of the given processes that runs (a zombie does not). The start
# time is only ever compared as text: on macOS the one of ps, in UTC and the C locale (the app builds the same text),
# on Linux the clock ticks since boot, which no change of the clock moves.
procs() {
  local p line exe out IFS=$' \t\n'
  if [ -r "/proc/$$/stat" ]; then
    for p in "$@"; do
      line=""
      IFS= read -r -d '' line <"/proc/$p/stat"
      [ -n "$line" ] || continue
      exe=$(readlink "/proc/$p/exe"); exe="${exe% (deleted)}"
      [ -n "$exe" ] || { exe="${line#*(}"; exe="${exe%)*}"; }
      # shellcheck disable=SC2086  # the fields after the name: state, parent, ..., the start time as the 20th
      set -- ${line##*) }
      [ "$1" = Z ] || printf '%s\t%s\t%s\t%s\n' "$p" "${20}" "$2" "${exe##*/}"
    done
  else
    # all of its answer or none: a ps that failed or was stopped halfway must not leave a process out
    out=$(LC_ALL=C TZ=UTC0 ps -o pid=,ppid=,stat=,lstart=,ucomm= -p "$(IFS=,; printf '%s' "$*")") || return
    printf '%s\n' "$out" |
      while read -r p parent stat day month date time year name; do
        case "$stat" in Z*) continue ;; esac
        printf '%s\t%s\t%s\t%s\n' "$p" "$day $month $date $time $year" "$parent" "$name"
      done
  fi
}

# What a call needs to know of the running processes, a line each:
#   dead <TAB> <process> <TAB> <session>   for each of the given session files whose agent is gone. The process has to
#     be the same one, not only the same pid, which the system gives out again. A file without a pid is never among
#     them.
#   agent <TAB> <process>   the agent this hook runs for: the first ancestor that is no shell (Claude Code runs a
#     hook's command through one)
# <process> is the text for it in a session's file. Nothing is said when the processes cannot be read (this script's own
# is asked for too, and has to be there).
PROC_RE='"since":[0-9]+(,"pid":([0-9]+),"started":"([A-Za-z0-9: ]+)")'
look_up() {
  local f line i running p="$PPID" n=0 start parent procs=() pids=() starts=() names=()
  for f in "$@"; do
    line=""
    IFS= read -r line <"$f"
    [[ $line =~ $PROC_RE ]] || continue
    procs+=("${BASH_REMATCH[1]}"); pids+=("${BASH_REMATCH[2]}"); starts+=("${BASH_REMATCH[3]}")
    f="${f##*/}"; names+=("${f%.json}")
  done
  running=$'\n'"$(procs "$$" "$PPID" "${pids[@]}")"
  case "$running" in *$'\n'"$$"$'\t'*) ;; *) return ;; esac
  for i in "${!pids[@]}"; do
    case "$running" in
      *$'\n'"${pids[i]}"$'\t'"${starts[i]}"$'\t'*) ;;
      *) printf 'dead\t%s\t%s\n' "${procs[i]}" "${names[i]}" ;;
    esac
  done
  while [ "${p:-0}" -gt 1 ] && [ "$n" -lt 16 ]; do
    case "$running" in *$'\n'"$p"$'\t'*) ;; *) return ;; esac
    line="${running#*$'\n'"$p"$'\t'}"; line="${line%%$'\n'*}"
    start="${line%%$'\t'*}"; line="${line#*$'\t'}"; parent="${line%%$'\t'*}"
    case "${line#*$'\t'}" in
      sh|bash|zsh|dash|ash|ksh|ksh93|mksh|fish|csh|tcsh|busybox) p="$parent" n=$((n + 1)) ;;
      *) printf 'agent\t,"pid":%s,"started":"%s"\n' "$p" "$start"; return ;;
    esac
    running=$'\n'"$(procs "$p")"
  done
}

# ends a process, or as -<pid> a process group, after so many seconds, unless it is ended first itself
#   watchdog <seconds> <signal> <pid>
watchdog() {
  trap 'kill "$nap" 2>/dev/null; exit 0' TERM
  sleep "$1" & nap=$!
  wait "$nap" && kill "-$2" -- "$3" 2>/dev/null
}

# look_up in the background, 1 s at most for all of it: a ps that hangs must not hold Claude Code, and is as good as one
# that fails. In a process group of its own (set -m), so that the ps is ended with it.
look_start() {
  look="$DIR/.look.tmp.$$"
  set -m
  ( look_up "$@" ) </dev/null >"$look" 2>/dev/null &
  looker=$!
  set +m
  ( watchdog 1 KILL "-$looker" ) &
  lookdog=$!
}

# waits for it: the agent's process in $proc, the dead sessions' lines in $dead
look_end() {
  local kind rest
  proc="" dead=()
  wait "$looker"
  kill "$lookdog" 2>/dev/null
  while IFS=$'\t' read -r kind rest; do
    case "$kind" in agent) proc="$rest" ;; dead) dead+=("$rest") ;; esac
  done <"$look"
}

# whether a session's file names this process
has_proc() {
  local line=""
  IFS= read -r line <"$1"
  case "$line" in *"$2"*) return 0 ;; esac
  return 1
}

# hidden mode: the detached waiter, started by waiting and done
#   _wait <session> <state> <since> <seconds left> <safe label>
if [ "${1:-}" = "_wait" ]; then
  trap '' HUP INT
  sid="$2" kind="$3" want="$3 $4" delay="$5" label="${6:-session}"
  file="$DIR/$sid.json" marker="$DIR/$sid.pushed"
  sleep "$delay"
  [ "$(read_state "$file")" = "$want" ] || exit 0
  look_start "$file"; look_end
  [ "${#dead[@]}" = 0 ] || exit 0  # the agent died meanwhile: nobody is waiting there
  cmd=$(config AGENT_LIGHT_PUSH_CMD)
  [ -n "$cmd" ] || exit 0
  # claimed before the send, with the stretch it is for, so a state change during the send finds it and clears.
  # Created under noclobber: of two waiters for one stretch only one gets it, and an existing marker (or a link
  # where it would go) means no push.
  ( set -C; printf '%s\n' "$want" >"$marker" ) 2>/dev/null || exit 0
  if ! run_cmd push "$cmd" "$sid" "$kind" "$label"; then
    [ "$(cat "$marker" 2>/dev/null)" = "$want" ] && rm -f "$marker"
    exit 0
  fi
  # the state changed while the send ran: the hook's clear may have reached the receiving end before the push did,
  # so clear again (unless a later stretch of this session has pushed since, which is no longer this waiter's business)
  if [ "$(read_state "$file")" != "$want" ]; then
    mine=0
    [ -e "$marker" ] || mine=1
    [ "$(cat "$marker" 2>/dev/null)" = "$want" ] && rm -f "$marker" && mine=1
    clear_cmd=$(config AGENT_LIGHT_CLEAR_CMD)
    if [ "$mine" = 1 ] && [ -n "$clear_cmd" ]; then run_cmd clear "$clear_cmd" "$sid"; fi
  fi
  exit 0
fi

event="${1:-}"
case "$event" in working|waiting|done|end) ;; *) exit 0 ;; esac
mkdir -p "$DIR" 2>/dev/null || exit 0

# first of all, and beside the steps up to look_end: an agent that dies while its hook runs is still found then
look_start "$DIR"/*.json

# stdin: copied whole into a private file by cat (bash's read takes a pipe one byte at a time, too slow for a large
# tool output), with a 2 s watchdog so a stdin that never closes cannot hold Claude Code
if [ ! -t 0 ]; then
  input="$DIR/.in.tmp.$$"
  exec 3<&0
  cat <&3 >"$input" 2>/dev/null &
  reader=$!
  exec 3<&-
  ( watchdog 2 TERM "$reader" ) &
  readdog=$!
  wait "$reader"
  kill "$readdog" 2>/dev/null
fi

# session_id and the cwd's basename, read from the copy on stdin (never on a command line, where any local user's
# ps could see it); plutil on macOS (python3 there may be the install stub). agent_light_machine is set only by
# herdr.py: the herdr machine a remote session runs on, taken only with one of its session ids (<8 hex>-herdr).
parser="${AGENT_LIGHT_JSON:-}"
if [ -z "$parser" ]; then
  if command -v plutil >/dev/null; then parser=plutil; else parser=python3; fi
fi
sid="" cwd="" machine=""
if [ -n "$input" ] && [ -s "$input" ]; then
  if [ "$parser" = plutil ]; then
    sid=$(plutil -extract session_id raw -o - - <"$input" 2>/dev/null)
    cwd=$(plutil -extract cwd raw -o - - <"$input" 2>/dev/null)
    # only herdr.py's session ids end in -herdr: Claude Code's own calls pay for no third plutil
    case "$sid" in *-herdr) machine=$(plutil -extract agent_light_machine raw -o - - <"$input" 2>/dev/null) ;; esac
  else
    all=$(python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.buffer.read())
except ValueError:
    d = {}
d = d if isinstance(d, dict) else {}
out = [str(d.get(k) or "").replace("\n", " ") for k in ("session_id", "cwd", "agent_light_machine")]
sys.stdout.buffer.write("\n".join(out).encode("utf-8", "replace") + b"\n")' <"$input" 2>/dev/null)
    # one value per line; a missing line leaves its value empty
    sid="${all%%$'\n'*}"; all="${all#"$sid"}"; all="${all#$'\n'}"
    cwd="${all%%$'\n'*}"; all="${all#"$cwd"}"; all="${all#$'\n'}"
    machine="${all%%$'\n'*}"
  fi
fi
case "$sid" in *-herdr) ;; *) machine="" ;; esac
look_end
rm -f "$look" ${input:+"$input"}
input="" look=""

# file name: [A-Za-z0-9_-] only, at most 64 characters
sid=$(printf '%s' "$sid" | LC_ALL=C tr -c 'A-Za-z0-9_-' '_')
sid="${sid:0:64}"
if [ -z "$sid" ] || [ -z "${sid//_/}" ]; then log "$event: no session_id in hook input, ignored"; exit 0; fi

clear_push() {
  local s="$1" cmd
  [ -e "$DIR/$s.pushed" ] || return
  rm "$DIR/$s.pushed" || return  # of two hooks that clean up at once, the one that removed it clears
  cmd=$(config AGENT_LIGHT_CLEAR_CMD)
  [ -n "$cmd" ] || return
  # detached so the hook returns at once; stdio closed so Claude Code does not wait for it
  ( trap '' HUP INT; run_cmd clear "$cmd" "$s" ) </dev/null >/dev/null 2>&1 &
}

# stale files of sessions that never sent end, only in a dir install.sh marked as the state dir
marked=0
if [ -f "$MARKER" ] && [ ! -L "$MARKER" ]; then
  marked=1
  find "$DIR" -maxdepth 1 -type f \( -name '*.json' -o -name '*.pushed' -o -name '.*.tmp.*' \) \
    -mmin "+$STALE_MIN" -delete 2>/dev/null
fi
# sessions whose agent is gone end here, as SessionEnd would have ended them; in a dir without the mark only this
# session's own: one left by a crash, the conversation then resumed in a new process, must not pass for the same stretch
for line in "${dead[@]}"; do
  old="${line%%$'\t'*}" s="${line#*$'\t'}"
  [ "$marked" = 1 ] || [ "$s" = "$sid" ] || continue
  has_proc "$DIR/$s.json" "$old" || continue  # written anew, or removed, in the meantime
  # taken aside and looked at again: what a resumed session writes between the look and the removal is not lost. Put
  # back without replacing a file that is newer still.
  gone="$DIR/.$s.gone.tmp.$$"
  mv -f "$DIR/$s.json" "$gone" || continue
  if has_proc "$gone" "$old"; then clear_push "$s"
  else ln "$gone" "$DIR/$s.json" || mv -n "$gone" "$DIR/$s.json"; fi
  rm -f "$gone"
done

file="$DIR/$sid.json"
now=$(date +%s)
prev=$(read_state "$file")
prev_state="${prev% *}"

if [ "$event" = end ]; then
  rm -f "$file"
  clear_push "$sid"
  exit 0
fi

# the agent's process, not for herdr.py's sessions: their agent runs on another machine
case "$sid" in *-herdr) proc="" ;; esac

# the same state again changes nothing (a second Notification does not restart the timer), unless it comes from another
# process than the file's: a session open in two of them must not end with the first, so the file is written for this
# one, in the same stretch. Any other state is a new stretch with its own since: done turning into waiting starts the
# waiting timer now
since="$now" same=0
if [ -n "$prev" ] && [ "$prev_state" = "$event" ]; then
  if [ -z "$proc" ] || has_proc "$file" "$proc"; then exit 0; fi
  since="${prev#* }" same=1
fi

label="session"
[ -n "$cwd" ] && label="${cwd%/}" && label="${label##*/}"
label=$(printf '%s' "${label:-/}" | LC_ALL=C tr -d '\000-\037')
push_label=$(safe_label "$label")
label="${label//\\/\\\\}"; label="${label//\"/\\\"}"
# the group, from the environment only, never the config file, which would put every session into one group. Not for
# herdr.py's sessions: what is around this script then is the reader's environment, not a session's.
more=""
case "$sid" in
  *-herdr) ;;
  *)
    group=""
    [ -z "${AGENT_LIGHT_GROUP:-}" ] || group=$(safe_name "$AGENT_LIGHT_GROUP")
    [ -z "$group" ] || more=",\"group\":\"$group\"" ;;
esac
# a remote session's machine, escaped like the label; local sessions have none
machine=$(printf '%s' "$machine" | LC_ALL=C tr -d '\000-\037')
if [ -n "$machine" ]; then
  machine="${machine//\\/\\\\}"; machine="${machine//\"/\\\"}"
  more=",\"machine\":\"$machine\""
fi

tmp="$DIR/.$sid.tmp.$$"
if ! printf '{"state":"%s","since":%s%s,"label":"%s"%s}\n' "$event" "$since" "$proc" "$label" "$more" \
  >"$tmp" 2>/dev/null; then
  rm -f "$tmp"; log "$event: cannot write $DIR"; exit 0
fi
mv -f "$tmp" "$file" || { rm -f "$tmp"; log "$event: cannot rename into $DIR"; exit 0; }

[ "$same" = 0 ] || exit 0

# a new stretch: the previous stretch's push, if one went out, is taken back
clear_push "$sid"
[ "$event" = working ] && exit 0

# waiting or done: one detached waiter per state change, none when this kind is off or no push command is set
delay=$(push_after "$event")
[ "$delay" -gt 0 ] || exit 0
[ -n "$(config AGENT_LIGHT_PUSH_CMD)" ] || exit 0
if command -v setsid >/dev/null; then
  setsid "${BASH:-bash}" "$SELF" _wait "$sid" "$event" "$since" "$delay" "$push_label" </dev/null >/dev/null 2>&1 &
else
  "${BASH:-bash}" "$SELF" _wait "$sid" "$event" "$since" "$delay" "$push_label" </dev/null >/dev/null 2>&1 &
fi
exit 0
