"""A started program's record, and ending it when it outlives the server.

Run against real throwaway processes: what decides whether a process may be
ended is what the operating system says about it (its id, its start time, its
command line), and a fake would say whatever the test wanted.
"""

import importlib
import json
import subprocess
import sys
import time
import types
from pathlib import Path

import psutil
import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from integrations.video_panel import child_record  # noqa: E402

_SLEEPER = "import time; time.sleep(60)"
# Starts a child of its own, as MediaMTX starts FFmpeg and a browser its helpers.
_PARENT = (
    "import subprocess, sys, time; "
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
    "time.sleep(60)"
)


@pytest.fixture
def spawn():
    started = []

    def run(code, *args):
        proc = subprocess.Popen([sys.executable, "-c", code, *args])
        started.append(proc)
        return proc

    yield run
    for proc in started:
        for child in _children(proc.pid):
            child.kill()
        proc.kill()
        proc.wait()


def _children(pid):
    try:
        return psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return []


def _wait_for_children(pid, count):
    for _ in range(100):
        found = _children(pid)
        if len(found) >= count:
            return found
        time.sleep(0.05)
    raise AssertionError(f"pid {pid} never started {count} children")


def test_both_plugins_carry_the_same_file():
    video_panel = _PLUGINS_ROOT / "integrations" / "video_panel" / "child_record.py"
    present = _PLUGINS_ROOT / "integrations" / "present" / "child_record.py"
    assert video_panel.read_bytes() == present.read_bytes()


@pytest.mark.asyncio
async def test_a_recorded_program_that_outlived_its_server_is_ended_with_what_it_started(
        tmp_path, spawn):
    marker = str(tmp_path / "mediamtx.yml")
    leftover = spawn(_PARENT, marker)
    (grandchild,) = _wait_for_children(leftover.pid, 1)
    path = tmp_path / "mediamtx.pid"
    child_record.record(path, leftover.pid, marker)
    assert path.exists()

    assert await child_record.end_leftover(path) == leftover.pid
    assert leftover.poll() is not None
    assert not grandchild.is_running() or grandchild.status() == psutil.STATUS_ZOMBIE
    assert not path.exists()
    # Nothing left to end, and nothing recorded.
    assert await child_record.end_leftover(path) is None


@pytest.mark.asyncio
async def test_a_process_whose_command_line_is_not_this_plugins_copy_is_left_alone(
        tmp_path, spawn):
    other = spawn(_SLEEPER, str(tmp_path / "someone-elses.yml"))
    path = tmp_path / "mediamtx.pid"
    child_record.record(path, other.pid, str(tmp_path / "mediamtx.yml"))
    assert await child_record.end_leftover(path) is None
    assert other.poll() is None
    assert not path.exists()  # names nothing of ours: dropped


@pytest.mark.asyncio
async def test_a_process_started_at_another_moment_is_left_alone(tmp_path, spawn):
    # The same id with another start time is a different process that was
    # given the id later.
    marker = str(tmp_path / "mediamtx.yml")
    proc = spawn(_SLEEPER, marker)
    path = tmp_path / "mediamtx.pid"
    child_record.record(path, proc.pid, marker)
    entry = child_record._read(path)
    entry["started"] -= 5
    path.write_text(json.dumps(entry), encoding="utf-8")
    assert await child_record.end_leftover(path) is None
    assert proc.poll() is None


@pytest.mark.asyncio
async def test_a_record_that_names_nothing_running_or_cannot_be_read_is_dropped(tmp_path):
    path = tmp_path / "mediamtx.pid"
    for text in ('{"pid": 0, "started": 0, "marker": "x"}', '{"pid": -1, "started": 0, "marker": "x"}',
                 "not json", "[1, 2]", '{"pid": "x"}'):
        path.write_text(text, encoding="utf-8")
        assert await child_record.end_leftover(path) is None
        assert not path.exists()
    assert await child_record.end_leftover(tmp_path / "never-written.pid") is None


@pytest.mark.asyncio
async def test_this_process_is_never_its_own_leftover(tmp_path):
    me = psutil.Process()
    path = tmp_path / "me.pid"
    child_record.record(path, me.pid, me.cmdline()[0])
    assert await child_record.end_leftover(path) is None


def test_forget_removes_only_the_record_of_the_program_it_names(tmp_path, spawn):
    marker = "x"
    first, second = spawn(_SLEEPER, marker), spawn(_SLEEPER, marker)
    path = tmp_path / "mediamtx.pid"
    child_record.record(path, first.pid, marker)
    child_record.record(path, second.pid, marker)  # a respawn writes over it
    child_record.forget(path, first.pid)
    assert child_record._read(path)["pid"] == second.pid
    child_record.forget(path, second.pid)
    assert not path.exists()
    child_record.forget(path, second.pid)  # nothing there: no error


@pytest.mark.asyncio
async def test_without_psutil_nothing_is_recorded_or_ended(tmp_path, spawn, monkeypatch):
    marker = str(tmp_path / "mediamtx.yml")
    proc = spawn(_SLEEPER, marker)
    path = tmp_path / "mediamtx.pid"
    monkeypatch.setattr(child_record, "psutil", None)
    child_record.record(path, proc.pid, marker)
    assert not path.exists()
    path.write_text('{"pid": %d, "started": 0, "marker": "%s"}' % (proc.pid, marker), encoding="utf-8")
    assert await child_record.end_leftover(path) is None
    assert proc.poll() is None


# ──── Where the plugins record and end their media server ────


_PLUGINS = {
    "video_panel": ("integrations.video_panel.sidecar", "integrations.video_panel.video_panel_plugin",
                    "VideoPanelPlugin"),
    "present": ("integrations.present.sidecar", "integrations.present.present_plugin", "PresentPlugin"),
}


@pytest.mark.parametrize("plugin", sorted(_PLUGINS))
@pytest.mark.asyncio
async def test_the_supervisor_records_each_child_and_a_stop_forgets_it(plugin, tmp_path):
    sidecar = importlib.import_module(_PLUGINS[plugin][0])
    marker = str(tmp_path / "mediamtx.yml")
    path = tmp_path / "mediamtx.pid"
    sup = sidecar.SidecarSupervisor([sys.executable, "-c", _SLEEPER, marker])
    sup.record_children(path)
    await sup.start()
    try:
        entry = child_record._read(path)
        assert entry["pid"] == sup.pid and entry["marker"] == marker
    finally:
        await sup.stop()
    assert not path.exists()


@pytest.mark.parametrize("plugin", sorted(_PLUGINS))
@pytest.mark.asyncio
async def test_a_start_ends_the_media_server_an_earlier_run_left_running(plugin, tmp_path, spawn):
    module = importlib.import_module(_PLUGINS[plugin][1])
    instance = getattr(module, _PLUGINS[plugin][2])()
    logs = []
    instance.api = types.SimpleNamespace(
        data_dir=tmp_path, log=lambda msg, level="info": logs.append((level, msg)))
    # Recorded the way the supervisor records it: its config file is the
    # argument that names this plugin's copy.
    leftover = spawn(_SLEEPER, str(tmp_path / "mediamtx.yml"))
    child_record.record(instance._sidecar_record(), leftover.pid, str(tmp_path / "mediamtx.yml"))
    await instance._end_leftover_sidecar()
    assert leftover.poll() is not None
    assert logs == [("warning", "Ended the MediaMTX an earlier run of this plugin left "
                                f"running (pid {leftover.pid})")]
    # Nothing recorded: nothing ended, nothing said.
    await instance._end_leftover_sidecar()
    assert len(logs) == 1
