"""Agent light (README.md): hook.sh, the herdr reader, the installer's settings merge and state dir, the menu bar
app's --selftest.

Everything runs in tmp dirs: HOME and AGENT_LIGHT_DIR point there, CLAUDE_CONFIG_DIR is unset, and a stand-in
launchctl that only records comes first on PATH (a test fails if anything called it). No LaunchAgent, no real
settings file, no real herdr (a stand-in answers from files). Run with plain `pytest` from the repo root.
"""
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hook.sh"
READER = ROOT / "herdr.py"
# the python3 the app runs herdr.py with (/usr/bin/env python3 under launchd's PATH): on macOS the Command Line Tools'
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else "python3"
SCRIPTS = ("hook.sh", "install.sh", "uninstall.sh")
PARSERS = ["python3"] + (["plutil"] if shutil.which("plutil") else [])
MARKER = ".agent-light"


@pytest.fixture
def env(tmp_path):
    (tmp_path / "home").mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "launchctl-calls.txt"
    (bin_ / "launchctl").write_text(f"#!/bin/sh\necho \"$*\" >> '{calls}'\nexit 1\n")
    (bin_ / "launchctl").chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_LIGHT_") and k != "CLAUDE_CONFIG_DIR"}
    e.update(HOME=str(tmp_path / "home"), PATH=f"{bin_}:{os.environ['PATH']}", AGENT_LIGHT_DIR=str(tmp_path / "state"),
             AGENT_LIGHT_KEY="cc-test", AGENT_LIGHT_PUSH_CMD="", AGENT_LIGHT_CLEAR_CMD="")
    yield e
    assert not calls.exists(), "launchctl was called: " + calls.read_text()


def stand_in(env, name, body):
    """A command of that name first on the test's PATH, a /bin/sh script."""
    p = Path(env["PATH"].split(":")[0]) / name
    p.write_text(f"#!/bin/sh\n{body}\n")
    p.chmod(0o755)
    return p


def hook(env, event, stdin, cwd=None, limit=1.5, **extra):
    """Runs hook.sh; it must return fast (the waiter is detached), print nothing and exit 0."""
    t = time.monotonic()
    data = stdin if isinstance(stdin, str) else json.dumps(stdin)
    r = subprocess.run(["bash", str(HOOK), event], input=data, capture_output=True, text=True,
                       env={**env, **extra}, timeout=10, cwd=cwd)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert time.monotonic() - t < limit
    return r


def sdir(env):
    return Path(env["AGENT_LIGHT_DIR"])


def state(env, sid):
    p = sdir(env) / f"{sid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def wait_for(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


@pytest.mark.parametrize("parser", PARSERS)
def test_events_write_and_remove(env, parser):
    s = {"session_id": "abc-123", "cwd": "/Users/x/repos/my-project", "hook_event_name": "Stop"}
    for event in ("working", "waiting", "done"):
        hook(env, event, s, AGENT_LIGHT_JSON=parser)
        got = state(env, "abc-123")
        assert got["state"] == event and got["label"] == "my-project" and abs(got["since"] - time.time()) < 5
        assert set(got) == {"state", "since", "label", "pid", "started"}
    hook(env, "end", s, AGENT_LIGHT_JSON=parser)
    assert state(env, "abc-123") is None
    assert not [p for p in sdir(env).iterdir() if p.name.startswith(".")]  # no temp file left


@pytest.mark.parametrize("parser", PARSERS)
def test_label_escaping_and_odd_session_id(env, parser):
    hook(env, "done", {"session_id": "../a/b c", "cwd": '/tmp/my "repo"\\x/'}, AGENT_LIGHT_JSON=parser)
    files = [p.name for p in sdir(env).glob("*.json")]
    assert files == ["___a_b_c.json"]  # every character outside [A-Za-z0-9_-] is _
    assert json.loads((sdir(env) / files[0]).read_text())["label"] == 'my "repo"\\x'


@pytest.mark.parametrize("parser", PARSERS)
def test_machine_of_a_remote_session(env, parser):
    """herdr.py's input carries agent_light_machine: written as `machine`, escaped like the label. Only with one of
    herdr.py's session ids; none for an empty one."""
    r = "0a1b2c3d-herdr"
    hook(env, "waiting", {"session_id": r, "cwd": "/home/u/dev/my-project", "agent_light_machine": 'box "2"\\\x01'},
         AGENT_LIGHT_JSON=parser)
    assert state(env, r) == {"state": "waiting", "since": state(env, r)["since"], "label": "my-project",
                             "machine": 'box "2"\\'}
    hook(env, "done", {"session_id": "1a1b2c3d-herdr", "cwd": "/x/y", "agent_light_machine": ""},
         AGENT_LIGHT_JSON=parser)
    hook(env, "done", {"session_id": "4f1a-local", "cwd": "/x/y", "agent_light_machine": "box"},
         AGENT_LIGHT_JSON=parser)
    assert set(state(env, "1a1b2c3d-herdr")) == {"state", "since", "label"}
    assert set(state(env, "4f1a-local")) == {"state", "since", "label", "pid", "started"}


@pytest.mark.parametrize("stdin", ["", "not json", "[1,2]", '{"cwd": "/a"}', '{"session_id": "///"}'])
def test_bad_or_empty_stdin(env, stdin):
    hook(env, "working", stdin, AGENT_LIGHT_JSON="python3")
    hook(env, "working", stdin)
    assert not list(sdir(env).glob("*.json"))


def test_missing_stdin_and_unknown_event(env):
    r = subprocess.run(["bash", str(HOOK), "done"], stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=10)
    assert (r.returncode, r.stdout) == (0, b"")
    hook(env, "bogus", {"session_id": "s"})
    hook(env, "", {"session_id": "s"})
    assert not list(sdir(env).glob("*.json"))


def test_no_cwd_gives_a_label(env):
    hook(env, "done", {"session_id": "s"})
    assert state(env, "s")["label"] == "session"


def test_repeated_state_keeps_since_and_waiting_after_done_restarts_it(env):
    p = sdir(env)
    hook(env, "working", {"session_id": "s"})
    (p / "s.json").write_text('{"state":"waiting","since":1000000000,"label":"x"}\n')
    hook(env, "waiting", {"session_id": "s", "cwd": "/x"})  # a second Notification
    assert state(env, "s")["since"] == 1000000000
    (p / "s.json").write_text('{"state":"done","since":1000000000,"label":"x"}\n')
    hook(env, "waiting", {"session_id": "s", "cwd": "/x"})  # the waiting timer starts when waiting began
    assert state(env, "s")["state"] == "waiting" and abs(state(env, "s")["since"] - time.time()) < 5
    hook(env, "working", {"session_id": "s", "cwd": "/x"})
    assert state(env, "s")["since"] > 1000000000


# reading the hook's input (L1, L2, M2)

@pytest.mark.parametrize("parser", PARSERS)
def test_large_input_read_whole_and_fast(env, parser):
    """A tool output of several MB before session_id: read whole (not cut off by a timeout) and within hook()'s
    time limit."""
    big = {"tool_response": {"stdout": "x" * 5_000_000}, "session_id": "big", "cwd": "/a/b/proj"}
    hook(env, "working", big, AGENT_LIGHT_JSON=parser)
    assert state(env, "big")["label"] == "proj"
    assert not [p for p in sdir(env).iterdir() if p.name.startswith(".")]  # the copy of the input is gone


def test_stdin_that_never_closes(env):
    """Claude Code always closes stdin; if it did not, the hook would still return after about 2 s, with what had
    arrived by then."""
    p = subprocess.Popen(["bash", str(HOOK), "waiting"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env=env)
    t = time.monotonic()
    try:
        p.stdin.write(b'{"session_id": "open", "cwd": "/x/y"}')
        p.stdin.flush()
        assert p.wait(timeout=8) == 0
        assert time.monotonic() - t < 4
    finally:
        p.stdin.close()
        p.kill()
    assert state(env, "open")["state"] == "waiting"


@pytest.mark.parametrize("parser", PARSERS)
def test_hook_input_on_stdin_never_on_a_command_line(env, tmp_path, parser):
    real = shutil.which(parser)
    argv = tmp_path / "argv.txt"
    stand_in(env, parser, f"printf '%s\\n' \"$@\" >> '{argv}'\nexec '{real}' \"$@\"")
    hook(env, "done", {"session_id": "canary-7f3e", "cwd": "/x/secret-folder", "prompt": "a secret prompt"},
         AGENT_LIGHT_JSON=parser)
    assert state(env, "canary-7f3e")["label"] == "secret-folder"  # parsed through the stand-in, from stdin
    seen = argv.read_text()
    assert seen and "canary" not in seen and "secret" not in seen


def test_files_are_private_whatever_the_umask(env):
    d = sdir(env)
    r = subprocess.run(["bash", str(HOOK), "done"], input="no json", capture_output=True, text=True, env=env,
                       timeout=10, umask=0o022)
    assert r.returncode == 0
    r = subprocess.run(["bash", str(HOOK), "done"], input='{"session_id": "s"}', capture_output=True, text=True,
                       env=env, timeout=10, umask=0o022)
    assert r.returncode == 0
    assert d.stat().st_mode & 0o777 == 0o700
    for name in ("hook.log", "s.json"):
        assert (d / name).stat().st_mode & 0o777 == 0o600, name


# the pushes

def push_env(env, tmp_path, after="1"):
    log = tmp_path / "pushes.txt"
    return {**env, "AGENT_LIGHT_PUSH_AFTER": after,
            "AGENT_LIGHT_PUSH_CMD": f"echo push {{key}} >> '{log}'",
            "AGENT_LIGHT_CLEAR_CMD": f"echo clear {{key}} >> '{log}'"}, log


def lines(log):
    return log.read_text().splitlines() if log.exists() else []


def test_push_after_delay_then_clear_once(env, tmp_path):
    e, log = push_env(env, tmp_path)
    hook(e, "done", {"session_id": "s"})
    assert lines(log) == []  # not before the delay
    assert wait_for(lambda: lines(log) == ["push cc-test-s"])
    assert (sdir(env) / "s.pushed").exists()
    # done turning into waiting is a new stretch: done's push is taken back, waiting's goes out after its own delay
    hook(e, "waiting", {"session_id": "s"})
    assert wait_for(lambda: lines(log) == ["push cc-test-s", "clear cc-test-s"], seconds=0.8)
    assert wait_for(lambda: lines(log) == ["push cc-test-s", "clear cc-test-s", "push cc-test-s"])
    hook(e, "waiting", {"session_id": "s"})  # a later notification: no second push
    time.sleep(1.5)
    assert len(lines(log)) == 3
    hook(e, "working", {"session_id": "s"})
    assert wait_for(lambda: lines(log)[3:] == ["clear cc-test-s"])
    hook(e, "working", {"session_id": "s"})
    hook(e, "end", {"session_id": "s"})
    time.sleep(0.5)
    assert len(lines(log)) == 4


def test_end_after_push_clears(env, tmp_path):
    e, log = push_env(env, tmp_path)
    hook(e, "waiting", {"session_id": "s"})
    assert wait_for(lambda: lines(log) == ["push cc-test-s"])
    hook(e, "end", {"session_id": "s"})
    assert wait_for(lambda: lines(log) == ["push cc-test-s", "clear cc-test-s"])


def test_each_session_its_own_key_and_clear(env, tmp_path):
    e, log = push_env(env, tmp_path)
    hook(e, "waiting", {"session_id": "aaaa1111-x"})
    hook(e, "done", {"session_id": "bbbb2222-y"})
    assert wait_for(lambda: sorted(lines(log)) == ["push cc-test-aaaa1111", "push cc-test-bbbb2222"])
    hook(e, "working", {"session_id": "aaaa1111-x"})
    assert wait_for(lambda: lines(log)[2:] == ["clear cc-test-aaaa1111"])
    time.sleep(0.5)
    assert len(lines(log)) == 3 and (sdir(env) / "bbbb2222-y.pushed").exists()
    hook(e, "working", {"session_id": "bbbb2222-y"})
    assert wait_for(lambda: lines(log)[2:] == ["clear cc-test-aaaa1111", "clear cc-test-bbbb2222"])


def test_waiters_for_one_stretch_push_once(env, tmp_path):
    """Several waiters for the same session and stretch (two hooks in the same second): one push."""
    e, log = push_env(env, tmp_path)
    d = sdir(env)
    d.mkdir()
    since = int(time.time())
    (d / "s.json").write_text(f'{{"state":"waiting","since":{since},"label":"x"}}\n')
    waiters = [subprocess.Popen(["bash", str(HOOK), "_wait", "s", "waiting", str(since), "1", "x"], env=e,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
               for _ in range(8)]
    assert [w.wait(timeout=10) for w in waiters] == [0] * 8
    assert lines(log) == ["push cc-test-s"]


def test_push_marker_never_written_through_a_link(env, tmp_path):
    e, log = push_env(env, tmp_path)
    d = sdir(env)
    d.mkdir()
    target = tmp_path / "elsewhere"
    (d / "s.pushed").symlink_to(target)
    since = int(time.time())
    (d / "s.json").write_text(f'{{"state":"done","since":{since},"label":"x"}}\n')
    r = subprocess.run(["bash", str(HOOK), "_wait", "s", "done", str(since), "1", "x"], env=e, timeout=10)
    assert r.returncode == 0 and lines(log) == [] and not target.exists()


def placeholder_env(env, tmp_path, **delays):
    """A push command with two quote layers, as an ssh command has: the outer double quotes for the local shell, the
    inner single quotes for a second shell; one line per value."""
    log = tmp_path / "pushes.txt"
    return {**env, **delays,
            "AGENT_LIGHT_PUSH_CMD": "/bin/sh -c \"printf '%s|' {key} '{title}' '{label}' {priority}\""
                                    f" >> '{log}' && echo >> '{log}'",
            "AGENT_LIGHT_CLEAR_CMD": f"echo clear {{key}} >> '{log}'"}, log


def test_two_kinds_own_delays_titles_and_priorities(env, tmp_path):
    e, log = placeholder_env(env, tmp_path, AGENT_LIGHT_PUSH_AFTER_WAITING="1", AGENT_LIGHT_PUSH_AFTER_DONE="3",
                             AGENT_LIGHT_PUSH_AFTER="100")  # the kind's own key wins over AGENT_LIGHT_PUSH_AFTER
    hook(e, "waiting", {"session_id": "w", "cwd": "/Users/x/repos/my-project"})
    hook(e, "done", {"session_id": "d", "cwd": "/Users/x/notes"})
    assert wait_for(lambda: lines(log) == ["cc-test-w|Needs input|my-project|1|"])
    time.sleep(0.8)
    assert len(lines(log)) == 1  # done's own delay is longer
    assert wait_for(lambda: lines(log)[1:] == ["cc-test-d|Finished|notes|0|"])


@pytest.mark.parametrize("off,on", [("WAITING", "done"), ("DONE", "waiting")])
def test_one_kind_turned_off(env, tmp_path, off, on):
    e, log = push_env(env, tmp_path)
    e[f"AGENT_LIGHT_PUSH_AFTER_{off}"] = "0"
    hook(e, "waiting", {"session_id": "w"})
    hook(e, "done", {"session_id": "d"})
    assert wait_for(lambda: lines(log) == [f"push cc-test-{on[0]}"])
    time.sleep(1)
    assert len(lines(log)) == 1


def _processes():
    return subprocess.run(["ps", "-A", "-ww", "-o", "pid=", "-o", "command="], capture_output=True, text=True).stdout


def _waiter_delay(sid):
    """The seconds a detached waiter for `sid` sleeps (its last but one argument), then it is stopped."""
    out = _processes()
    found = [ln.split() for ln in out.splitlines() if f" _wait {sid} " in ln]
    for f in found:  # the waiter first (so it never wakes up and pushes), then its orphaned sleep
        kids = subprocess.run(["pgrep", "-P", f[0]], capture_output=True, text=True).stdout.split()
        subprocess.run(["kill", f[0], *kids], capture_output=True)
    assert len(found) == 1, out
    return int(found[0][-2])


def test_default_delays_300_and_600(env, tmp_path):
    e, _ = push_env(env, tmp_path)
    del e["AGENT_LIGHT_PUSH_AFTER"]
    tag = f"t{os.getpid()}"
    hook(e, "waiting", {"session_id": f"{tag}w"})
    hook(e, "done", {"session_id": f"{tag}d"})
    assert wait_for(lambda: f"_wait {tag}d " in _processes())
    assert (_waiter_delay(f"{tag}w"), _waiter_delay(f"{tag}d")) == (300, 600)
    hook({**e, "AGENT_LIGHT_PUSH_AFTER": "42"}, "waiting", {"session_id": f"{tag}v"})  # one key for both kinds
    assert wait_for(lambda: f"_wait {tag}v " in _processes())
    assert _waiter_delay(f"{tag}v") == 42


@pytest.mark.parametrize("folder,want", [
    ("my-project", "my-project"),
    ("Café's repo (old)", "Caf-s-repo-old-"),
    ("-rf", "rf"),  # never a leading -, so the receiving command cannot take it for an option
    ("x" * 50, "x" * 40),
    ("ü", "session"),
    (".dotfiles", ".dotfiles"),
])
def test_label_reduced_for_the_push(env, tmp_path, folder, want):
    e, log = placeholder_env(env, tmp_path, AGENT_LIGHT_PUSH_AFTER="1")
    hook(e, "done", {"session_id": "s", "cwd": f"/Users/x/{folder}"})
    assert wait_for(lambda: lines(log) == [f"cc-test-s|Finished|{want}|0|"])
    assert state(env, "s")["label"] == folder  # the menu keeps the real name


@pytest.mark.parametrize("folder,want", [("a'; touch pwned; '", "a-touch-pwned-"),
                                         ("$(touch pwned)", "touch-pwned-"),
                                         ('`touch pwned`"', "touch-pwned-")])
def test_folder_name_cannot_inject(env, tmp_path, folder, want):
    e, log = placeholder_env(env, tmp_path, AGENT_LIGHT_PUSH_AFTER="1")
    work = tmp_path / "work"
    work.mkdir()
    hook(e, "waiting", {"session_id": "s", "cwd": f"/tmp/{folder}"}, cwd=str(work))
    assert wait_for(lambda: lines(log) == [f"cc-test-s|Needs input|{want}|1|"])
    assert not list(work.iterdir()) and not (tmp_path / "pwned").exists() and not Path("pwned").exists()


def test_no_push_when_state_or_since_changed(env, tmp_path):
    e, log = push_env(env, tmp_path, after="2")
    hook(e, "done", {"session_id": "a"})
    hook(e, "done", {"session_id": "b"})
    hook(e, "done", {"session_id": "c"})
    hook(e, "working", {"session_id": "a"})  # the user is back: state changed
    p = sdir(env)
    c = json.loads((p / "c.json").read_text())
    (p / "c.json").write_text(json.dumps({**c, "since": c["since"] + 1}, separators=(",", ":")))  # same state, new since
    time.sleep(3.5)
    assert lines(log) == ["push cc-test-b"]  # b only
    assert not (p / "a.pushed").exists() and (p / "b.pushed").exists() and not (p / "c.pushed").exists()


@pytest.mark.parametrize("switch", [{"AGENT_LIGHT_PUSH_AFTER": "0"}, {"AGENT_LIGHT_PUSH_CMD": ""}])
def test_push_disabled(env, tmp_path, switch):
    e, log = push_env(env, tmp_path)
    hook({**e, **switch}, "waiting", {"session_id": "s"})
    time.sleep(1.8)
    assert lines(log) == [] and state(env, "s")["state"] == "waiting"


UUID = "4F1A2B3C-dead-beef-0000-111122223333"


@pytest.mark.parametrize("key,sid,want", [
    ("Café's MacBook_Pro.local", UUID, "cafs-macbook-pro-local-4f1a2b3c"),
    ("CC-" + "x" * 40, UUID, "cc-" + "x" * 20 + "-4f1a2b3c"),  # the machine's part shortened to 23, 32 in all
    ("CC-" + "x" * 40, "s", "cc-" + "x" * 27 + "-s"),
    ("a" * 22 + "-b", UUID, "a" * 22 + "-4f1a2b3c"),  # cut at 23, its trailing - dropped
    ("!!!", UUID, "cc-4f1a2b3c"),
    ("cc-mac", "Ab_C", "cc-mac-ab-c"),
])
def test_key_substitution_and_sanitising(env, tmp_path, key, sid, want):
    e, log = push_env(env, tmp_path)
    hook({**e, "AGENT_LIGHT_KEY": key}, "done", {"session_id": sid})
    assert wait_for(lambda: lines(log) == [f"push {want}"])
    assert len(want) <= 32


def test_default_key_is_short_hostname(env, tmp_path):
    e, log = push_env(env, tmp_path)
    del e["AGENT_LIGHT_KEY"]
    hook(e, "done", {"session_id": UUID})
    assert wait_for(lambda: len(lines(log)) == 1)
    key = lines(log)[0].split()[1]
    assert key.startswith("cc-") and key.endswith("-4f1a2b3c") and len(key) <= 32
    assert set(key) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_unwritable_state_dir(env, tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        for d in (ro, ro / "sub"):
            hook({**env, "AGENT_LIGHT_DIR": str(d)}, "done", {"session_id": "s", "cwd": "/a"})
            hook({**env, "AGENT_LIGHT_DIR": str(d)}, "end", {"session_id": "s"})
    finally:
        ro.chmod(0o700)
    hook({**env, "AGENT_LIGHT_DIR": "/dev/null/x"}, "working", {"session_id": "s"})


def test_config_file_parsed_not_sourced(env, tmp_path):
    e = {k: v for k, v in env.items() if k not in ("AGENT_LIGHT_PUSH_CMD", "AGENT_LIGHT_CLEAR_CMD", "AGENT_LIGHT_KEY")}
    d = sdir(env)
    d.mkdir()
    canary, log = tmp_path / "x", tmp_path / "pushes.txt"
    (d / "config").write_text(
        f"# comment\n$(touch {canary})\nAGENT_LIGHT_KEY=$(touch {canary})\n`touch {canary}`\n"
        f"AGENT_LIGHT_PUSH_AFTER=1\nAGENT_LIGHT_PUSH_CMD=echo \"push {{key}}\" >> '{log}'\n"
        f"AGENT_LIGHT_CLEAR_CMD=echo clear {{key}} >> '{log}'")  # no newline at the end
    hook(e, "done", {"session_id": "s"})
    assert wait_for(lambda: len(lines(log)) == 1)
    assert lines(log)[0].startswith("push touch-")  # the key's text, taken literally and sanitised
    hook(e, "working", {"session_id": "s"})
    assert wait_for(lambda: len(lines(log)) == 2 and lines(log)[1].startswith("clear "))
    assert not canary.exists()
    # the environment wins over the file
    hook({**e, "AGENT_LIGHT_PUSH_AFTER": "0"}, "done", {"session_id": "t"})
    time.sleep(1.5)
    assert len(lines(log)) == 2


def test_environment_wins_also_when_empty(env, tmp_path):
    """config() tells a key set to the empty string from one not set at all, without eval."""
    e = {k: v for k, v in env.items() if k not in ("AGENT_LIGHT_PUSH_CMD", "AGENT_LIGHT_CLEAR_CMD")}
    d, log = sdir(env), tmp_path / "pushes.txt"
    d.mkdir()
    (d / "config").write_text(f"AGENT_LIGHT_PUSH_AFTER=1\nAGENT_LIGHT_PUSH_CMD=echo push {{key}} >> '{log}'\n")
    hook({**e, "AGENT_LIGHT_PUSH_CMD": ""}, "done", {"session_id": "s"})
    time.sleep(1.8)
    assert lines(log) == []
    hook({**e, "AGENT_LIGHT_KEY": "$(touch x)`touch y`\"'"}, "done", {"session_id": "t"}, cwd=str(tmp_path))
    assert wait_for(lambda: lines(log) == ["push touch-xtouch-y-t"])
    assert not (tmp_path / "x").exists() and not (tmp_path / "y").exists()


def test_hook_has_no_eval():
    code = [ln for ln in HOOK.read_text().splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if re.search(r"\beval\b", ln)]


# cleanup in the state dir (M1)

def _old_files(d):
    old = time.time() - 25 * 3600
    for name in ("old.json", "old.pushed", ".old.tmp.1"):
        (d / name).write_text('{"state":"done","since":1,"label":"x"}')
        os.utime(d / name, (old, old))
    (d / "fresh.json").write_text('{"state":"done","since":1,"label":"x"}')


def test_stale_files_removed_in_a_marked_dir(env):
    d = sdir(env)
    d.mkdir()
    (d / MARKER).write_text("x\n")
    _old_files(d)
    hook(env, "working", {"session_id": "s"})
    assert sorted(p.name for p in d.iterdir()) == [MARKER, "fresh.json", "s.json"]


def test_stale_files_kept_in_an_unmarked_dir(env):
    d = sdir(env)
    d.mkdir()
    _old_files(d)
    (d / MARKER).symlink_to(d / "fresh.json")  # a link is not the marker
    hook(env, "working", {"session_id": "s"})
    assert sorted(p.name for p in d.iterdir()) == [".agent-light", ".old.tmp.1", "fresh.json", "old.json",
                                                   "old.pushed", "s.json"]


def test_log_is_capped(env):
    d = sdir(env)
    d.mkdir()
    (d / "hook.log").write_text("x" * 100 + "\n" * 1 + ("line\n" * 20000))
    hook(env, "working", "")
    assert (d / "hook.log").stat().st_size < 65536 and "no session_id" in (d / "hook.log").read_text()


# groups: AGENT_LIGHT_GROUP in the session's environment

@pytest.mark.parametrize("name,want", [
    ("my-group", "my-group"),
    ("Night build (2)", "Night-build-2-"),
    ("-rf", "rf"),
    ("x" * 50, "x" * 40),
    ("session", "session"),
    ('a","state":"waiting', "a-state-waiting"),  # cannot add to the file
    ("a'; touch pwned; '$(touch pwned)`touch pwned`\n\\", "a-touch-pwned-touch-pwned-touch-pwned-"),
])
def test_group_from_the_environment_reduced_like_a_label(env, tmp_path, name, want):
    hook(env, "working", {"session_id": "s", "cwd": "/x/y"}, cwd=str(tmp_path), AGENT_LIGHT_GROUP=name)
    got = state(env, "s")
    assert (got["group"], got["state"], got["label"]) == (want, "working", "y")
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("name", ["ü", "夜間", "夜", " - "])
def test_no_group_when_nothing_is_left_of_the_name(env, name):
    """Not the label's `session`, which would make one group of all such names."""
    hook(env, "working", {"session_id": "s", "cwd": "/x/y"}, AGENT_LIGHT_GROUP=name)
    assert set(state(env, "s")) == {"state", "since", "label", "pid", "started"}


def test_no_group_without_the_variable(env):
    """Neither from the config file (that would group every session), nor from an empty variable, nor for a session on
    another machine (the environment there is the reader's)."""
    d = sdir(env)
    d.mkdir()
    (d / "config").write_text("AGENT_LIGHT_GROUP=all\n")
    hook(env, "done", {"session_id": "a"})
    hook(env, "done", {"session_id": "b"}, AGENT_LIGHT_GROUP="")
    hook(env, "done", {"session_id": "0a1b2c3d-herdr", "agent_light_machine": "box"}, AGENT_LIGHT_GROUP="g")
    assert ["group" in state(env, s) for s in ("a", "b", "0a1b2c3d-herdr")] == [False] * 3


# dead sessions: the agent's process, kept in the session's file

@pytest.fixture
def agents(env):
    """agents(env, event, sid, ...) starts a process that is no shell, runs the hook as its agent and stays; the
    Popen is returned once the hook is through."""
    started = []

    def start(e, event, sid, **extra):
        code = ("import subprocess, sys, time\n"
                "subprocess.run(['bash', sys.argv[1], sys.argv[2]], input=sys.argv[3].encode())\n"
                "print('ready', flush=True)\ntime.sleep(60)")
        p = subprocess.Popen([sys.executable, "-c", code, str(HOOK), event,
                              json.dumps({"session_id": sid, "cwd": "/x/y"})],
                             stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, env={**e, **extra})
        started.append(p)
        assert p.stdout.readline() == b"ready\n"
        return p

    yield start
    for p in started:
        p.kill()
        p.wait()
        p.stdout.close()


def kill(p):
    p.kill()
    p.wait()


def mark(env):
    sdir(env).mkdir(exist_ok=True)
    (sdir(env) / MARKER).write_text("x\n")


def rewrite(env, sid, **fields):
    """The session's file with other values, in the form hook.sh writes."""
    p = sdir(env) / f"{sid}.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), **fields}, separators=(",", ":")) + "\n")


def test_the_agent_is_the_first_ancestor_that_is_no_shell(env, tmp_path):
    script = tmp_path / "wrapper.sh"  # a shell under a name of its own
    script.write_text(f"#!/bin/sh\n/bin/sh -c 'bash \"{HOOK}\" working; :'\n:\n")
    script.chmod(0o755)
    r = subprocess.run([str(script)], input='{"session_id": "s"}', text=True, env=env, timeout=10)
    assert r.returncode == 0 and state(env, "s")["pid"] == os.getpid()


def test_dead_session_removed_and_its_push_taken_back(env, tmp_path, agents):
    e, log = push_env(env, tmp_path)
    mark(e)
    dead, alive = agents(e, "waiting", "dead"), agents(e, "waiting", "alive")
    assert state(e, "dead")["pid"] == dead.pid and state(e, "alive")["pid"] == alive.pid
    (sdir(e) / "old.json").write_text(f'{{"state":"waiting","since":{int(time.time())},"label":"no pid"}}\n')
    assert wait_for(lambda: sorted(lines(log)) == ["push cc-test-alive", "push cc-test-dead"])
    kill(dead)
    hook(e, "working", {"session_id": "s"})
    assert sorted(p.name for p in sdir(e).glob("*.json")) == ["alive.json", "old.json", "s.json"]
    assert wait_for(lambda: lines(log)[2:] == ["clear cc-test-dead"])
    assert not (sdir(e) / "dead.pushed").exists() and (sdir(e) / "alive.pushed").exists()


def test_pid_given_to_another_process_is_a_dead_session(env):
    mark(env)
    hook(env, "working", {"session_id": "a"})
    hook(env, "working", {"session_id": "b"})
    rewrite(env, "a", started="Wed Dec 3 08:05:09 2025" if sys.platform == "darwin" else "1")
    hook(env, "working", {"session_id": "s"})
    assert state(env, "a") is None and state(env, "b")["pid"] == os.getpid()


def test_others_files_kept_in_an_unmarked_dir(env, agents):
    kill(agents(env, "waiting", "dead"))
    hook(env, "working", {"session_id": "s"})
    assert state(env, "dead")["state"] == "waiting"


def test_resumed_after_a_crash_is_a_new_stretch(env, agents):
    """The same session id in a new process, in the state the crash left: written anew, or it would stay dead."""
    kill(agents(env, "working", "s"))
    rewrite(env, "s", since=1000000000)
    hook(env, "working", {"session_id": "s"})
    assert state(env, "s")["pid"] == os.getpid() and state(env, "s")["since"] > 1000000000


def test_same_state_from_another_process(env, tmp_path, agents):
    """One session open in two live processes: the file is the last one's, in the same stretch with its one push, and
    the first one's end does not end it."""
    e, log = push_env(env, tmp_path)
    mark(e)
    first = agents(e, "waiting", "s")
    since = int(time.time()) - 100
    assert wait_for(lambda: lines(log) == ["push cc-test-s"])
    rewrite(e, "s", since=since)
    second = agents(e, "waiting", "s")
    assert (state(e, "s")["pid"], state(e, "s")["since"]) == (second.pid, since)
    kill(first)
    hook(e, "working", {"session_id": "other"})
    assert state(e, "s")["state"] == "waiting"
    time.sleep(1.2)
    assert lines(log) == ["push cc-test-s"]


def test_same_state_adds_a_pid_that_was_missing(env):
    hook(env, "working", {"session_id": "s"})
    p = sdir(env) / "s.json"
    p.write_text('{"state":"working","since":1000000000,"label":"y"}\n')
    hook(env, "working", {"session_id": "s"})
    assert (state(env, "s")["pid"], state(env, "s")["since"]) == (os.getpid(), 1000000000)


@pytest.mark.parametrize("newer", [False, True])
def test_file_written_during_the_clean_up_is_kept(env, agents, newer):
    """The session is resumed between the look at its file and the removal; with `newer`, it changes its state once
    more while the clean-up has the file."""
    mark(env)
    kill(agents(env, "waiting", "dead"))
    f = sdir(env) / "dead.json"
    resumed = f'{{"state":"working","since":{int(time.time())},"pid":{os.getpid()},"started":"x","label":"y"}}'
    after = resumed.replace("working", "done")
    stand_in(env, "mv", f"""for a; do
  case "$a" in */dead.json) src=1 ;; */.dead.gone.*) [ -z "$src" ] || aside=1 ;; esac
done
[ -z "$aside" ] || printf '%s\\n' '{resumed}' > '{f}'
/bin/mv "$@"
[ -z "$aside" ] || [ -z '{newer or ""}' ] || printf '%s\\n' '{after}' > '{f}'""")
    hook(env, "working", {"session_id": "s"})
    assert f.read_text() == (after if newer else resumed) + "\n"
    assert [p.name for p in sdir(env).iterdir() if p.name.startswith(".")] == [MARKER]


def test_agent_that_dies_while_its_hook_runs(env):
    """Its process is looked up before the input is read, so the file has it, and the next hook call removes it."""
    mark(env)
    code = ("import subprocess, sys, time\nsubprocess.Popen(['bash', sys.argv[1], 'waiting'])\ntime.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(HOOK)], stdin=subprocess.PIPE, env=env)
    try:
        assert wait_for(lambda: any("agent" in f.read_text() for f in sdir(env).glob(".look.tmp.*")))
        kill(p)
        p.stdin.write(b'{"session_id": "dead", "cwd": "/x/y"}')
    finally:
        p.kill()
        p.stdin.close()
    assert wait_for(lambda: state(env, "dead"))
    assert state(env, "dead")["pid"] == p.pid
    hook(env, "working", {"session_id": "s"})
    assert state(env, "dead") is None


def test_no_push_for_a_dead_session(env, tmp_path, agents):
    e, log = push_env(env, tmp_path)
    p = agents(e, "waiting", "dead")
    hook(e, "waiting", {"session_id": "alive"})
    kill(p)
    assert wait_for(lambda: lines(log) == ["push cc-test-alive"])
    time.sleep(1)
    assert len(lines(log)) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="ps is used on macOS only")
def test_nobody_is_dead_when_ps_does_not_answer(env, agents):
    mark(env)
    kill(agents(env, "waiting", "dead"))
    stand_in(env, "ps", "exit 1")
    hook(env, "working", {"session_id": "s", "cwd": "/x/y"})
    assert state(env, "dead")["state"] == "waiting"
    assert set(state(env, "s")) == {"state", "since", "label"}  # and a session without a pid is as good as before


@pytest.mark.skipif(sys.platform != "darwin", reason="ps is used on macOS only")
def test_ps_that_hangs(env, tmp_path, agents):
    """All lookups of one call together get about 1 s, then the ps is ended and it is as if it had failed."""
    mark(env)
    kill(agents(env, "waiting", "dead"))
    pids = tmp_path / "ps-pids"
    stand_in(env, "ps", f"echo $$ >> '{pids}'\nexec sleep 20")
    hook(env, "working", {"session_id": "s", "cwd": "/x/y"}, limit=3)
    hook(env, "working", {"session_id": "s", "cwd": "/x/y"}, limit=3)
    assert state(env, "dead")["state"] == "waiting"
    assert set(state(env, "s")) == {"state", "since", "label"}
    assert len(lines(pids)) == 2  # one each, not one more per ancestor
    for pid in lines(pids):
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)
    assert [p.name for p in sdir(env).iterdir() if p.name.startswith(".")] == [MARKER]


@pytest.mark.skipif(sys.platform != "darwin", reason="ps is used on macOS only")
def test_slow_ps_calls_share_one_limit(env, tmp_path):
    """Three shells above the hook, so four lookups of 0.7 s each."""
    stand_in(env, "ps", "sleep 0.7\nexec /bin/ps \"$@\"")
    cmd = f"bash '{HOOK}' working; :"
    for i in range(3):
        (tmp_path / f"w{i}.sh").write_text(cmd + "\n")
        cmd = f"sh '{tmp_path}/w{i}.sh'; :"
    t = time.monotonic()
    subprocess.run(["sh", "-c", cmd], input='{"session_id": "s"}', text=True, env=env, timeout=10)
    assert time.monotonic() - t < 2.6 and set(state(env, "s")) == {"state", "since", "label"}


@pytest.mark.skipif(sys.platform != "darwin", reason="ps is used on macOS only")
def test_nobody_is_dead_when_ps_stops_halfway(env):
    """An answer that is cut off names this script's own process, but not all others."""
    mark(env)
    hook(env, "waiting", {"session_id": "alive"})
    stand_in(env, "ps", "/bin/ps \"$@\" | grep -v pytest | grep -v '^ *" + str(os.getpid()) + " '\nkill -9 $$")
    hook(env, "working", {"session_id": "s"})
    assert state(env, "alive")["state"] == "waiting"


# the herdr reader (herdr.py): a stand-in herdr first on PATH answers from files; the reader feeds hook.sh

@pytest.fixture
def remote(env, tmp_path):
    """env with AGENT_LIGHT_HERDR=remote and a stand-in herdr. The stand-in logs each call to herdr-calls.txt and
    answers `machine list --json` from machines.json and `--machine <id> agent list` from agents-<id>.json in its dir;
    a file fail-<id> there makes that call exit 1, sleep-<id> makes it hang. One machine: `box`, id m1."""
    d = tmp_path / "herdr"
    d.mkdir()
    calls = tmp_path / "herdr-calls.txt"
    fake = stand_in(env, "herdr", f"""echo "$*" >> '{calls}'
d='{d}'
if [ "$1 $2 $3" = "machine list --json" ]; then cat "$d/machines.json"; exit $?; fi
if [ "$1" = "--machine" ] && [ "$3 $4" = "agent list" ]; then
  if [ -e "$d/fail-$2" ]; then echo '{{"error":{{"code":"connection_failed","message":"no route"}}}}' >&2; exit 1; fi
  if [ -e "$d/sleep-$2" ]; then sleep 29.5; fi
  cat "$d/agents-$2.json"; exit $?
fi
exit 2""")
    e = {**env, "AGENT_LIGHT_HERDR": "remote", "AGENT_LIGHT_HERDR_BIN": str(fake), "FAKE_HERDR": str(d)}
    set_machines(e, ("m1", "box"))
    set_agents(e, "m1")
    return e


def set_machines(e, *machines):
    """(id, label) or (id, label, enabled)"""
    (Path(e["FAKE_HERDR"]) / "machines.json").write_text(json.dumps(
        [{"id": m[0], "label": m[1], "target": m[1], "session": "default", "enabled": m[2] if len(m) > 2 else True,
          "selected": False} for m in machines]))


def set_agents(e, mid, *agents):
    """agents: (pane, status) or (pane, status, cwd, state_change_seq, completion_seq), in herdr's answer shape"""
    items = []
    for a in agents:
        pane, status, cwd, seq, done = (*a, "/home/u/dev/my-project", 1, None) if len(a) == 2 else a
        item = {"agent": "claude", "agent_status": status, "cwd": cwd, "pane_id": pane, "tab_id": "w1:t1",
                "workspace_id": "w1", "terminal_id": "term_1", "state_change_seq": seq, "revision": 2, "focused": False,
                "terminal_title_stripped": "Claude Code"}
        if done is not None:
            item["completion_seq"] = done
        items.append(item)
    (Path(e["FAKE_HERDR"]) / f"agents-{mid}.json").write_text(
        json.dumps({"id": "cli:agent:list", "result": {"agents": items, "type": "agent_list"}}))


def herdr_calls(tmp_path):
    p = tmp_path / "herdr-calls.txt"
    return p.read_text().splitlines() if p.exists() else []


def reader(e, *args):
    """One run of herdr.py: it prints nothing and exits 0."""
    r = subprocess.run([PY, "-I", str(READER), *args], capture_output=True, text=True, env=e, timeout=60)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    return r


def rsid(mid, pane):
    """herdr.py's session id for a pane of a machine"""
    return hashlib.sha1(f"{mid}\n{pane}".encode()).hexdigest()[:8] + "-herdr"


def rstate(e, pane, mid="m1"):
    s = state(e, rsid(mid, pane))
    return s and s["state"]


def backdate(e, pane, seconds=100, mid="m1"):
    """The session's since moved back, as if its state had begun earlier."""
    p = sdir(e) / f"{rsid(mid, pane)}.json"
    s = json.loads(p.read_text())
    s["since"] -= seconds
    p.write_text(json.dumps(s, separators=(",", ":")) + "\n")
    return s["since"]


def herdr_log(e):
    p = sdir(e) / "herdr.log"
    return p.read_text() if p.exists() else ""


def test_herdr_states(remote):
    set_agents(remote, "m1", ("w1:p1", "working"), ("w1:p2", "blocked", "/home/u/dev/api", 1, None),
               ("w1:p3", "done", "/home/u/notes/", 3, 3), ("w1:p4", "idle"), ("w1:p5", "unknown"))
    reader(remote)
    assert [rstate(remote, f"w1:p{i}") for i in range(1, 6)] == ["working", "waiting", "done", None, None]
    assert state(remote, rsid("m1", "w1:p2"))["label"] == "api" and state(remote, rsid("m1", "w1:p3"))["label"] == "notes"
    assert {state(remote, rsid("m1", f"w1:p{i}"))["machine"] for i in (1, 2, 3)} == {"box"}
    since3 = backdate(remote, "w1:p3")
    # idle after working is done; idle that never worked is not shown; done seen (idle) stays done, its since kept
    set_agents(remote, "m1", ("w1:p1", "idle"), ("w1:p2", "working"), ("w1:p3", "idle", "/home/u/notes", 4, 3),
               ("w1:p4", "idle"), ("w1:p5", "idle"))
    reader(remote)
    assert [rstate(remote, f"w1:p{i}") for i in range(1, 6)] == ["done", "working", "done", None, None]
    assert state(remote, rsid("m1", "w1:p3"))["since"] == since3
    # unknown is not shown, also after it was
    set_agents(remote, "m1", ("w1:p1", "unknown"), ("w1:p2", "blocked"), ("w1:p3", "idle", "/home/u/notes", 4, 3))
    reader(remote)
    assert [rstate(remote, f"w1:p{i}") for i in range(1, 4)] == [None, "waiting", "done"]


def test_herdr_any_agent_name(remote):
    """Every agent herdr lists is a session, whatever it calls itself: `claude`, `claude-max` (a Claude Code pane
    that reports itself under an account's name), another agent, or no name at all."""
    items = [{"agent": name, "agent_status": "working", "cwd": f"/home/u/dev/p{i}", "pane_id": f"w1:p{i}",
              "state_change_seq": 1} for i, name in enumerate(["claude", "claude-max", "claude-pro", "codex"])]
    items.append({"agent_status": "blocked", "cwd": "/home/u/dev/p4", "pane_id": "w1:p4", "state_change_seq": 1})
    (Path(remote["FAKE_HERDR"]) / "agents-m1.json").write_text(
        json.dumps({"result": {"agents": items, "type": "agent_list"}}))
    reader(remote)
    assert [rstate(remote, f"w1:p{i}") for i in range(5)] == ["working"] * 4 + ["waiting"]
    assert state(remote, rsid("m1", "w1:p1"))["label"] == "p1"  # claude-max


def test_herdr_turns_between_two_polls(remote):
    """What happened between two polls, told by herdr's counters: a turn that finished, a question asked again."""
    set_agents(remote, "m1", ("w1:p1", "idle", "/a/one", 2, None), ("w1:p2", "done", "/a/two", 7, 7),
               ("w1:p3", "blocked", "/a/three", 3, None))
    reader(remote)
    assert [rstate(remote, p) for p in ("w1:p1", "w1:p2", "w1:p3")] == [None, "done", "waiting"]
    old2, old3 = backdate(remote, "w1:p2"), backdate(remote, "w1:p3")
    set_agents(remote, "m1", ("w1:p1", "idle", "/a/one", 4, 4), ("w1:p2", "done", "/a/two", 9, 9),
               ("w1:p3", "blocked", "/a/three", 5, None))
    reader(remote)
    assert rstate(remote, "w1:p1") == "done"  # it worked in between: idle is done now
    for p, old in (("w1:p2", old2), ("w1:p3", old3)):  # a new stretch each
        assert state(remote, rsid("m1", p))["since"] > old + 50
    old3 = backdate(remote, "w1:p3")
    reader(remote)  # nothing moved: nothing changes
    assert state(remote, rsid("m1", "w1:p3"))["since"] == old3


def test_herdr_pane_gone_is_ended(remote, tmp_path):
    e, log = push_env(remote, tmp_path)
    set_agents(e, "m1", ("w1:p1", "blocked"), ("w1:p2", "working"))
    reader(e)
    key = f"cc-test-{rsid('m1', 'w1:p1')[:8]}"
    assert wait_for(lambda: lines(log) == [f"push {key}"])
    set_agents(e, "m1", ("w1:p2", "working"))
    reader(e)
    assert rstate(e, "w1:p1") is None and rstate(e, "w1:p2") == "working"
    assert wait_for(lambda: lines(log) == [f"push {key}", f"clear {key}"])
    assert "w1:p1" not in json.loads((sdir(e) / "herdr.state").read_text())["machines"]["m1"]["panes"]


def test_herdr_push_once_with_the_folder_name_then_clear(remote, tmp_path):
    e, log = placeholder_env(remote, tmp_path, AGENT_LIGHT_PUSH_AFTER_WAITING="1")
    set_agents(e, "m1", ("w1:p1", "blocked", "/home/u/dev/a'; touch pwned; '", 3, None))
    reader(e, "poll")
    key = f"cc-test-{rsid('m1', 'w1:p1')[:8]}"
    assert lines(log) == []  # not before the delay
    assert wait_for(lambda: lines(log) == [f"{key}|Needs input|a-touch-pwned-|1|"])
    reader(e)  # still blocked: no second push
    time.sleep(1.5)
    assert len(lines(log)) == 1
    set_agents(e, "m1", ("w1:p1", "working", "/home/u/dev/a'; touch pwned; '", 4, None))
    reader(e)
    assert wait_for(lambda: lines(log)[1:] == [f"clear {key}"])
    assert not (tmp_path / "pwned").exists() and not Path("pwned").exists()


def test_herdr_unreachable_machine_dropped_after_the_grace(remote, tmp_path):
    e = {**remote, "AGENT_LIGHT_HERDR_GRACE": "2"}
    set_agents(e, "m1", ("w1:p1", "working"))
    reader(e)
    before = (sdir(e) / f"{rsid('m1', 'w1:p1')}.json").read_bytes()
    t = time.time()
    (tmp_path / "herdr/fail-m1").touch()
    reader(e)
    reader(e)  # missed twice within the grace: kept as it was, logged once
    assert (sdir(e) / f"{rsid('m1', 'w1:p1')}.json").read_bytes() == before
    assert herdr_log(e).count("box: exit 1") == 1 and "connection_failed" in herdr_log(e)
    time.sleep(max(0.0, t + 2.2 - time.time()))
    reader(e)
    assert rstate(e, "w1:p1") is None and "box: no answer for 2 s" in herdr_log(e)
    (tmp_path / "herdr/fail-m1").unlink()
    reader(e)
    assert rstate(e, "w1:p1") == "working" and "box: answering again" in herdr_log(e)


def test_herdr_timeout_kills_the_call(remote, tmp_path):
    e = {**remote, "AGENT_LIGHT_HERDR_TIMEOUT": "1"}
    set_agents(e, "m1", ("w1:p1", "working"))
    reader(e)
    (tmp_path / "herdr/sleep-m1").touch()
    t = time.monotonic()
    reader(e)
    assert time.monotonic() - t < 4
    assert rstate(e, "w1:p1") == "working" and "box: no answer within 1 s" in herdr_log(e)
    assert "sleep 29.5" not in _processes()  # the stand-in's whole group went


def test_herdr_missing(remote):
    e = {**remote, "AGENT_LIGHT_HERDR_GRACE": "0"}
    set_agents(e, "m1", ("w1:p1", "blocked"), ("w1:p2", "working"))
    reader(e)
    assert rstate(e, "w1:p2") == "working"
    gone = {**e, "AGENT_LIGHT_HERDR_BIN": str(sdir(e) / "no-herdr-here")}
    reader(gone)
    reader(gone)
    assert rstate(e, "w1:p2") is None  # no grace: dropped at once
    assert herdr_log(e).count("herdr not found") == 1


def test_herdr_found_on_path(remote, tmp_path):
    e = {k: v for k, v in remote.items() if k != "AGENT_LIGHT_HERDR_BIN"}
    set_agents(e, "m1", ("w1:p1", "working"))
    reader(e)
    assert herdr_calls(tmp_path) == ["machine list --json", "--machine m1 agent list"]
    assert rstate(e, "w1:p1") == "working"


@pytest.mark.parametrize("answer", ["not json", "", "[]", '{"result": {}}', '{"result": {"agents": [1]}}',
                                    '{"result": {"agents": [{"pane_id": "w1:p1"}]}}',
                                    '{"result": {"agents": [{"pane_id": "", "agent_status": "idle"}]}}',
                                    '{"error": {"code": "x"}}', "machines: {", 'machines: [{"label": "box"}]'])
def test_herdr_malformed_answer_changes_nothing(remote, answer):
    set_agents(remote, "m1", ("w1:p1", "working"), ("w1:p2", "blocked"))
    reader(remote)
    files = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sdir(remote).glob("*.json")}
    panes = json.loads((sdir(remote) / "herdr.state").read_text())["machines"]["m1"]["panes"]
    target = "machines.json" if answer.startswith("machines: ") else "agents-m1.json"
    (Path(remote["FAKE_HERDR"]) / target).write_text(answer.replace("machines: ", "", 1))
    time.sleep(0.05)
    reader(remote)
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sdir(remote).glob("*.json")} == files
    assert json.loads((sdir(remote) / "herdr.state").read_text())["machines"]["m1"]["panes"] == panes
    assert "not a list of machines" in herdr_log(remote) or "not an agent list" in herdr_log(remote)


def test_herdr_off_reads_nothing(remote, tmp_path):
    for off in ({"AGENT_LIGHT_HERDR": "off"}, {"AGENT_LIGHT_HERDR": ""}, {"AGENT_LIGHT_HERDR": "Remote"}):
        reader({**remote, **off})
        reader({**remote, **off}, "stop")
    unset = {k: v for k, v in remote.items() if k != "AGENT_LIGHT_HERDR"}
    reader(unset)
    assert herdr_calls(tmp_path) == [] and not sdir(remote).exists()  # nothing called, nothing written
    # the environment wins over the file
    sdir(remote).mkdir()
    (sdir(remote) / "config").write_text("AGENT_LIGHT_HERDR=remote\n")
    reader({**remote, "AGENT_LIGHT_HERDR": "off"})
    assert herdr_calls(tmp_path) == [] and sorted(p.name for p in sdir(remote).iterdir()) == ["config"]
    # switched off after a run: what it showed is ended, still without a call
    set_agents(remote, "m1", ("w1:p1", "working"))
    reader(unset)  # remote, from the file
    assert rstate(remote, "w1:p1") == "working" and len(herdr_calls(tmp_path)) == 2
    reader({**remote, "AGENT_LIGHT_HERDR": "off"})
    assert rstate(remote, "w1:p1") is None and not (sdir(remote) / "herdr.state").exists()
    assert len(herdr_calls(tmp_path)) == 2


def test_herdr_stop_ends_all_and_takes_the_pushes_back(remote, tmp_path):
    e, log = push_env(remote, tmp_path)
    set_agents(e, "m1", ("w1:p1", "blocked"), ("w1:p2", "done"), ("w1:p3", "working"))
    reader(e)
    assert wait_for(lambda: len(lines(log)) == 2)
    calls = len(herdr_calls(tmp_path))
    reader(e, "stop")
    assert not list(sdir(e).glob("*.json")) and not (sdir(e) / "herdr.state").exists()
    assert wait_for(lambda: sorted(lines(log)[2:]) == sorted(f"clear cc-test-{rsid('m1', p)[:8]}" for p in
                                                             ("w1:p1", "w1:p2")))
    assert len(herdr_calls(tmp_path)) == calls and "stopped: 3 remote session(s) ended" in herdr_log(e)
    reader(e, "stop")
    time.sleep(0.3)
    assert len(lines(log)) == 4


def test_herdr_which_machines(remote, tmp_path):
    set_machines(remote, ("m1", "box"), ("m2", "Build machine"), ("m3", "old", False))
    set_agents(remote, "m1", ("w1:p1", "working"))
    set_agents(remote, "m2", ("w1:p1", "blocked", "/srv/my-project", 1, None))
    reader(remote)
    assert sorted(herdr_calls(tmp_path)[1:]) == ["--machine m1 agent list", "--machine m2 agent list"]  # not m3
    assert rstate(remote, "w1:p1", "m2") == "waiting" and state(remote, rsid("m2", "w1:p1"))["machine"] == "Build machine"
    assert rsid("m1", "w1:p1") != rsid("m2", "w1:p1")  # the same pane id on two machines: two sessions
    # a list of labels or ids: a machine left out is ended at once, not after the grace
    reader({**remote, "AGENT_LIGHT_HERDR_MACHINES": " Build machine "})
    assert herdr_calls(tmp_path)[-1] == "--machine m2 agent list"
    assert rstate(remote, "w1:p1") is None and rstate(remote, "w1:p1", "m2") == "waiting"
    assert "box: no longer read" in herdr_log(remote)
    reader({**remote, "AGENT_LIGHT_HERDR_MACHINES": "m1,Build machine,nope"})
    assert rstate(remote, "w1:p1") == "working" and rstate(remote, "w1:p1", "m2") == "waiting"


def test_herdr_lost_memory_drops_what_it_cannot_account_for(remote, tmp_path):
    set_agents(remote, "m1", ("w1:p1", "working"), ("w1:p2", "blocked"))
    reader(remote)
    (sdir(remote) / "herdr.state").write_text("{not json")
    (tmp_path / "herdr/fail-m1").touch()
    reader(remote)
    assert not list(sdir(remote).glob("*-herdr.json"))


def test_herdr_never_asks(remote, tmp_path):
    """herdr runs without stdin and without a terminal, ssh told never to ask: an auth prompt fails instead."""
    seen = tmp_path / "seen.txt"
    fake = stand_in(remote, "herdr-asks", "\n".join([
        "{ [ -t 0 ] && echo stdin-tty || echo stdin-no-tty",
        "  ( : </dev/tty ) 2>/dev/null && echo has-tty || echo no-tty",
        f"  echo \"askpass=$SSH_ASKPASS_REQUIRE\"; }} >> '{seen}'",
        f"exec '{remote['AGENT_LIGHT_HERDR_BIN']}' \"$@\""]))
    reader({**remote, "AGENT_LIGHT_HERDR_BIN": str(fake)})
    assert seen.read_text().splitlines() == ["stdin-no-tty", "no-tty", "askpass=never"] * 2


def test_herdr_runs_apart(remote, tmp_path):
    """A poll while another holds the lock does nothing; a stop waits for it."""
    import fcntl
    set_agents(remote, "m1", ("w1:p1", "working"))
    reader(remote)
    with open(sdir(remote) / "herdr.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        set_agents(remote, "m1", ("w1:p1", "blocked"))
        reader(remote)
        assert rstate(remote, "w1:p1") == "working"
        stop = subprocess.Popen([PY, "-I", str(READER), "stop"], env=remote)
        time.sleep(0.5)
        assert stop.poll() is None and rstate(remote, "w1:p1") == "working"
    assert stop.wait(timeout=10) == 0 and rstate(remote, "w1:p1") is None


def test_herdr_log_is_capped(remote):
    d = sdir(remote)
    d.mkdir()
    (d / "herdr.log").write_text("line\n" * 20000)
    reader({**remote, "AGENT_LIGHT_HERDR_BIN": str(d / "nope")})
    assert (d / "herdr.log").stat().st_size < 65536 and "herdr not found" in herdr_log(remote)


def test_herdr_state_dir_stays_private(remote):
    set_agents(remote, "m1", ("w1:p1", "working"))
    r = subprocess.run([PY, "-I", str(READER)], env=remote, timeout=60, umask=0o022)
    assert r.returncode == 0
    d = sdir(remote)
    assert d.stat().st_mode & 0o777 == 0o700
    for name in ("herdr.state", "herdr.lock", f"{rsid('m1', 'w1:p1')}.json"):
        assert (d / name).stat().st_mode & 0o777 == 0o600, name
    assert not [p.name for p in d.iterdir() if ".tmp." in p.name]  # herdr's output files are gone


# installer and uninstaller: the settings merge (--settings-only), the hook copy, config and state dir (--no-app);
# never a build or a LaunchAgent

def run(env, script, *args):
    return subprocess.run(["bash", str(ROOT / script), *args], capture_output=True, text=True, env=env, timeout=30)


def install(env, *args, script="install.sh"):
    r = run(env, script, "--settings-only", *args)
    assert r.returncode == 0, r.stderr
    return r


def install_no_app(env, *args):
    r = run(env, "install.sh", "--no-app", *(args or ("--claude-dir", f"{env['HOME']}/.claude-t")))
    assert r.returncode == 0, r.stderr
    return r


def uninstall(env, *args):
    r = run(env, "uninstall.sh", *args)
    assert r.returncode == 0, r.stderr
    return r


def cmd(env, arg):
    return f"{env['AGENT_LIGHT_DIR']}/hook.sh {arg}"


def test_install_into_empty_dir(env, tmp_path):
    claude = tmp_path / "home/.claude-x"
    install(env, "--claude-dir", str(claude))
    data = json.loads((claude / "settings.json").read_text())
    want = {"UserPromptSubmit": "working", "PostToolUse": "working", "Notification": "waiting", "Stop": "done",
            "SessionEnd": "end"}
    ask = {"matcher": "permission_prompt|elicitation_dialog"}  # the idle notification never turns green into red
    assert data == {"hooks": {e: [{**(ask if e == "Notification" else {}),
                                   "hooks": [{"type": "command", "command": cmd(env, a)}]}] for e, a in want.items()}}
    assert not list(claude.glob("*.bak"))  # nothing to back up
    assert (claude / "settings.json").stat().st_mode & 0o777 == 0o600


def test_install_default_dir_is_home_claude(env, tmp_path):
    install(env)
    assert "Stop" in json.loads((tmp_path / "home/.claude/settings.json").read_text())["hooks"]


def test_claude_config_dir_is_the_default_when_set(env, tmp_path):
    cfg = tmp_path / "cfg"
    e = {**env, "CLAUDE_CONFIG_DIR": str(cfg)}
    install(e)
    assert "Stop" in json.loads((cfg / "settings.json").read_text())["hooks"]
    assert not (tmp_path / "home/.claude").exists()
    install(e, script="uninstall.sh")
    assert json.loads((cfg / "settings.json").read_text()) == {}


EXISTING = {
    "model": "opus",
    "permissions": {"allow": ["Bash(ls:*)"], "deny": []},
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "afplay /System/Library/Sounds/Glass.aiff"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}],
        "Notification": [{"matcher": "permission_prompt", "hooks": [{"type": "command", "command": "say hi"}]}],
    },
    "env": {"X": "ü", "N": 1.5},
    "statusLine": {"type": "command", "command": "x"},
}


def test_merge_keeps_everything_else_idempotent_and_uninstall_restores(env, tmp_path):
    a, b = tmp_path / "home/.claude", tmp_path / "home/.claude-b"
    a.mkdir()
    (a / "settings.json").write_text(json.dumps(EXISTING, indent=4, ensure_ascii=False))
    (a / "settings.json").chmod(0o644)
    install(env, "--claude-dir", str(a), "--claude-dir", str(b))
    data = json.loads((a / "settings.json").read_text())
    assert list(data) == list(EXISTING) and {k: data[k] for k in data if k != "hooks"} == \
        {k: EXISTING[k] for k in EXISTING if k != "hooks"}
    assert data["hooks"]["Stop"][0] == EXISTING["hooks"]["Stop"][0] and len(data["hooks"]["Stop"]) == 2
    assert data["hooks"]["PreToolUse"] == EXISTING["hooks"]["PreToolUse"]
    assert data["hooks"]["Notification"][1] == {"matcher": "permission_prompt|elicitation_dialog",
                                                "hooks": [{"type": "command", "command": cmd(env, "waiting")}]}
    backups = list(a.glob("settings.json.agent-light-*.bak"))
    assert len(backups) == 1 and json.loads(backups[0].read_text()) == EXISTING
    assert (a / "settings.json").stat().st_mode & 0o777 == 0o644
    assert json.loads((b / "settings.json").read_text())["hooks"]["SessionEnd"][0]["hooks"][0]["command"] == cmd(env, "end")
    # second run: nothing added, no new backup
    before = (a / "settings.json").read_bytes()
    r = install(env, "--claude-dir", str(a))
    assert "unchanged" in r.stdout and (a / "settings.json").read_bytes() == before
    assert len(list(a.glob("*.bak"))) == 1
    # uninstall, likely within the same second: the previous hook lists come back, empty ones it made go, and the
    # second backup gets a name of its own
    install(env, "--claude-dir", str(a), "--claude-dir", str(b), script="uninstall.sh")
    assert json.loads((a / "settings.json").read_text()) == EXISTING
    assert json.loads((b / "settings.json").read_text()) == {}
    assert len(list(a.glob("*.bak"))) == 2
    install(env, "--claude-dir", str(a), script="uninstall.sh")  # again: no change
    assert len(list(a.glob("*.bak"))) == 2


def test_backup_never_overwrites_a_file(env, tmp_path):
    """Every backup name the next seconds could give is taken, by an older backup or by a link to a file that must
    not change: the merge takes a free name with a counter and leaves them all as they were."""
    a = tmp_path / "home/.claude"
    a.mkdir()
    (a / "settings.json").write_text('{"model": "opus"}')
    victim = tmp_path / "victim"
    victim.write_text("keep")
    now, taken = time.time(), []
    for dt in range(-1, 8):
        p = a / f"settings.json.agent-light-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now + dt))}.bak"
        if dt % 2:
            p.symlink_to(victim)
        else:
            p.write_text("older backup")
        taken.append(p)
    install(env, "--claude-dir", str(a))
    assert victim.read_text() == "keep"
    assert all(p.is_symlink() or p.read_text() == "older backup" for p in taken)
    new = [p for p in a.glob("*.bak") if p not in taken]
    assert len(new) == 1 and new[0].name.endswith("-1.bak") and new[0].read_text() == '{"model": "opus"}'


def test_merge_through_symlink_and_bad_json(env, tmp_path):
    real, link = tmp_path / "dotfiles/settings.json", tmp_path / "home/.claude/settings.json"
    real.parent.mkdir()
    link.parent.mkdir()
    real.write_text("{}")
    link.symlink_to(real)
    install(env, "--claude-dir", str(link.parent))
    assert link.is_symlink() and "Stop" in json.loads(real.read_text())["hooks"]
    bad = tmp_path / "home/.claude-bad"
    bad.mkdir()
    (bad / "settings.json").write_text("{not json")
    r = run(env, "install.sh", "--settings-only", "--claude-dir", str(bad))
    assert r.returncode != 0 and "not changed" in r.stderr and (bad / "settings.json").read_text() == "{not json"


def test_print_writes_nothing(env, tmp_path):
    r = install(env, "--print")
    block = json.loads(r.stdout)
    assert list(block["hooks"]) == ["UserPromptSubmit", "PostToolUse", "Notification", "Stop", "SessionEnd"]
    assert not (tmp_path / "home/.claude").exists()


def test_plist_cannot_be_broken_by_the_path(env, tmp_path):
    odd = tmp_path / "a&b<c>\"d'e ]]>"
    r = run({**env, "AGENT_LIGHT_DIR": str(odd)}, "install.sh", "--print-plist")
    assert r.returncode == 0, r.stderr
    assert plistlib.loads(r.stdout.encode()) == {
        "Label": "io.github.agent-light", "ProgramArguments": [f"{odd}/AgentLight"],
        "EnvironmentVariables": {"AGENT_LIGHT_DIR": str(odd)}, "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False}, "ProcessType": "Interactive", "StandardErrorPath": f"{odd}/app.log"}
    assert not odd.exists() and not (tmp_path / "home/Library").exists()
    if shutil.which("plutil"):
        f = tmp_path / "agent.plist"
        f.write_text(r.stdout)
        assert subprocess.run(["plutil", "-lint", str(f)], capture_output=True).returncode == 0


def test_scripts_parse():
    for s in SCRIPTS:
        subprocess.run(["bash", "-n", str(ROOT / s)], check=True)


def test_scripts_executable():
    # git keeps the working tree's bit; committed as 100644 they would not run
    for s in (*SCRIPTS, "herdr.py"):
        assert (ROOT / s).stat().st_mode & 0o111 == 0o111, s


@pytest.mark.parametrize("script,first,last", [("install.sh", "# Agent light installer", "# Linux:"),
                                               ("uninstall.sh", "# Agent light uninstaller", "#   --no-app")])
def test_help_is_the_header(env, script, first, last):
    r = run(env, script, "--help")
    out = r.stdout.splitlines()
    assert r.returncode == 0 and out[0].startswith(first) and out[-1].startswith(last)
    assert all(ln.startswith("#") for ln in out)


def test_default_config_sends_nothing(env, tmp_path):
    r = install_no_app(env)
    d = sdir(env)
    text = (d / "config").read_text()
    assert f"config: {d}/config written (no push command set)" in r.stdout
    active = [ln for ln in text.splitlines() if not ln.startswith("#")]
    assert active == ["AGENT_LIGHT_PUSH_CMD=", "AGENT_LIGHT_CLEAR_CMD="]
    for commented in ("# AGENT_LIGHT_PUSH_AFTER_WAITING=300", "# AGENT_LIGHT_PUSH_AFTER_DONE=600",
                      "# AGENT_LIGHT_KEY=cc-mymac"):
        assert commented in text.splitlines()
    assert (d / "config").stat().st_mode & 0o777 == 0o600
    assert (d / "hook.sh").read_bytes() == HOOK.read_bytes() and os.access(d / "hook.sh", os.X_OK)
    assert (d / "herdr.py").read_bytes() == READER.read_bytes()
    for commented in ("# AGENT_LIGHT_HERDR=remote", "# AGENT_LIGHT_HERDR_INTERVAL=5", "# AGENT_LIGHT_HERDR_MACHINES=box"):
        assert commented in text.splitlines()  # off unless switched on
    assert not (d / "AgentLight").exists()
    # through the hook, with short delays: nothing runs, nothing is claimed
    calls = tmp_path / "calls.txt"
    for name in ("ssh", "osascript", "curl"):
        stand_in(env, name, f"echo {name} \"$@\" >> '{calls}'")
    e = {k: v for k, v in env.items() if k not in ("AGENT_LIGHT_PUSH_CMD", "AGENT_LIGHT_CLEAR_CMD")}
    hook({**e, "AGENT_LIGHT_PUSH_AFTER": "1"}, "waiting", {"session_id": "w", "cwd": "/x/proj"})
    hook({**e, "AGENT_LIGHT_PUSH_AFTER": "1"}, "done", {"session_id": "d", "cwd": "/x/proj"})
    time.sleep(1.8)
    assert not calls.exists() and not list(d.glob("*.pushed"))
    assert state(env, "w")["state"] == "waiting"


def uncomment(d, prefix):
    """The default config with the example lines that start with `prefix` uncommented in place."""
    text = (d / "config").read_text()
    changed = re.sub(rf"^# ({re.escape(prefix)})", r"\1", text, flags=re.M)
    assert changed != text
    (d / "config").write_text(changed)


def test_remote_example_through_the_hook(env, tmp_path):
    """The ssh example as the hook runs it, with ssh replaced by a stand-in that runs the remote line in a second
    shell, as sshd does: each placeholder lands as one argument, and a hostile folder name runs nothing."""
    install_no_app(env)
    d = sdir(env)
    uncomment(d, "AGENT_LIGHT_PUSH_CMD=ssh ")
    uncomment(d, "AGENT_LIGHT_CLEAR_CMD=ssh ")
    args = tmp_path / "args.txt"
    # the stand-in drops ssh's options and host, then hands the rest to sh -c with `notify` defined
    stand_in(env, "ssh", "shift 5\n"
             f"exec /bin/sh -c 'notify() {{ printf \"%s\\n\" \"$@\" -- >> \"{args}\"; }}; '\"$1\"")
    e = {k: v for k, v in env.items() if k not in ("AGENT_LIGHT_PUSH_CMD", "AGENT_LIGHT_CLEAR_CMD")}
    e["AGENT_LIGHT_PUSH_AFTER_WAITING"] = "1"
    hook(e, "waiting", {"session_id": "abcd1234-ffff", "cwd": "/Users/x/a'; touch pwned; '"}, cwd=str(tmp_path))
    assert wait_for(lambda: args.exists())
    assert args.read_text().splitlines() == ["send", "--key", "cc-test-abcd1234", "--priority", "1", "--title",
                                             "Needs input", "--text", "a-touch-pwned-", "--"]
    assert not (tmp_path / "pwned").exists()
    log = d / "hook.log"  # written after the send: may not exist yet at the first look
    assert wait_for(lambda: log.exists() and "push waiting key=cc-test-abcd1234 rc=0" in log.read_text())
    hook(e, "working", {"session_id": "abcd1234-ffff"})
    assert wait_for(lambda: args.read_text().splitlines()[10:] == ["clear", "--key", "cc-test-abcd1234", "--"])


def test_local_example_through_the_hook(env, tmp_path):
    install_no_app(env)
    d = sdir(env)
    uncomment(d, "AGENT_LIGHT_PUSH_CMD=osascript ")
    args = tmp_path / "args.txt"
    stand_in(env, "osascript", f"printf '%s\\n' \"$@\" > '{args}'")
    e = {k: v for k, v in env.items() if k not in ("AGENT_LIGHT_PUSH_CMD", "AGENT_LIGHT_CLEAR_CMD")}
    hook({**e, "AGENT_LIGHT_PUSH_AFTER_DONE": "1"}, "done", {"session_id": "s", "cwd": '/x/"; do shell script "id'},
         cwd=str(tmp_path))
    assert wait_for(lambda: args.exists())
    assert args.read_text().splitlines() == [
        "-e", 'display notification "do-shell-script-id" with title "Claude Code" subtitle "Finished"']


def test_existing_config_is_kept(env, tmp_path):
    d = sdir(env)
    d.mkdir()
    (d / "config").write_text("AGENT_LIGHT_PUSH_CMD=echo mine\n")
    (d / "hook.sh").write_text("# an older copy\n")
    r = install_no_app(env)
    assert (d / "config").read_text() == "AGENT_LIGHT_PUSH_CMD=echo mine\n"
    assert (d / "hook.sh").read_bytes() == HOOK.read_bytes()
    assert [ln for ln in r.stdout.splitlines() if ln.startswith("config:")] == [f"config: {d}/config kept"]


def test_installed_hook_finds_its_state_dir(env, tmp_path):
    """Claude Code runs the copy without AGENT_LIGHT_DIR: a state dir chosen at install time is still the one used,
    and a hook.sh outside a marked dir uses the default."""
    install_no_app(env)
    d = sdir(env)
    e = {k: v for k, v in env.items() if k != "AGENT_LIGHT_DIR"}
    r = subprocess.run([str(d / "hook.sh"), "done"], input='{"session_id": "s"}', capture_output=True, text=True,
                       env=e, timeout=10)
    assert r.returncode == 0 and (d / "s.json").exists()
    hook(e, "done", {"session_id": "t"})
    assert (tmp_path / "home/.local/state/agent-light/t.json").exists() and not (d / "t.json").exists()


def test_install_marks_the_state_dir_and_takes_over_an_unmarked_one_of_its_own(env, tmp_path):
    d = sdir(env)
    d.mkdir(mode=0o755)
    for name in ("config", "hook.sh", "s1.json", "s1.pushed", "hook.log"):
        (d / name).write_text("")
    install_no_app(env)
    assert (d / MARKER).is_file() and not (d / MARKER).is_symlink()
    assert d.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("foreign", ["thesis.tex", "sub/"])
def test_install_refuses_a_dir_that_is_not_its_own(env, tmp_path, foreign):
    d = sdir(env)
    d.mkdir(mode=0o755)
    (d / "config").write_text("")
    (d / foreign).mkdir() if foreign.endswith("/") else (d / foreign).write_text("x")
    claude = tmp_path / "home/.claude-t"
    r = run(env, "install.sh", "--no-app", "--claude-dir", str(claude))
    assert r.returncode == 1 and foreign.rstrip("/") in r.stderr
    assert sorted(p.name for p in d.iterdir()) == sorted(["config", foreign.rstrip("/")])
    assert d.stat().st_mode & 0o777 == 0o755 and not claude.exists()


def test_install_refuses_home_as_the_state_dir(env, tmp_path):
    r = run({**env, "AGENT_LIGHT_DIR": env["HOME"]}, "install.sh", "--no-app")
    assert r.returncode == 1 and "refusing" in r.stderr and not list(Path(env["HOME"]).iterdir())


def test_uninstall_uses_the_recorded_dirs(env, tmp_path):
    a, b = tmp_path / "home/.claude-a", tmp_path / "cfg b"
    install_no_app(env, "--claude-dir", str(a), "--claude-dir", str(b))
    d = sdir(env)
    assert (d / "claude-dirs").read_text().splitlines() == [str(a), str(b)]
    install(env, "--claude-dir", str(a))  # a further run: recorded once
    assert (d / "claude-dirs").read_text().splitlines() == [str(a), str(b)]
    default = tmp_path / "home/.claude"
    default.mkdir()
    (default / "settings.json").write_text('{"hooks": {"Stop": []}}')  # not in the list: left alone
    r = uninstall(env, "--no-app")
    for x in (a, b):
        assert json.loads((x / "settings.json").read_text()) == {}
    assert (default / "settings.json").read_text() == '{"hooks": {"Stop": []}}'
    assert not (d / "claude-dirs").exists() and (d / "hook.sh").exists() and "state dir kept" in r.stdout


def test_uninstall_goes_on_after_an_error_and_keeps_the_hook(env, tmp_path):
    a, b = tmp_path / "home/.claude-a", tmp_path / "home/.claude-b"
    install_no_app(env, "--claude-dir", str(a), "--claude-dir", str(b))
    (a / "settings.json").write_text("{not json")
    r = run(env, "uninstall.sh", "--no-app", "--purge")
    assert r.returncode == 1
    assert json.loads((b / "settings.json").read_text()) == {}  # the next dir was still done
    assert "not changed" in r.stderr and f"  {a}" in r.stderr.splitlines()
    d = sdir(env)
    assert (d / "hook.sh").exists() and (d / "claude-dirs").read_text().splitlines() == [str(a)]
    (a / "settings.json").write_text("{}")  # fixed by hand: the next run finishes the job
    r = uninstall(env, "--no-app", "--purge")
    assert not d.exists() and "state dir removed" in r.stdout


def test_purge_deletes_only_its_own_files(env, tmp_path):
    install_no_app(env)
    d = sdir(env)
    hook(env, "done", {"session_id": "s"})
    hook(env, "done", "no json")  # a hook.log
    (d / "notes.txt").write_text("not the tool's")
    (d / "sub").mkdir()
    (d / "sub/x.json").write_text("{}")
    (d / "dir.json").mkdir()
    r = uninstall(env, "--no-app", "--purge")
    assert sorted(p.name for p in d.iterdir()) == [MARKER, "dir.json", "notes.txt", "sub"]
    assert (d / "sub/x.json").exists() and "notes.txt" in r.stdout
    shutil.rmtree(d / "sub")
    (d / "dir.json").rmdir()
    (d / "notes.txt").unlink()
    r = uninstall(env, "--no-app", "--purge")
    assert not d.exists() and "state dir removed" in r.stdout


def test_installed_reader_and_uninstall(remote, tmp_path):
    """The installed copy finds its state dir without AGENT_LIGHT_DIR (as the hook does); uninstall ends the remote
    sessions without asking herdr, --purge takes the reader's files too."""
    install_no_app(remote)
    d = sdir(remote)
    set_agents(remote, "m1", ("w1:p1", "working"))
    e = {k: v for k, v in remote.items() if k != "AGENT_LIGHT_DIR"}
    r = subprocess.run([PY, "-I", str(d / "herdr.py")], capture_output=True, text=True, env=e, timeout=60)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "") and rstate(remote, "w1:p1") == "working"
    calls = len(herdr_calls(tmp_path))
    uninstall(remote, "--no-app")
    assert rstate(remote, "w1:p1") is None and not (d / "herdr.state").exists() and (d / "herdr.py").exists()
    assert len(herdr_calls(tmp_path)) == calls
    r = uninstall(remote, "--no-app", "--purge")
    assert not d.exists() and "state dir removed" in r.stdout


def test_purge_refuses_a_dir_without_the_marker(env, tmp_path):
    d = tmp_path / "elsewhere"
    d.mkdir()
    (d / "config").write_text("x")
    (d / "a.json").write_text("{}")
    r = run({**env, "AGENT_LIGHT_DIR": str(d)}, "uninstall.sh", "--no-app", "--purge")
    assert r.returncode == 1 and "refusing to purge" in r.stderr
    assert sorted(p.name for p in d.iterdir()) == ["a.json", "config"]


# the menu bar app: build once (up to a minute), then --selftest on state dirs of invented sessions; what it draws
# where needs a screen, so the selftest prints the rows and the switches instead

@pytest.fixture(scope="module")
def app(tmp_path_factory):
    if sys.platform != "darwin" or not shutil.which("swiftc"):
        pytest.skip("the menu bar app is macOS only and needs swiftc")
    out = tmp_path_factory.mktemp("agent-light-app") / "AgentLight"
    subprocess.run(["swiftc", "-O", "-o", str(out), str(ROOT / "AgentLight.swift")], check=True, timeout=600,
                   capture_output=True)
    return out


def _dir(tmp_path, name, sessions):
    """sessions: (state, age) or (state, age, label, id)"""
    d = tmp_path / name
    d.mkdir()
    now = int(time.time())
    for i, s in enumerate(sessions):
        st, age, label, sid = (*s, f"r{i}", f"s{i}") if len(s) == 2 else s
        (d / f"{sid}.json").write_text(json.dumps({"state": st, "since": now - age, "label": label}))
    (d / "config").write_text("AGENT_LIGHT_PUSH_AFTER=1\n")
    (d / ".s9.tmp.1").write_text('{"state":"waiting"')
    return d


APP_ENV = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_LIGHT_") and k != "CLAUDE_CONFIG_DIR"}


def selftest(app, d, **env):
    """The selftest's five parts: the aggregate word, the menu bar item, the row under the menu bar, the switches,
    the menu's session lines. No AGENT_LIGHT_ variable from the calling shell; a key given as None is left out."""
    e = {**APP_ENV, "AGENT_LIGHT_DONE_FADE": "600", **env}  # the cases are written for 600 s
    r = subprocess.run([str(app), "--selftest", str(d)], capture_output=True, text=True, timeout=10,
                       env={k: v for k, v in e.items() if v is not None})
    assert r.returncode == 0
    out = r.stdout.splitlines()
    return out[0], out[1], out[2], out[3], out[4:]


@pytest.mark.parametrize("name,sessions,blocks,dot", [
    ("idle", [("done", 700), ("waiting", 90000)], "", "idle"),  # done faded, waiting older than 24 h
    ("working", [("working", 5), ("done", 900)], "working", "working"),
    ("done", [("working", 5), ("done", 30)], "done working", "working"),  # the dot: green only when none works
    ("waiting", [("done", 30), ("working", 5), ("waiting", 400)], "waiting done working", "waiting"),
])
def test_app_selftest(app, tmp_path, name, sessions, blocks, dot):
    d = _dir(tmp_path, name, sessions)
    # by default one dot in the menu bar, the blocks under it (none drawn when no session is lit)
    assert selftest(app, d)[:3] == (name, f"dot {dot}", blocks or "none")
    # the edge off: the menu bar strip instead (dim grey dots when no session is lit), nothing under it
    assert selftest(app, d, AGENT_LIGHT_EDGE="off")[:3] == (name, blocks or "hollow", "off")


@pytest.mark.parametrize("sessions,edge", [
    ([("working", 5)], "working"),
    ([("done", 30), ("working", 5), ("waiting", 400)], "waiting done working"),
    ([("working", 5), ("done", 30), ("waiting", 400), ("working", 50), ("waiting", 100), ("done", 200),
      ("working", 500), ("waiting", 60)], "waiting waiting waiting done done working +2"),  # 6 side by side
])
def test_app_selftest_edge_row(app, tmp_path, sessions, edge):
    word, bar, row, _, menu = selftest(app, _dir(tmp_path, "edge", sessions))
    assert (bar, row, len(menu)) == (f"dot {word}", edge, len(sessions))


@pytest.mark.parametrize("env,switches", [
    ({}, "edge=top bar=dot capture=0 herdr=off"),
    ({"AGENT_LIGHT_EDGE": "off"}, "edge=off bar=strip capture=0 herdr=off"),  # the menu bar strip instead
    ({"AGENT_LIGHT_EDGE": "off", "AGENT_LIGHT_BAR": "dot"}, "edge=off bar=dot capture=0 herdr=off"),
    ({"AGENT_LIGHT_BAR": "strip", "AGENT_LIGHT_CAPTURE": "1"}, "edge=top bar=strip capture=1 herdr=off"),
    ({"AGENT_LIGHT_HERDR": "remote"}, "edge=top bar=dot capture=0 herdr=remote"),
    ({"AGENT_LIGHT_EDGE": "bottom", "AGENT_LIGHT_BAR": "x", "AGENT_LIGHT_CAPTURE": "yes", "AGENT_LIGHT_HERDR": "on"},
     "edge=top bar=dot capture=0 herdr=off"),  # an unknown value is the default
])
def test_app_switches(app, tmp_path, env, switches):
    assert selftest(app, _dir(tmp_path, "sw", [("working", 5)]), **env)[3] == switches


def test_app_switches_from_the_config(app, tmp_path):
    """The config in the state dir sets them where the environment does not (the LaunchAgent passes none)."""
    d = _dir(tmp_path, "cfg", [("done", 50 * 60)])
    (d / "config").write_text("# AGENT_LIGHT_EDGE=top\nAGENT_LIGHT_PUSH_AFTER=1\nAGENT_LIGHT_EDGE=off\n"
                              "AGENT_LIGHT_CAPTURE=1\nAGENT_LIGHT_DONE_FADE=600\nAGENT_LIGHT_EDGE=top\n")
    word, bar, row, switches, _ = selftest(app, d, AGENT_LIGHT_DONE_FADE="3600")
    assert (word, bar, row, switches) == ("done", "done", "off", "edge=off bar=strip capture=1 herdr=off")  # the first line wins
    # the environment wins over the file; the file's fade where the environment has none
    assert selftest(app, d, AGENT_LIGHT_EDGE="top", AGENT_LIGHT_DONE_FADE=None)[:4] == \
        ("idle", "dot idle", "none", "edge=top bar=dot capture=1 herdr=off")


def test_the_menu_bar_dot_is_green_only_when_no_session_works(app, tmp_path):
    """The row puts done before working; the dot does not follow the row's first block."""
    d = _dir(tmp_path, "dot", [("done", 30, "finished", "a1"), ("working", 5, "busy", "a2")])
    assert selftest(app, d)[1:3] == ("dot working", "done working")
    d = _dir(tmp_path, "dot2", [("done", 30, "finished", "a1"), ("done", 60, "also", "a2")])
    assert selftest(app, d)[1] == "dot done"
    d = _dir(tmp_path, "dot3", [("done", 30, "finished", "a1"), ("working", 5, "busy", "a2"), ("waiting", 9, "q", "a3")])
    assert selftest(app, d)[1] == "dot waiting"


def test_app_selftest_order_oldest_first_within_a_state(app, tmp_path):
    d = _dir(tmp_path, "order", [("working", 5, "w-new", "a1"), ("done", 30, "d-new", "a2"),
                                 ("waiting", 400, "q", "a3"), ("done", 100, "d-old", "a4"),
                                 ("working", 50, "w-old", "a5"), ("done", 900, "d-faded", "a6")])
    word, bar, row, _, menu = selftest(app, d)
    assert (word, bar, row) == ("waiting", "dot waiting", "waiting done done working working")
    assert [m.split(":")[0] for m in menu] == ["q", "d-old", "d-new", "w-old", "w-new", "d-faded"]
    assert menu[0] == "q: needs input, 6 min" and menu[1] == "d-old: finished, 1 min"
    assert menu[3] == "w-old: working, now"
    assert menu[5] == "d-faded: finished, 15 min"  # not drawn, still listed


def test_app_selftest_caps(app, tmp_path):
    d = _dir(tmp_path, "cap", [("working", 5)] + [("waiting", 10 + i) for i in range(10)])
    _, bar, row, _, menu = selftest(app, d)
    assert (bar, row, len(menu)) == ("dot waiting", " ".join(["waiting"] * 6) + " +5", 11)
    assert selftest(app, d, AGENT_LIGHT_EDGE="off")[1] == " ".join(["waiting"] * 8) + " +3"  # the menu bar strip's


def test_app_selftest_same_folder_gets_a_suffix(app, tmp_path):
    d = _dir(tmp_path, "dup", [("waiting", 60, "my-project", "4f1a2b3c-x"),
                               ("working", 5, "my-project", "9e8d-y"), ("done", 30, "notes", "77aa")])
    assert selftest(app, d)[4] == ["my-project (4f1a): needs input, 1 min", "notes: finished, now",
                                   "my-project (9e8d): working, now"]


def test_app_remote_sessions_carry_their_machine(app, tmp_path):
    """A session herdr.py wrote reads `machine: folder`; the id's first 4 characters only where two names match."""
    d = _dir(tmp_path, "remote", [("waiting", 60, "my-project", "4f1a2b3c-x")])
    now = int(time.time())
    for sid, st, age, label, machine in [("aaaa1111-herdr", "working", 5, "my-project", "box"),
                                         ("bbbb2222-herdr", "done", 30, "notes", "box"),
                                         ("cccc3333-herdr", "done", 40, "notes", "box"),
                                         ("dddd4444-herdr", "waiting", 90, "my-project", "Build machine"),
                                         ("eeee5555-x", "working", 9, "local", "")]:
        (d / f"{sid}.json").write_text(json.dumps({"state": st, "since": now - age, "label": label, "machine": machine}))
    word, bar, row, _, menu = selftest(app, d)
    assert (word, bar, row) == ("waiting", "dot waiting", "waiting waiting done done working working")
    assert menu == ["Build machine: my-project: needs input, 1 min", "my-project: needs input, 1 min",
                    "box: notes (cccc): finished, now", "box: notes (bbbb): finished, now", "local: working, now",
                    "box: my-project: working, now"]


def test_app_default_fade_is_an_hour(app, tmp_path):
    """Green stays well past the Finished push (600 s): a turn finished 50 min ago is still drawn, 70 min ago not."""
    d = _dir(tmp_path, "fade", [("done", 50 * 60), ("done", 70 * 60)])
    assert selftest(app, d, AGENT_LIGHT_DONE_FADE=None)[:3] == ("done", "dot done", "done")


def test_app_selftest_empty_and_fade_override(app, tmp_path):
    assert selftest(app, tmp_path / "missing") == ("idle", "dot idle", "none", "edge=top bar=dot capture=0 herdr=off", [])
    d = _dir(tmp_path, "fade", [("done", 700)])
    assert selftest(app, d)[:3] == ("idle", "dot idle", "none")
    r = subprocess.run([str(app), "--selftest"], capture_output=True, text=True, timeout=10,
                       env={**APP_ENV, "AGENT_LIGHT_DIR": str(d), "AGENT_LIGHT_DONE_FADE": "1000"})
    assert r.stdout.splitlines()[:3] == ["done", "dot done", "done"]


def _groups(tmp_path, name, sessions):
    """sessions: (state, age, label, group or None, further fields); the ids are a0, a1, ..."""
    d = tmp_path / name
    d.mkdir()
    now = int(time.time())
    for i, (st, age, label, group, *more) in enumerate(sessions):
        s = {"state": st, "since": now - age, "label": label, **(more[0] if more else {})}
        (d / f"a{i}.json").write_text(json.dumps({**s, "group": group} if group else s))
    return d


@pytest.mark.parametrize("members,light,menu", [
    ([("working", 5), ("working", 50)], "working", ["g: 2 working"]),
    ([("done", 5), ("done", 50)], "done", ["g: 2 finished"]),
    ([("waiting", 65)], "waiting", ["g: 1 needs input", "  p0: needs input, 1 min"]),
    ([("done", 5), ("working", 50), ("done", 9)], "working", ["g: 1 working, 2 finished"]),  # not green yet
    ([("working", 5), ("waiting", 5), ("done", 5), ("waiting", 200)], "waiting",
     ["g: 2 needs input, 1 working, 1 finished", "  p3: needs input, 3 min", "  p1: needs input, now"]),
    ([("done", 5), ("done", 700)], "done", ["g: 2 finished"]),  # green until the last finish has faded (600 s)
    ([("working", 5), ("done", 700)], "working", ["g: 1 working, 1 finished"]),
    ([("done", 800), ("done", 700)], "idle", ["g: 2 finished"]),  # not drawn, still listed
])
def test_app_group_is_one_block(app, tmp_path, members, light, menu):
    d = _groups(tmp_path, "group", [(st, age, f"p{i}", "g") for i, (st, age) in enumerate(members)])
    row = "none" if light == "idle" else light
    assert selftest(app, d)[:3] == (light, f"dot {light}", row) and selftest(app, d)[4] == menu
    assert selftest(app, d, AGENT_LIGHT_EDGE="off")[1] == ("hollow" if light == "idle" else light)


def test_app_two_groups_beside_single_sessions(app, tmp_path):
    d = _groups(tmp_path, "two", [
        ("working", 90, "x", "one"), ("done", 5, "x", "one"), ("waiting", 70, "x", "two"), ("done", 8, "x", "two"),
        ("done", 30, "x", None), ("waiting", 200, "solo", None), ("working", 5, "one", None)])
    word, bar, row, _, menu = selftest(app, d)
    assert (word, bar, row) == ("waiting", "dot waiting", "waiting waiting done working working")
    # two sessions called x get a line, and so their ids; the ones only counted do not matter for that
    assert menu == ["solo: needs input, 3 min", "two: 1 needs input, 1 finished", "  x (a2): needs input, 1 min",
                    "x (a4): finished, now", "one: 1 working, 1 finished", "one: working, now"]


def test_app_more_counts_blocks(app, tmp_path):
    d = _groups(tmp_path, "more", [("working", 5, "p", "g")] * 9 + [("working", 5, "p", None)] * 7)
    assert selftest(app, d)[2] == " ".join(["working"] * 6) + " +2"
    assert selftest(app, d, AGENT_LIGHT_EDGE="off")[1] == " ".join(["working"] * 8)


def test_app_finished_groups_in_the_order_of_their_last_finish(app, tmp_path):
    d = _groups(tmp_path, "order", [("done", 500, "p", "late"), ("done", 5, "p", "late"), ("done", 60, "p", None)])
    assert selftest(app, d)[4] == ["p: finished, 1 min", "late: 2 finished"]


def test_app_does_not_draw_a_dead_session(app, env, agents):
    """The files as hook.sh writes them, so the app and the hook mean the same start time."""
    for sid in ("alive", "dead", "reused", "zombie"):
        p = agents(env, "waiting", sid, AGENT_LIGHT_GROUP="g; $(x)")
        if sid == "dead":
            kill(p)
        elif sid == "zombie":
            p.kill()
            assert wait_for(lambda: "Z" in subprocess.run(["ps", "-o", "stat=", "-p", str(p.pid)],
                                                          capture_output=True, text=True).stdout)
    rewrite(env, "reused", started="Wed Dec 3 08:05:09 2025")
    word, bar, row, _, menu = selftest(app, sdir(env), TZ="Asia/Tokyo", LC_ALL="de_DE.UTF-8")
    assert (word, row, menu) == ("waiting", "waiting", ["g-x-: 1 needs input", "  y: needs input, now"])


def test_app_pid_it_cannot_judge(app, tmp_path):
    """No start time, or one in another form: drawn as a file without a pid is."""
    d = _groups(tmp_path, "odd", [("working", 5, "p", None, {"pid": 99999999}), ("working", 5, "q", None,
                {"pid": 99999999, "started": "12345"}), ("working", 5, "r", None, {"pid": "x", "started": 1})])
    assert selftest(app, d)[2] == "working working working"
