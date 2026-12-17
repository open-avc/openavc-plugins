"""
Tests for the Present plugin's local displays on a Mac (kiosk_mac.py): the
browser search, the kiosk flags a Mac takes, the display list, and the
installed app's root service starting the browser in the signed-in user's
session, as that user, with its profile handed to them.

Run from the openavc-plugins root: pytest tests/test_present_kiosk_mac.py -v
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from integrations.present import hostoutputs, kiosk, kiosk_mac  # noqa: E402


def test_build_kiosk_args_mac():
    args = kiosk.build_kiosk_args(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "chromium",
        "http://127.0.0.1:8080/x", {"x": 0, "y": 0, "width": 1470, "height": 956},
        "/data/kiosk/main", host="darwin",
    )
    assert "--kiosk" in args
    assert "--window-size=1470,956" in args
    # A kiosk profile keeps no passwords; no keychain prompt on its screen.
    assert "--use-mock-keychain" in args
    assert "--password-store=basic" not in args


def test_find_browser_on_a_mac_takes_the_first_installed(tmp_path, monkeypatch):
    chrome = tmp_path / "Google Chrome.app/Contents/MacOS/Google Chrome"
    edge = tmp_path / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
    edge.parent.mkdir(parents=True)
    edge.write_text("")
    monkeypatch.setattr(kiosk.sys, "platform", "darwin")
    monkeypatch.setattr(kiosk_mac, "browser_paths", lambda: [str(chrome), str(edge)])

    assert kiosk.find_browser() == (str(edge), "edge")

    edge.unlink()
    path, reason = kiosk.find_browser()
    assert path is None
    assert "Chrome" in reason and "Browser Path" in reason


_MAC_SCREENS = json.dumps([
    {"id": "1", "name": "Built-in Retina Display", "x": 0, "y": 0,
     "width": 1470, "height": 956, "primary": True},
    {"id": "4", "name": "Projector", "x": 1470.0, "y": -124.0,
     "width": 1920.0, "height": 1080.0, "primary": False},
    {"name": "no id"},
])


def test_parse_mac_screens():
    outputs = hostoutputs.parse_mac_screens(_MAC_SCREENS)
    assert outputs == [
        {"id": "1", "name": "Built-in Retina Display", "x": 0, "y": 0,
         "width": 1470, "height": 956, "primary": True},
        {"id": "4", "name": "Projector", "x": 1470, "y": -124,
         "width": 1920, "height": 1080, "primary": False},
    ]
    assert hostoutputs.parse_mac_screens("not json") == []


def test_a_mac_server_picks_its_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(kiosk.sys, "platform", "darwin")
    monkeypatch.setattr(kiosk_mac.os, "geteuid", lambda: 0)
    assert kiosk.detect_environment(tmp_path, tmp_path, None).label == "macos-service"
    monkeypatch.setattr(kiosk_mac.os, "geteuid", lambda: 501)
    assert kiosk.detect_environment(tmp_path, tmp_path, None).label == "macos"


def _mac_service(tmp_path, monkeypatch, user=(501, 20, "presenter")):
    monkeypatch.setattr(hostoutputs, "mac_console_user", lambda: user)
    return kiosk_mac.MacServiceEnvironment(tmp_path)


def test_a_mac_service_starts_the_browser_as_the_signed_in_user(tmp_path, monkeypatch):
    env = _mac_service(tmp_path, monkeypatch)

    assert env.backend.session_argv(["chrome", "--kiosk"]) == [
        "/bin/launchctl", "asuser", "501",
        "/usr/bin/sudo", "-n", "-u", "presenter", "-H", "--",
        "chrome", "--kiosk",
    ]


def test_a_mac_service_lists_displays_in_the_signed_in_session(tmp_path, monkeypatch):
    env = _mac_service(tmp_path, monkeypatch)
    ran = []

    async def run_tool(argv, env_vars):
        ran.append(argv)
        return True, _MAC_SCREENS, ""

    monkeypatch.setattr(hostoutputs, "_run_tool", run_tool)
    outputs, err = asyncio.run(env.enumerate())

    assert err == ""
    assert [o["id"] for o in outputs] == ["1", "4"]
    assert ran == [[
        "/bin/launchctl", "asuser", "501",
        "/usr/bin/osascript", "-l", "JavaScript", str(tmp_path / "enum_outputs_mac.js"),
    ]]


def test_a_mac_service_waits_for_someone_to_sign_in(tmp_path, monkeypatch):
    env = _mac_service(tmp_path, monkeypatch, user=None)
    assert env.console_user_available() is False


def test_a_mac_service_gives_the_profile_to_the_signed_in_user(tmp_path, monkeypatch):
    env = _mac_service(tmp_path, monkeypatch)
    profile = tmp_path / "kiosk" / "main"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Preferences").write_text("{}")
    owned = []
    monkeypatch.setattr(kiosk_mac.os, "chown", lambda path, uid, gid, **kw: owned.append((Path(path), uid, gid)))

    env.prepare_profile(profile)

    assert sorted(owned) == sorted([
        (profile, 501, 20),
        (profile / "Default", 501, 20),
        (profile / "Default" / "Preferences", 501, 20),
    ])


def test_a_signed_in_user_running_the_server_launches_directly(tmp_path, monkeypatch):
    env = kiosk_mac.MacEnvironment(tmp_path)
    ran = []

    async def run_tool(argv, env_vars):
        ran.append(argv)
        return True, _MAC_SCREENS, ""

    monkeypatch.setattr(hostoutputs, "_run_tool", run_tool)
    asyncio.run(env.enumerate())

    assert ran == [["/usr/bin/osascript", "-l", "JavaScript", str(tmp_path / "enum_outputs_mac.js")]]
    assert isinstance(env.backend, kiosk.AsyncioProcessBackend)


def test_a_kill_reaches_the_browser_the_session_wrapper_started(monkeypatch):
    # Under the Mac service the process started is sudo, and the browser is
    # its child: sudo passes a terminate on, but a kill cannot be passed on,
    # so a kill must reach the browser itself or it keeps the profile.
    psutil = pytest.importorskip("psutil")
    backend = kiosk_mac.MacSessionBackend()
    monkeypatch.setattr(backend, "session_argv", lambda argv: argv)

    async def start_and_kill():
        proc = await backend.spawn(["/bin/sh", "-c", "sleep 60 & wait"])
        for _ in range(50):
            children = psutil.Process(proc.pid).children()
            if children:
                break
            await asyncio.sleep(0.05)
        proc.kill()
        await asyncio.wait_for(proc.wait(), 5)
        return children[0]

    browser = asyncio.run(start_and_kill())
    try:
        browser.wait(5)
    except psutil.TimeoutExpired:
        browser.kill()
        raise AssertionError("the wrapper's child outlived the kill")
