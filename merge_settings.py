"""Agent light: add or remove the five hook entries in Claude Code settings.json files (install.sh, uninstall.sh).

    merge_settings.py add|remove|print HOOK_PATH [SETTINGS_FILE ...]

Everything else in a file keeps its JSON values and key order (the file is written back with an indent of 2); an
entry already there is not added twice. Before a file changes, a timestamped copy is kept next to it, never over an
existing file. A missing file is created. A symlinked settings.json is written through the link. No lock is taken:
do not run it while something else writes the same file. Standard library only (python3 on a stock Mac with the
Command Line Tools).
"""
import datetime
import json
import os
import shlex
import shutil
import sys
import tempfile

# Claude Code event -> hook.sh argument.
# PostToolUse: approving a permission prompt fires no UserPromptSubmit, so the first finished tool call after it turns
# the light back to working (hook.sh treats a repeated `working` as a no-op).
EVENTS = {"UserPromptSubmit": "working", "PostToolUse": "working", "Notification": "waiting", "Stop": "done",
          "SessionEnd": "end"}
# Notification only when the user is asked something. The idle notification a minute after a turn ended is left out,
# so "your turn" stays green (done) and red means blocked on a question.
MATCHERS = {"Notification": "permission_prompt|elicitation_dialog"}


def commands(hook):
    return {event: f"{shlex.quote(hook)} {arg}" for event, arg in EVENTS.items()}


def group(event, cmd):
    g = {"matcher": MATCHERS[event]} if event in MATCHERS else {}
    return {**g, "hooks": [{"type": "command", "command": cmd}]}


def block(hook):
    return {"hooks": {e: [group(e, c)] for e, c in commands(hook).items()}}


def _ours(entry, cmd):
    return isinstance(entry, dict) and entry.get("type") == "command" and entry.get("command") == cmd


def add(data, hook):
    """Appends a group per event unless the command is there already; True when something changed."""
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError('"hooks" is not an object')
    changed = False
    for event, cmd in commands(hook).items():
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(f'"hooks.{event}" is not a list')
        if any(_ours(h, cmd) for g in groups if isinstance(g, dict) for h in g.get("hooks") or []):
            continue
        groups.append(group(event, cmd))
        changed = True
    return changed


def remove(data, hook):
    """Removes our entries; a group, event list or hooks object that this empties goes too. True when changed."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event, cmd in commands(hook).items():
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept, found = [], False
        for g in groups:
            inner = g.get("hooks") if isinstance(g, dict) else None
            if isinstance(inner, list) and any(_ours(h, cmd) for h in inner):
                rest = [h for h in inner if not _ours(h, cmd)]
                found = True
                if rest:
                    kept.append({**g, "hooks": rest})
                continue
            kept.append(g)
        if not found:
            continue
        changed = True
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if changed and not hooks:
        del data["hooks"]
    return changed


def backup(real, raw):
    """Keeps `raw` (the file's bytes before the change) as <file>.agent-light-<time>.bak, or -1.bak, -2.bak ... when
    that name is taken. Each name is created exclusively, so an existing backup, or a link planted under that name, is
    never written to."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1000):
        name = f"{real}.agent-light-{stamp}{f'-{n}' if n else ''}.bak"
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        shutil.copystat(real, name)
        return name
    raise OSError(f"no free backup name next to {real}")


def apply(path, hook, verb):
    real = os.path.realpath(path)
    raw = b""
    if os.path.exists(real):
        with open(real, "rb") as f:
            raw = f.read()
    text = raw.decode("utf-8")
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("top level is not an object")
    if not (add if verb == "add" else remove)(data, hook):
        return "unchanged"
    if os.path.exists(real):
        backup(real, raw)
    os.makedirs(os.path.dirname(real), exist_ok=True)
    mode = os.stat(real).st_mode & 0o777 if os.path.exists(real) else 0o600
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".settings.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, mode)
    os.replace(tmp, real)
    return "added" if verb == "add" else "removed"


def main(argv):
    if len(argv) < 2 or argv[0] not in ("add", "remove", "print"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    verb, hook, files = argv[0], argv[1], argv[2:]
    if verb == "print":
        print(json.dumps(block(hook), indent=2))
        return 0
    failed = 0
    for path in files:
        try:
            print(f"{path}: {apply(path, hook, verb)}")
        except (OSError, ValueError) as e:  # json.JSONDecodeError and UnicodeDecodeError are ValueErrors
            print(f"{path}: not changed, {e}", file=sys.stderr)
            failed = 1
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
