#!/usr/bin/env python3
"""Agent light: the sessions of saved herdr machines (README.md, "Sessions on other machines").

    herdr.py [poll|stop]

poll (the default): asks herdr on this Mac for the agents of each enabled saved machine (`herdr machine list --json`,
then `herdr --machine <id> agent list` for all of them side by side) and feeds each change into hook.sh as the hook
event it stands for, with a session id made from the machine and the pane. A remote agent so becomes a session file
like a local one: drawing, order, fade, push and clear are the hook's. The menu bar app runs this every
AGENT_LIGHT_HERDR_INTERVAL seconds while AGENT_LIGHT_HERDR=remote. With any other value it calls no herdr and only
ends what an earlier run left.
stop: ends every remote session (the app runs it when it quits).

What it remembers between runs is in herdr.state in the state dir; problems go to herdr.log there (capped at 64 KB).
It never prints and never asks: herdr runs without a terminal and without stdin, ssh is told never to ask for a
passphrase, and a call is killed after AGENT_LIGHT_HERDR_TIMEOUT seconds. Standard library only, python3 3.9 or later.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = HERE / "hook.sh"
STATE, LOG, LOCK = "herdr.state", "herdr.log", "herdr.lock"
SID = re.compile(r"^[0-9a-f]{8}-herdr$")  # a remote session's id, from session_id()
# herdr's agent_status -> the hook's state; `idle` is done only after the agent was seen at work, `unknown` is not shown
STATES = {"working": "working", "blocked": "waiting", "done": "done"}
# where herdr's installers put it, for when the app's PATH (launchd's: /usr/bin:/bin:/usr/sbin:/sbin) lacks it
USUAL = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.cargo/bin", "~/.nix-profile/bin")


def state_dir():
    """AGENT_LIGHT_DIR, else this copy's dir when install.sh marked it, else the default (as hook.sh)."""
    if os.environ.get("AGENT_LIGHT_DIR"):
        return Path(os.environ["AGENT_LIGHT_DIR"])
    marker = HERE / ".agent-light"
    if marker.is_file() and not marker.is_symlink():
        return HERE
    return Path.home() / ".local/state/agent-light"


DIR = state_dir()


def setting(key):
    """The environment (also when empty), else the first KEY=value line of the config; parsed, never run."""
    if key in os.environ:
        return os.environ[key]
    try:
        with open(DIR / "config", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith(key + "="):
                    return line[len(key) + 1:].rstrip("\n")
    except OSError:
        pass
    return ""


def number(key, default, low, high):
    """Whole seconds between low and high; anything that is not a number is the default."""
    v = setting(key).strip()
    return min(high, max(low, int(v))) if v.isascii() and v.isdigit() else default


def log(text):
    """herdr.log, capped like hook.log: past 64 KB, the last 200 lines are kept."""
    path = DIR / LOG
    try:
        if path.stat().st_size > 65536:
            tail = path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-200:]
            tmp = DIR / f"{LOG}.tmp.{os.getpid()}"
            tmp.write_text("".join(tail), encoding="utf-8")
            os.replace(tmp, path)
    except OSError:
        pass
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


# herdr

RUNNING = set()  # the process groups of herdr calls under way, killed when this is stopped


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


def find_herdr():
    given = setting("AGENT_LIGHT_HERDR_BIN").strip()
    if given:
        given = os.path.expanduser(given)
        return given if os.path.isfile(given) and os.access(given, os.X_OK) else None
    dirs = [os.environ.get("PATH", "")] + [os.path.expanduser(d) for d in USUAL]
    return shutil.which("herdr", path=os.pathsep.join(dirs))


def herdr(binary, args, timeout):
    """Runs herdr in a session of its own (no terminal to ask on), stdin closed, ssh told never to ask for a
    passphrase. Its output goes to files, not pipes: an ssh master it starts may keep a pipe open for minutes, and a
    reader waiting for the pipe's end would wait that long. Gives (output or None, why): None when it did not start,
    ran past the timeout (then it is killed with everything in its group) or exited with an error; `why` is a short
    kind of failure (logged when it changes) and a line with the detail."""
    env = dict(os.environ, SSH_ASKPASS_REQUIRE="never")
    env["PATH"] = os.pathsep.join([env.get("PATH", "/usr/bin:/bin"), os.path.dirname(binary)])
    with tempfile.TemporaryFile(dir=DIR, prefix=".herdr.", suffix=".tmp.out") as out, \
            tempfile.TemporaryFile(dir=DIR, prefix=".herdr.", suffix=".tmp.err") as err:
        try:
            p = subprocess.Popen([binary, *args], stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                 start_new_session=True)
        except OSError as e:
            return None, ("start", f"cannot run {binary}: {e.strerror}")
        RUNNING.add(p.pid)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(p.pid)
            p.wait()
            return None, ("timeout", f"no answer within {timeout} s")
        finally:
            RUNNING.discard(p.pid)
        if rc != 0:
            err.seek(0)
            lines = err.read().decode("utf-8", "replace").strip().splitlines()
            return None, (f"exit {rc}", f"exit {rc}" + (f": {lines[-1][:200]}" if lines else ""))
        out.seek(0)
        return out.read(), None


def machines(binary, timeout):
    """The enabled saved machines ([{id, label}], or None) and, when None, why."""
    out, why = herdr(binary, ["machine", "list", "--json"], timeout)
    if out is None:
        return None, (f"list {why[0]}", f"machine list: {why[1]}")
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    if not isinstance(data, list) or not all(
            isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] and isinstance(m.get("label"), str)
            for m in data):
        return None, ("list malformed", "machine list: an answer that is not a list of machines")
    return [{"id": m["id"], "label": m["label"] or m["id"]} for m in data if m.get("enabled") is True], None


def count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def agents(out):
    """{pane_id: (agent_status, cwd, state_change_seq, completion_seq)} from `agent list`, or None when the answer
    is not an agent list (then nothing is changed). Every agent counts: its name (`claude`, `claude-max` for a pane
    that reports itself under an account's name, another agent) is not looked at."""
    try:
        data = json.loads(out)
    except ValueError:
        return None
    result = data.get("result") if isinstance(data, dict) else None
    items = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return None
    found = {}
    for a in items:
        if not isinstance(a, dict):
            return None
        pane, status, cwd = a.get("pane_id"), a.get("agent_status"), a.get("cwd")
        if not isinstance(pane, str) or not pane or not isinstance(status, str):
            return None
        found[pane] = (status, cwd if isinstance(cwd, str) else "", count(a.get("state_change_seq")),
                       count(a.get("completion_seq")))
    return found


# the sessions, through hook.sh

def session_id(machine_id, pane):
    """Stable for one pane of one machine; its first 8 characters (the push's {key}) differ between sessions."""
    return hashlib.sha1(f"{machine_id}\n{pane}".encode()).hexdigest()[:8] + "-herdr"


def shown(sid):
    """The state of the session's file (working, waiting or done), None when there is none."""
    try:
        state = json.loads((DIR / f"{sid}.json").read_text(encoding="utf-8")).get("state")
    except (OSError, ValueError, AttributeError):
        return None
    return state if state in ("working", "waiting", "done") else None


def hook(event, sid, cwd="", machine=""):
    """hook.sh with the event and a hook input on stdin, as Claude Code runs it: the file, the stretch, the push and
    the clear are the hook's."""
    data = {"session_id": sid, "cwd": cwd, "agent_light_machine": machine}
    try:
        subprocess.run(["bash", str(HOOK), event], input=json.dumps(data).encode(), stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=dict(os.environ, AGENT_LIGHT_DIR=str(DIR)), timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"hook.sh {event}: {e}")


def end(sid):
    """`end` for a session that has a file or a push out; True when there was one."""
    if (DIR / f"{sid}.json").exists() or (DIR / f"{sid}.pushed").exists():
        hook("end", sid)
        return True
    return False


def answered(entry, machine_id, found, now):
    """One machine's agent list: each pane's state into its session, panes gone ended."""
    if entry["why"]:
        log(f"{entry['label']}: answering again")
        entry["why"] = ""
    entry["ok"] = now
    old, new = entry["panes"], {}
    for pane, (status, cwd, seq, done_seq) in found.items():
        seen = pane in old
        was = old.get(pane) or {"active": False, "seq": None, "done": None}
        # a turn that started and finished between two polls; a change away from blocked and back
        finished = seen and done_seq is not None and (was["done"] is None or done_seq > was["done"])
        moved = seen and seq is not None and was["seq"] is not None and seq > was["seq"]
        active = was["active"] or status in ("working", "blocked", "done") or finished
        want = STATES.get(status) or ("done" if status == "idle" and active else None)
        sid = session_id(machine_id, pane)
        have = shown(sid)
        if want is None:
            end(sid)
        elif have != want:
            hook(want, sid, cwd, entry["label"])
        elif (want == "done" and finished) or (want == "waiting" and moved):
            hook("working", sid, cwd, entry["label"])  # what the polls missed: a new stretch, the old push back
            hook(want, sid, cwd, entry["label"])
        new[pane] = {"active": active, "seq": seq, "done": done_seq}
    for pane in old:
        if pane not in new:
            end(session_id(machine_id, pane))
    entry["panes"] = new


def missed(entry, machine_id, now, grace, why):
    """No answer from one machine: its sessions stay as they are until it has not answered for `grace` seconds.
    `why` (kind, detail) is logged when its kind changes; None when herdr as a whole failed (logged once for all)."""
    if why and entry["why"] != why[0]:
        log(f"{entry['label']}: {why[1]}")
        entry["why"] = why[0]
    if entry["panes"] and (entry["ok"] is None or now - entry["ok"] >= grace):
        for pane in entry["panes"]:
            end(session_id(machine_id, pane))
        entry["panes"] = {}
        log(f"{entry['label']}: no answer for {grace} s, its sessions are no longer shown")


def drop(entry, machine_id, reason):
    for pane in entry["panes"]:
        end(session_id(machine_id, pane))
    log(f"{entry['label']}: {reason}")


def leftovers(mem):
    """Remote sessions in the state dir that no machine in memory accounts for (a lost herdr.state)."""
    known = {session_id(mid, p) for mid, m in mem["machines"].items() for p in m["panes"]}
    names = {p.name.rsplit(".", 1)[0] for pattern in ("*-herdr.json", "*-herdr.pushed") for p in DIR.glob(pattern)}
    return sorted(s for s in names if SID.match(s) and s not in known)


# memory between runs

def load():
    """herdr.state, or None when there is none; anything in it that is not the expected shape is left out."""
    try:
        raw = json.loads((DIR / STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    mem = {"why": raw.get("why") if isinstance(raw.get("why"), str) else "", "machines": {}}
    for mid, m in (raw.get("machines") if isinstance(raw.get("machines"), dict) else {}).items():
        if not isinstance(m, dict) or not isinstance(m.get("panes"), dict):
            continue
        ok = m.get("ok")
        mem["machines"][mid] = {
            "label": m["label"] if isinstance(m.get("label"), str) and m["label"] else mid,
            "ok": ok if isinstance(ok, (int, float)) and not isinstance(ok, bool) else None,
            "why": m["why"] if isinstance(m.get("why"), str) else "",
            "panes": {p: {"active": v.get("active") is True, "seq": count(v.get("seq")), "done": count(v.get("done"))}
                      for p, v in m["panes"].items() if isinstance(v, dict)},
        }
    return mem


def save(mem):
    tmp = DIR / f".{STATE}.tmp.{os.getpid()}"
    try:
        tmp.write_text(json.dumps(mem, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, DIR / STATE)
    except OSError as e:
        log(f"cannot write {STATE}: {e.strerror}")


# the two verbs

def poll():
    mem = load()
    if setting("AGENT_LIGHT_HERDR") != "remote":
        if mem is not None or leftovers({"machines": {}}):
            stop(mem)
        return
    mem = mem or {"why": "", "machines": {}}
    now = time.time()
    timeout = number("AGENT_LIGHT_HERDR_TIMEOUT", 10, 1, 300)
    grace = number("AGENT_LIGHT_HERDR_GRACE", 60, 0, 86400)
    binary = find_herdr()
    if binary is None:
        listed, why = None, ("missing", "herdr not found: not on PATH, not in the usual places, no AGENT_LIGHT_HERDR_BIN")
    else:
        listed, why = machines(binary, timeout)
    if listed is None:  # no machine can be asked: each one's grace runs on
        if mem["why"] != why[0]:
            log(why[1])
            mem["why"] = why[0]
        for mid, entry in mem["machines"].items():
            missed(entry, mid, now, grace, None)
    else:
        if mem["why"]:
            log("herdr answers again")
            mem["why"] = ""
        wanted = {w.strip() for w in setting("AGENT_LIGHT_HERDR_MACHINES").split(",") if w.strip()}
        if wanted:
            listed = [m for m in listed if m["label"] in wanted or m["id"] in wanted]
        ids = {m["id"] for m in listed}
        for mid in [mid for mid in mem["machines"] if mid not in ids]:
            drop(mem["machines"].pop(mid), mid, "no longer read (removed, disabled or not in AGENT_LIGHT_HERDR_MACHINES)")
        if listed:
            with ThreadPoolExecutor(max_workers=min(8, len(listed))) as pool:
                answers = list(pool.map(lambda m: herdr(binary, ["--machine", m["id"], "agent", "list"], timeout),
                                        listed))
            for m, (out, why) in zip(listed, answers):
                entry = mem["machines"].setdefault(m["id"], {"label": m["label"], "ok": None, "why": "", "panes": {}})
                entry["label"] = m["label"]
                found = agents(out) if out is not None else None
                if found is not None:
                    answered(entry, m["id"], found, now)
                else:
                    missed(entry, m["id"], now, grace, why or ("malformed", "an answer that is not an agent list"))
    for sid in leftovers(mem):
        end(sid)
    save(mem)


def stop(mem):
    mem = mem or {"machines": {}}
    ended = 0
    for mid, entry in mem["machines"].items():
        for pane in entry["panes"]:
            ended += end(session_id(mid, pane))
    for sid in leftovers({"machines": {}}):
        ended += end(sid)
    try:
        (DIR / STATE).unlink()
    except OSError:
        pass
    if ended:
        log(f"stopped: {ended} remote session(s) ended")


def lock(wait):
    """The lock that keeps two runs apart (a poll that is still on when the next is due, the stop at quit)."""
    try:
        fd = os.open(DIR / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return None
    end_at = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= end_at:
                os.close(fd)
                return None
            time.sleep(0.1)


def on_term(signum, frame):
    """The app's timeout or its quit: the herdr calls under way go with this run."""
    for pid in list(RUNNING):
        kill_group(pid)
    os._exit(0)


def main(argv):
    verb = argv[0] if argv else "poll"
    if verb not in ("poll", "stop") or len(argv) > 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    os.umask(0o077)
    try:
        os.setsid()  # its own process group: launchd ends the app's group when the app exits, a clear included
    except OSError:
        pass
    signal.signal(signal.SIGTERM, on_term)
    if verb == "poll" and setting("AGENT_LIGHT_HERDR") == "remote":
        DIR.mkdir(parents=True, exist_ok=True)
    elif not DIR.is_dir() or (not (DIR / STATE).exists() and not leftovers({"machines": {}})):
        return 0  # off, or stop, with nothing to end: nothing is touched
    fd = lock(10 if verb == "stop" else 0)
    if fd is None:
        return 0
    try:
        poll() if verb == "poll" else stop(load())
    finally:
        os.close(fd)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
