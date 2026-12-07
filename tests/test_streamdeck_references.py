"""The macros a deck's config runs and the devices it sends commands to, for
OpenAVC's delete check.

Before a macro or a device is deleted, OpenAVC lists what still uses it, a
plugin's settings included. A deck's keys sit in a layout no settings schema
describes, so OpenAVC asks the plugin class's ``config_references`` for them
(``control_surfaces/streamdeck/references.py``): one entry for each macro a
key, a locked key, a dial or a touch strip zone runs, and each device it
sends a command to, placed the way the Stream Deck view names it. A place
lists only what the deck runs there.

The last test hands the plugin class to OpenAVC's own reader
(``core/plugin_config.config_references``) from the checkout beside this
one, so the answer's shape is the one the platform reads; it skips without a
checkout, and CI runs it on a fresh clone of the platform.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402

add_platform_to_path()

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from control_surfaces.streamdeck.references import config_references  # noqa: E402


def _macro(macro_id):
    return {"action": "macro", "macro": macro_id}


def _key(index, *actions, page=None, **press):
    entry = {"index": index, "bindings": {"press": [{**actions[0], **press}, *actions[1:]]}}
    if page is not None:
        entry["page"] = page
    return entry


def _command(device_id, command="power_on"):
    return {"action": "device.command", "device": device_id, "command": command}


def _places(config, macro_id="lights_on"):
    return [ref["where"] for ref in config_references(config) if ref["value"] == macro_id]


def test_every_answer_is_a_macro_with_its_place():
    refs = config_references({"buttons": [_key(0, _macro("lights_on"))]})
    assert refs == [{"type": "macro_ref", "value": "lights_on", "where": "Page 1, Key 1"}]


def test_a_key_is_placed_by_its_page_and_key_counted_from_one():
    config = {
        "page_names": {"1": "Lights"},
        "buttons": [
            _key(0, _macro("lights_on")),
            _key(4, _macro("lights_on"), page=1),
            _key(2, _macro("lights_on"), page=2),
        ],
    }
    assert _places(config) == ["Page 1, Key 1", "Lights, Key 5", "Page 3, Key 3"]


def test_a_locked_key_is_on_every_page_and_shadows_the_key_beneath_it():
    config = {
        "global_buttons": [_key(2, _macro("lights_on"))],
        "buttons": [_key(2, _macro("shadowed")), _key(3, _macro("lights_on"))],
    }
    assert _places(config) == ["Page 1, Key 4", "Key 3, on every page"]
    assert _places(config, "shadowed") == []


def test_every_action_of_a_press_is_read_once_per_key():
    config = {"buttons": [_key(0, _macro("evening"), _macro("lights_on"), _macro("lights_on"))]}
    assert [ref["value"] for ref in config_references(config)] == ["evening", "lights_on"]


def test_an_off_or_long_press_counts_only_when_the_keys_mode_sends_it():
    toggle = _key(0, _macro("evening"), mode="toggle", toggle_key="var.lights",
                  toggle_value="on", off_action=_macro("lights_on"))
    tap = _key(1, _macro("evening"), off_action=_macro("lights_on"))
    tap_hold = _key(2, _macro("evening"), mode="tap_hold", hold_action=_macro("lights_on"))
    assert _places({"buttons": [toggle, tap, tap_hold]}) == ["Page 1, Key 1", "Page 1, Key 3"]


def test_a_dial_runs_each_gesture_it_takes():
    config = {"dials": [
        {"index": 0, "cw": _macro("lights_on")},
        {"index": 1, "pressed_ccw": [_macro("lights_on")]},
        {"index": 2, "long_touch": _macro("lights_on")},
        {"index": 3, "adjust": {"key": "var.level"}},
    ]}
    assert _places(config) == ["Dial 1", "Dial 2", "Dial 3"]


def test_a_touch_strip_zone_runs_its_touches():
    config = {"touchscreen": {"zones": [{"touch": _macro("evening")}, {"long_touch": _macro("lights_on")}]}}
    assert _places(config) == ["Touch strip, Zone 2"]


def test_a_deck_with_its_own_layout_is_named():
    config = {
        "buttons": [_key(0, _macro("lights_on"))],
        "deck_names": {"AL12": "Lectern"},
        "decks": {
            "AL12": {"buttons": [_key(1, _macro("lights_on"))]},
            "BX34": {"dials": [{"index": 0, "press": _macro("lights_on")}]},
            "CZ56": "not a layout",
        },
    }
    assert _places(config) == ["Page 1, Key 1", "Lectern: Page 1, Key 2", "BX34: Dial 1"]


@pytest.mark.parametrize("index", [None, -1, 1.5, "2", [1], float("nan")], ids=repr)
def test_a_key_or_dial_on_no_slot_runs_nothing(index):
    config = {
        "buttons": [{"index": index, "bindings": {"press": _macro("lights_on")}}],
        "dials": [{"index": index, "press": _macro("lights_on")}],
    }
    assert _places(config) == []


def test_a_key_or_dial_is_placed_where_the_deck_shows_it_for_a_number_written_another_way():
    config = {
        "buttons": [{"index": True, "page": 2.0, "bindings": {"press": _macro("lights_on")}}],
        "dials": [{"index": 1.0, "press": _macro("lights_on")}],
    }
    assert _places(config) == ["Page 3, Key 2", "Dial 2"]


@pytest.mark.parametrize("page", [None, -1, 1.5, "1"], ids=repr)
def test_a_key_on_no_page_runs_nothing(page):
    config = {"buttons": [{"index": 0, "page": page, "bindings": {"press": _macro("lights_on")}}]}
    assert _places(config) == []


def test_what_names_no_macro_is_not_read():
    config = {
        "buttons": [
            _key(0, {"action": "macro", "macro": ""}),
            _key(1, {"action": "macro", "macro": 3}),
            _key(2, {"action": "navigate", "page": 1}),
            "not a key",
        ],
        "dials": "not a list",
        "touchscreen": {"zones": None},
    }
    assert config_references(config) == []
    assert config_references(["not a config"]) == []


def test_a_key_names_the_device_its_command_goes_to():
    refs = config_references({"buttons": [_key(0, _command("projector"))]})
    assert refs == [{"type": "device_ref", "value": "projector", "where": "Page 1, Key 1"}]


def test_a_place_names_each_macro_and_device_once_in_the_order_its_actions_run():
    config = {"buttons": [_key(
        0, _command("projector"), _macro("lights_on"), _command("projector", "input_hdmi1"),
        _command("screen"),
    )]}
    assert [(ref["type"], ref["value"]) for ref in config_references(config)] == [
        ("device_ref", "projector"), ("macro_ref", "lights_on"), ("device_ref", "screen"),
    ]


def test_a_devices_off_or_long_press_counts_only_when_the_keys_mode_sends_it():
    toggle = _key(0, _macro("evening"), mode="toggle", toggle_key="var.lights",
                  toggle_value="on", off_action=_command("projector"))
    tap = _key(1, _macro("evening"), off_action=_command("projector"))
    tap_hold = _key(2, _macro("evening"), mode="tap_hold", hold_action=_command("projector"))
    assert _places({"buttons": [toggle, tap, tap_hold]}, "projector") == ["Page 1, Key 1", "Page 1, Key 3"]


def test_a_dial_a_zone_and_a_locked_key_name_the_devices_they_send_to():
    config = {
        "global_buttons": [_key(1, _command("projector"))],
        "dials": [{"index": 0, "pressed_cw": [_command("projector", "volume_up")]}],
        "touchscreen": {"zones": [{"long_touch": _command("projector")}]},
        "deck_names": {"AL12": "Lectern"},
        "decks": {"AL12": {"buttons": [_key(0, _command("projector"))]}},
    }
    assert _places(config, "projector") == [
        "Key 2, on every page", "Dial 1", "Touch strip, Zone 1", "Lectern: Page 1, Key 1",
    ]


def test_what_names_no_device_is_not_read():
    config = {"buttons": [
        _key(0, {"action": "device.command", "device": "", "command": "power_on"}),
        _key(1, {"action": "device.command", "device": 3, "command": "power_on"}),
        _key(2, {"action": "state.set", "key": "var.projector", "device": "projector"}),
        _key(3, {"action": "macro", "macro": "lights_on", "device": "projector"}),
    ]}
    assert _places(config, "projector") == []


def test_a_key_names_each_state_key_it_draws_from():
    key = {
        "index": 0,
        "label_source": "device.projector.input",
        "bindings": {
            "press": [{"action": "macro", "macro": "lights_on", "mode": "toggle",
                       "toggle_key": "var.lights", "toggle_value": "on"}],
            "feedback": {"key": "device.projector.power"},
            "visible_when": {"key": "var.mode", "operator": "eq", "value": "present"},
        },
    }
    assert [(ref["type"], ref["value"]) for ref in config_references({"buttons": [key]})] == [
        ("macro_ref", "lights_on"),
        ("state_key", "device.projector.input"),
        ("state_key", "device.projector.power"),
        ("state_key", "var.lights"),
        ("state_key", "device.projector.presence"),
        ("state_key", "var.mode"),
    ]


def test_a_key_a_locked_key_shadows_draws_nothing():
    config = {
        "global_buttons": [{"index": 0, "bindings": {"feedback": {"key": "var.locked"}}}],
        "buttons": [{"index": 0, "bindings": {"feedback": {"key": "device.projector.power"}}}],
    }
    assert _places(config, "device.projector.power") == []
    assert _places(config, "var.locked") == ["Key 1, on every page"]


def test_the_platform_reads_the_decks_answer():
    try:
        from openavc.core.plugin_config import ConfigReference
        from openavc.core.plugin_config import config_references as platform_references
        from openavc.core.plugin_loader import register_plugin_class, unregister_plugin_class
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout whose plugin_config reads config_references: {exc}")
    from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin

    plugin_id = StreamDeckPlugin.PLUGIN_INFO["id"]
    register_plugin_class(StreamDeckPlugin)
    try:
        config = {"buttons": [_key(0, _macro("lights_on"))], "dials": [{"index": 0, "cw": _macro("evening")}]}
        assert platform_references(plugin_id, config) == [
            ConfigReference("macro_ref", "lights_on", "Page 1, Key 1"),
            ConfigReference("macro_ref", "evening", "Dial 1"),
        ]
    finally:
        unregister_plugin_class(plugin_id)


def test_a_device_delete_on_the_platform_lists_the_keys_that_send_to_it():
    try:
        from openavc.core.device_references import find_device_references
        from openavc.core.plugin_config import project_config_references  # noqa: F401
        from openavc.core.plugin_loader import register_plugin_class, unregister_plugin_class
        from openavc.core.project_loader import ProjectConfig
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout whose device walk reads plugin settings: {exc}")
    from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin

    plugin_id = StreamDeckPlugin.PLUGIN_INFO["id"]
    register_plugin_class(StreamDeckPlugin)
    try:
        project = ProjectConfig.model_validate({
            "project": {"id": "p", "name": "P"},
            "plugins": {plugin_id: {"enabled": False, "config": {
                "buttons": [
                    _key(0, _command("projector"), _command("projector", "input_hdmi1")),
                    {"index": 1, "page": 1, "bindings": {"feedback": {"key": "device.projector.power"}}},
                ],
                "dials": [{"index": 1, "cw": _command("projector10")}],
            }}},
        })
        name = StreamDeckPlugin.PLUGIN_INFO["name"]
        assert [ref.message for ref in find_device_references(project, "projector")] == [
            f'Plugin "{name}": Page 1, Key 1',
            f'Plugin "{name}": Page 2, Key 2',
        ]
    finally:
        unregister_plugin_class(plugin_id)
