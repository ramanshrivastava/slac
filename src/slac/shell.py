"""Run one shell command for the engine (context commands and checks).

TRUST MODEL: commands come from the LOOP AUTHOR (like a CI `run:` step or a
Makefile target), so `shell=True` is intentional: pipes, `&&` and globs are
expected. They are not external input. As with `make` or a CI file, only run
`.slac.md` loops you trust; `slac run --dry-run` shows every command first.
"""

import os
import signal
import subprocess

TIMEOUT_EXIT = 124  # what coreutils `timeout` reports; used when we time out
LAUNCH_EXIT = 127   # what a shell reports when a command can't be started


def run_shell(cmd, cwd, timeout):
    """Run `cmd` in `cwd`. Returns (exit_code, output, timed_out).

    stdout and stderr are merged in order. On timeout the whole process group is
    killed (so a test runner started by the shell can't keep the pipe open) and
    the exit code is TIMEOUT_EXIT.
    """
    try:
        proc = subprocess.Popen(  # noqa: S602 -- see TRUST MODEL above
            cmd, shell=True, cwd=cwd, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True, universal_newlines=True,
            encoding="utf-8", errors="replace")
    except OSError as e:
        return LAUNCH_EXIT, "[could not start command: %s]" % e, False
    try:
        output, _ = proc.communicate(timeout=timeout)
        return proc.returncode, output or "", False
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        output, _ = proc.communicate()
        return TIMEOUT_EXIT, (output or "") + "\n[timed out after %ss]" % timeout, True


def _kill_group(proc):
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover (Windows)
            proc.kill()
    except OSError:
        pass


def tail(text, limit):
    """The last `limit` characters of `text`, marked if truncated."""
    text = text or ""
    if len(text) <= limit:
        return text
    return "[... %d chars truncated]\n%s" % (len(text) - limit, text[-limit:])
