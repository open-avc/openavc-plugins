"""
The Stream Deck plugin finds the HIDAPI library the installer put in
plugin_repo/.deps/, where the system search does not look: on Linux and on a
Mac it tries the full path into .deps/ once the library's own search finds
nothing. Windows reaches .deps/ through the DLL search path instead.

Run from the openavc-plugins root: pytest tests/test_streamdeck_hid_library.py -v
"""

import os
import sys
import types
from pathlib import Path

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from control_surfaces.streamdeck import streamdeck_plugin as sd_module  # noqa: E402

_DEPS = str(_PLUGINS_ROOT / "control_surfaces" / ".deps")


class _Library:
    """The StreamDeck library's loader: it loads only what dlopen can reach,
    which here is a full path into .deps/."""

    tried = []

    def _load_hidapi_library(self, search_list):
        type(self).tried.append(list(search_list))
        for name in search_list:
            if os.path.dirname(name) == _DEPS:
                return f"loaded {name}"
        return None


def _fake_modules(monkeypatch):
    """The StreamDeck and Pillow modules _lazy_import reaches for."""
    transport = types.ModuleType("StreamDeck.Transport.LibUSBHIDAPI")
    transport.LibUSBHIDAPI = types.SimpleNamespace(Library=_Library)
    helpers = types.ModuleType("StreamDeck.ImageHelpers")
    helpers.PILHelper = object()
    pil = types.ModuleType("PIL")
    pil.Image, pil.ImageDraw, pil.ImageFont = object(), object(), object()
    modules = {
        "StreamDeck": types.ModuleType("StreamDeck"),
        "StreamDeck.DeviceManager": types.ModuleType("StreamDeck.DeviceManager"),
        "StreamDeck.ImageHelpers": helpers,
        "StreamDeck.Transport": types.ModuleType("StreamDeck.Transport"),
        "StreamDeck.Transport.LibUSBHIDAPI": transport,
        "PIL": pil,
    }
    modules["StreamDeck"].DeviceManager = modules["StreamDeck.DeviceManager"]
    modules["StreamDeck"].ImageHelpers = helpers
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(_Library, "_load_hidapi_library", _Library._load_hidapi_library)
    monkeypatch.setattr(_Library, "tried", [])
    for name in ("StreamDeck", "PILHelper", "Image", "ImageDraw", "ImageFont"):
        monkeypatch.setattr(sd_module, name, None)


@pytest.mark.parametrize("system, library", [
    ("Darwin", "libhidapi.dylib"),
    ("Linux", "libhidapi-libusb.so"),
])
def test_the_library_in_deps_is_found_where_the_system_search_does_not_look(
        monkeypatch, system, library):
    _fake_modules(monkeypatch)
    monkeypatch.setattr(sd_module.platform_mod, "system", lambda: system)

    sd_module._lazy_import()

    loaded = _Library()._load_hidapi_library([library])
    assert loaded == f"loaded {os.path.join(_DEPS, library)}"
    assert _Library.tried == [[library], [os.path.join(_DEPS, library)]]


def test_windows_keeps_the_library_search_as_it_is(monkeypatch):
    _fake_modules(monkeypatch)
    monkeypatch.setattr(sd_module.platform_mod, "system", lambda: "Windows")

    sd_module._lazy_import()

    assert _Library()._load_hidapi_library(["hidapi.dll"]) is None
    assert _Library.tried == [["hidapi.dll"]]
