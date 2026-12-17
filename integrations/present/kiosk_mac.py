"""Local fullscreen display windows on a Mac.

``kiosk.py`` picks this module's environment when the server runs on macOS.

- **A server run by the signed-in user** (from a terminal, during
  development) starts the browser directly and lists the displays itself.
- **The installed Mac app's server is a root background service** with no
  screen of its own. The browser is started in the signed-in user's session
  (``launchctl asuser``) as that user (``sudo -u``), never as root, with its
  profile folder handed to that user; displays are listed in the same
  session by ``enum_outputs_mac.js``. With nobody signed in the display
  waits, as it does under a Windows service.

macOS gives a full-screen window a Space of its own on its screen, as it
does any full-screen app.
"""

import os
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover - OpenAVC installs psutil
    psutil = None

from . import hostoutputs
from .kiosk import AsyncioProcessBackend, _AsyncioProc, _BaseEnvironment

# Application names, in preference order (Chrome first, as on Windows).
BROWSERS = ("Google Chrome", "Microsoft Edge", "Chromium")


def browser_paths():
    """Where each Mac browser's program is, in the Applications folders."""
    roots = ("/Applications", str(Path.home() / "Applications"))
    return [f"{root}/{app}.app/Contents/MacOS/{app}" for app in BROWSERS for root in roots]


def environment(plugin_dir):
    """The environment for a server running as root (the installed app's
    background service) or as the signed-in user."""
    if os.geteuid() == 0:
        return MacServiceEnvironment(plugin_dir)
    return MacEnvironment(plugin_dir)


class _SessionProc(_AsyncioProc):
    """The ``sudo`` that started the browser, standing for it. sudo passes a
    terminate on to the browser, but a kill cannot be passed on: a kill ends
    the browser and whatever else sudo started first, or the browser would
    keep running and holding its profile."""

    def kill(self):
        for child in _children(self.pid):
            try:
                child.kill()
            except psutil.Error:
                pass
        super().kill()


def _children(pid):
    if psutil is None:
        return []
    try:
        return psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return []


class MacSessionBackend(AsyncioProcessBackend):
    """Spawn in the signed-in user's session, as that user, from a root
    service: ``launchctl asuser`` puts the program in the user's session and
    ``sudo -u`` runs it as the user, so the browser never runs as root."""

    def wrap(self, proc):
        return _SessionProc(proc)

    def session_argv(self, argv):
        user = hostoutputs.mac_console_user()
        if user is None:
            raise OSError("no one is signed in at this Mac's screen")
        uid, _gid, name = user
        return ["/bin/launchctl", "asuser", str(uid),
                "/usr/bin/sudo", "-n", "-u", name, "-H", "--", *argv]

    async def spawn(self, argv, env=None, hidden=False, record=None):
        return await super().spawn(self.session_argv(argv), env=env,
                                   hidden=hidden, record=record)


class MacEnvironment(_BaseEnvironment):
    """A Mac whose server runs as the signed-in user: launch directly."""

    label = "macos"

    def __init__(self, plugin_dir):
        super().__init__()
        self._script = Path(plugin_dir) / "enum_outputs_mac.js"

    def _query_argv(self, argv):
        """How a query runs so that it sees this Mac's screens."""
        return argv

    async def enumerate(self):
        argv = self._query_argv(
            ["/usr/bin/osascript", "-l", "JavaScript", str(self._script)]
        )
        ok, out, err = await hostoutputs._run_tool(argv, None)
        if not ok:
            return [], f"could not list this Mac's displays: {err}"
        outputs = hostoutputs.parse_mac_screens(out)
        if not outputs:
            return [], "macOS reported no displays"
        return outputs, ""


class MacServiceEnvironment(MacEnvironment):
    """The installed Mac app: a root background service with no screen.
    Windows open, and displays are listed, in the signed-in user's session."""

    label = "macos-service"

    def __init__(self, plugin_dir):
        super().__init__(plugin_dir)
        self.backend = MacSessionBackend()

    def console_user_available(self):
        return hostoutputs.mac_console_user() is not None

    def _query_argv(self, argv):
        user = hostoutputs.mac_console_user()
        if user is None:
            return argv
        return ["/bin/launchctl", "asuser", str(user[0]), *argv]

    def prepare_profile(self, profile_dir):
        # The service creates the folder as root; the browser runs as the user.
        user = hostoutputs.mac_console_user()
        if user is None:
            return
        uid, gid, _ = user
        for root, _dirs, files in os.walk(profile_dir):
            for path in (root, *(os.path.join(root, name) for name in files)):
                _give(path, uid, gid)


def _give(path, uid, gid):
    """Hand one file or folder to the user; one that cannot be is left."""
    try:
        os.chown(path, uid, gid, follow_symlinks=False)
    except OSError:
        pass
