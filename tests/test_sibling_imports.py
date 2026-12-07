"""A plugin's own modules are the ones it imports, whatever else is on the path.

OpenAVC installs every plugin's Python dependencies into ``plugin_repo/.deps``
and puts that folder on ``sys.path``. A dependency that brings a top-level
module named like one of a plugin's own (``sidecar``, ``output``, ``kiosk``...)
must never be imported in its place: the plugin would break in a way nobody
could trace from its own code. Each plugin made of more than one file is
imported here the way OpenAVC imports an installed plugin, with a decoy of each
of its module names on ``sys.path``, and not one decoy may be imported.

Needs an OpenAVC checkout (found the way ``_platform_root.py`` describes) and
skips without one.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402

add_platform_to_path()

try:
    from openavc.core.plugin_import import exec_plugin_in_package
except ModuleNotFoundError:
    pytest.skip("openavc repo not available as sibling directory", allow_module_level=True)

REPO_ROOT = Path(__file__).resolve().parents[1]
CATEGORY_DIRS = ("control_surfaces", "integrations", "sensors", "utility")


def _siblings(folder):
    return sorted(p.stem for p in folder.glob("*.py") if p.stem != "__init__")


MULTI_FILE_PLUGINS = sorted(
    folder for category in CATEGORY_DIRS if (REPO_ROOT / category).is_dir()
    for folder in (REPO_ROOT / category).iterdir()
    if folder.is_dir() and not folder.name.startswith((".", "_"))
    and any(folder.glob("*_plugin.py")) and len(_siblings(folder)) > 1
)

# Answers any name asked of it, so a flat ``from sidecar import X`` takes the
# decoy instead of failing over to the plugin's own module.
_DECOY = "def __getattr__(name):\n    return object()\n"


def test_the_plugins_that_split_into_modules_are_here():
    names = [p.name for p in MULTI_FILE_PLUGINS]
    assert {"present", "video_panel", "streamdeck"} <= set(names), names


@pytest.mark.parametrize("folder", MULTI_FILE_PLUGINS, ids=lambda p: p.name)
def test_a_module_named_like_a_plugins_own_is_never_imported_in_its_place(
        folder, tmp_path, monkeypatch):
    names = _siblings(folder)
    deps = tmp_path / "deps"
    deps.mkdir()
    for name in names:
        (deps / f"{name}.py").write_text(_DECOY, encoding="utf-8")
    # On the end of the path, where OpenAVC puts plugin_repo/.deps.
    monkeypatch.setattr(sys, "path", [*sys.path, str(deps)])
    package = f"plugin_{folder.name}"
    held = {name: sys.modules.pop(name) for name in names if name in sys.modules}
    (main,) = folder.glob("*_plugin.py")
    try:
        module = exec_plugin_in_package(main, folder)
        imported = sorted(name for name in names if name in sys.modules)
        assert imported == [], f"{folder.name} imported decoys of its own modules: {imported}"
        assert module.__name__ == f"{package}.{main.stem}"
    finally:
        for name in names:
            sys.modules.pop(name, None)
        sys.modules.update(held)
        for name in [m for m in sys.modules if m == package or m.startswith(package + ".")]:
            sys.modules.pop(name, None)

