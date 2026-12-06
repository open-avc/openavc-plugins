"""A started program's record, so the next start can end it if it outlives the server.

Each program this plugin starts and keeps running (the media server, a kiosk
browser) is recorded in the plugin's data folder when it starts: its process
id, the moment it started, and the one argument of its command line that names
this plugin's own copy (the config file or the profile folder it was given). A
stop that ends the program removes its record.

When the server ends without stopping the plugin (a crash, a forced kill, a
restart whose stop ran out of time on a computer with no service manager), the
program keeps running and keeps its ports or its profile folder. The next
start reads the record and, when the process is still that program (the same
id, started at the same moment, with the same argument), ends it and every
process it started before starting its own. Anything else is left alone: a
process the record does not match is not this plugin's to end, and the start
goes on to refuse a port that is taken, as it would with no record at all.

psutil comes with OpenAVC; without it nothing is recorded and nothing ended.
No OpenAVC imports. The same file sits in each plugin that starts programs.
"""

import asyncio
import json
import os

try:
    import psutil
except ImportError:  # pragma: no cover - OpenAVC installs psutil
    psutil = None

# How long a leftover gets to exit once asked, and again once killed.
_GRACE_SECONDS = 3.0
# One process's start time, read twice, differs by rounding at most.
_SAME_START_SECONDS = 0.01


def record(path, pid, marker):
    """Record ``pid`` at ``path`` as this plugin's program; ``marker`` is the
    argument in its command line that names this plugin's copy. Best effort:
    a program that cannot be recorded runs unrecorded."""
    if psutil is None:
        return
    try:
        started = psutil.Process(pid).create_time()
    except psutil.Error:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"pid": pid, "started": started, "marker": marker}),
            encoding="utf-8",
        )
    except OSError:
        pass


def forget(path, pid):
    """Remove the record at ``path`` if it is ``pid``'s: a record a later
    program wrote over it belongs to that program."""
    entry = _read(path)
    if entry is None or entry.get("pid") == pid:
        _remove(path)


async def end_leftover(path):
    """End the program the record at ``path`` names, and what it started, if
    it is still running; its process id when one was ended, else None. A
    record that names nothing running is removed. With no record there is
    nothing to wait for; otherwise the waits run off the event loop."""
    if psutil is None or not path.exists():
        return None
    return await asyncio.to_thread(_end_leftover, path)


def _end_leftover(path):
    entry = _read(path)
    proc = _still_running(entry)
    if proc is None:
        _remove(path)
        return None
    try:
        tree = [proc, *proc.children(recursive=True)]
    except psutil.Error:
        tree = [proc]
    _send(tree, "terminate")
    _, alive = psutil.wait_procs(tree, timeout=_GRACE_SECONDS)
    _send(alive, "kill")
    psutil.wait_procs(alive, timeout=_GRACE_SECONDS)
    forget(path, entry["pid"])
    return entry["pid"]


def _still_running(entry):
    """The process ``entry`` records, while it is still that program; else None."""
    if entry is None:
        return None
    try:
        pid, started, marker = int(entry["pid"]), float(entry["started"]), str(entry["marker"])
    except (KeyError, TypeError, ValueError):
        return None
    if pid <= 0 or pid == os.getpid():
        return None
    try:
        proc = psutil.Process(pid)
        if abs(proc.create_time() - started) > _SAME_START_SECONDS:
            return None
        if marker not in proc.cmdline():
            return None
    except psutil.Error:
        return None
    return proc


def _send(procs, how):
    for proc in procs:
        try:
            getattr(proc, how)()
        except psutil.Error:
            pass


def _read(path):
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def _remove(path):
    try:
        path.unlink()
    except OSError:
        pass
