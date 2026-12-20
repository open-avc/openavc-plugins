"""The macros a deck's config runs, the devices it sends commands to and the
state keys it reads, for OpenAVC's delete check.

Before a macro, a device or a variable is deleted, OpenAVC lists what still
uses it, a plugin's settings included. A deck's keys sit in a layout no
settings schema describes, so OpenAVC asks the plugin class's
``config_references`` for them (``control_surfaces/streamdeck/references.py``):
one entry for each macro a key, a locked key, a dial or a touch strip zone
runs, each device it sends a command to, and each state key a key, a dial, a
zone, the info screen or a paging or brightness rule reads, placed the way
the Stream Deck view names it. A place lists only what the deck runs and
reads there.

The last tests hand the plugin class to OpenAVC's own readers (its
``core/plugin_config.config_references``, the device walk and the key
readers) from the checkout beside this one, so the answer's shape is the one
the platform reads; they skip without a checkout, and CI runs them on a fresh
clone of the platform.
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


def _keys_by_place(config):
    """Each place that reads a state key, with the keys it names, in order."""
    places = {}
    for ref in config_references(config):
        if ref["type"] == "state_key":
            places.setdefault(ref["where"], []).append(ref["value"])
    return places


def test_a_dial_names_the_key_each_of_its_adjusts_changes():
    config = {"dials": [
        {"index": 0, "adjust": {"key": "var.level"}, "pressed_adjust": {"key": "var.trim"}},
        {"index": 1, "pressed_adjust": {"key": "var.fine", "step": 0.1}},
        {"index": 2, "adjust": {"key": ""}, "pressed_adjust": {"step": 1}},
        {"index": 3, "adjust": "var.level"},
        {"index": None, "adjust": {"key": "var.unplaced"}},
    ]}
    assert _keys_by_place(config) == {"Dial 1": ["var.level", "var.trim"], "Dial 2": ["var.fine"]}


def test_a_dial_names_what_it_runs_then_the_keys_it_changes():
    config = {"dials": [{"index": 0, "press": _macro("lights_on"), "adjust": {"key": "var.level"}}]}
    assert [(ref["type"], ref["value"]) for ref in config_references(config)] == [
        ("macro_ref", "lights_on"), ("state_key", "var.level"),
    ]


def test_a_touch_strip_zone_names_what_it_shows_and_the_key_its_drag_changes():
    zone = {
        "label_source": "device.projector.input",
        "value_source": "device.projector.lamp_hours",
        "feedback": {"key": "var.alarm"},
        "drag_adjust": {"key": "var.level", "fader": True, "min": 0, "max": 100},
    }
    config = {"touchscreen": {"zones": [{"label": "Fixed"}, zone, {"drag_adjust": {"key": ""}}]}}
    assert _keys_by_place(config) == {"Touch strip, Zone 2": [
        "device.projector.input", "device.projector.lamp_hours", "var.alarm",
        "device.projector.presence", "var.level",
    ]}


def test_the_info_screen_names_the_key_it_shows():
    config = {"info_strip": {"source": "state", "key": "device.projector.power"}}
    assert _keys_by_place(config) == {"Info screen": ["device.projector.power", "device.projector.presence"]}


def test_the_info_screens_two_items_are_named_as_the_view_names_them():
    config = {"info_strip": {"items": [
        "not an item",
        {"key": "var.room_temp"},
        {"source": "text", "text": "Welcome", "feedback": {"key": "var.alarm"}},
        {"key": "var.not_shown"},
    ]}}
    assert _keys_by_place(config) == {
        "Info screen, Left item": ["var.room_temp"],
        "Info screen, Right item": ["var.alarm"],
    }


def test_an_info_screen_that_reads_nothing_is_not_named():
    for info in ({"source": "text", "text": "Welcome"}, {"source": "blank"}, "clock", {"items": []}):
        assert config_references({"info_strip": info}) == []


def test_each_paging_and_brightness_rule_is_numbered_as_the_view_numbers_it():
    config = {
        "auto_page": [
            {"page": 1, "when": {"key": "var.mode", "operator": "eq", "value": "off"}},
            "not a rule",
            {"page": 2, "when": {"any": [
                {"key": "device.projector.power", "operator": "eq", "value": "on"},
                {"key": "var.mode", "operator": "eq", "value": "present"},
            ]}},
        ],
        "auto_brightness": [
            {"level": 20, "when": {"key": "var.night", "operator": "truthy"}},
            {"level": 90},
        ],
    }
    assert _keys_by_place(config) == {
        "Page automation, Rule 1": ["var.mode"],
        "Page automation, Rule 3": ["device.projector.power", "var.mode"],
        "Brightness automation, Rule 1": ["var.night"],
    }


def test_a_rule_list_that_is_no_list_reads_nothing():
    config = {"auto_page": {"page": 1, "when": {"key": "var.mode"}}, "auto_brightness": "dim"}
    assert config_references(config) == []


def test_every_part_of_a_layout_is_read_in_the_order_the_view_shows_it():
    reads = {"key": "var.mode", "operator": "truthy"}
    layout = {
        "buttons": [{"index": 0, "bindings": {"feedback": {"key": "var.mode"}}}],
        "global_buttons": [{"index": 1, "bindings": {"visible_when": reads}}],
        "dials": [{"index": 0, "adjust": {"key": "var.mode"}}],
        "touchscreen": {"zones": [{"value_source": "var.mode"}]},
        "info_strip": {"key": "var.mode"},
        "auto_page": [{"page": 1, "when": reads}],
        "auto_brightness": [{"level": 10, "when": reads}],
    }
    config = {"deck_names": {"AL12": "Lectern"}, "decks": {"AL12": layout}}
    assert _places(config, "var.mode") == [
        "Lectern: Page 1, Key 1", "Lectern: Key 2, on every page", "Lectern: Dial 1",
        "Lectern: Touch strip, Zone 1", "Lectern: Info screen", "Lectern: Page automation, Rule 1",
        "Lectern: Brightness automation, Rule 1",
    ]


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


def _project_with_deck(config):
    from openavc.core.project_loader import ProjectConfig
    from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin

    plugin_id = StreamDeckPlugin.PLUGIN_INFO["id"]
    return ProjectConfig.model_validate({
        "project": {"id": "p", "name": "P"},
        "plugins": {plugin_id: {"enabled": False, "config": config}},
    })


@pytest.fixture
def deck_registered():
    try:
        from openavc.core.plugin_loader import register_plugin_class, unregister_plugin_class
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout: {exc}")
    from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin

    register_plugin_class(StreamDeckPlugin)
    yield StreamDeckPlugin.PLUGIN_INFO["name"]
    unregister_plugin_class(StreamDeckPlugin.PLUGIN_INFO["id"])


def test_a_device_delete_on_the_platform_lists_every_part_that_reads_the_device(deck_registered):
    try:
        from openavc.core.device_references import find_device_references
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout whose device walk reads plugin settings: {exc}")
    reads_power = {"key": "device.projector.power", "operator": "eq", "value": "on"}
    project = _project_with_deck({
        "touchscreen": {"zones": [{"value_source": "device.projector.lamp_hours"}]},
        "info_strip": {"items": [{"key": "var.room_temp"}, {"key": "device.projector.input"}]},
        "auto_page": [{"page": 1, "when": reads_power}],
        "auto_brightness": [{"level": 10, "when": {"key": "var.night"}}, {"level": 90, "when": reads_power}],
    })
    assert [ref.message for ref in find_device_references(project, "projector")] == [
        f'Plugin "{deck_registered}": Touch strip, Zone 1',
        f'Plugin "{deck_registered}": Info screen, Right item',
        f'Plugin "{deck_registered}": Page automation, Rule 1',
        f'Plugin "{deck_registered}": Brightness automation, Rule 2',
    ]


def test_a_variable_only_a_dial_changes_is_in_use_on_the_platform(deck_registered):
    try:
        from openavc.cloud.tools.key_reads import plugin_settings_reading
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout whose key readers read plugin settings: {exc}")
    project = _project_with_deck({
        "dials": [{"index": 0, "pressed_adjust": {"key": "var.trim"}}],
        "touchscreen": {"zones": [{"drag_adjust": {"key": "var.trim"}}]},
    })
    assert [found["message"] for found in plugin_settings_reading(project, "var.trim")] == [
        f'Plugin "{deck_registered}": Dial 1',
        f'Plugin "{deck_registered}": Touch strip, Zone 1',
    ]


def _set(key, value="on"):
    return {"action": "state.set", "key": key, "value": value}


def test_a_key_a_dial_and_a_zone_name_the_variable_their_set_variable_writes():
    config = {
        "buttons": [_key(0, _set("var.scene"), _macro("lights_on"))],
        "dials": [{"index": 0, "cw": _set("var.scene", "up")}],
        "touchscreen": {"zones": [{"touch": _set("var.scene")}]},
    }
    assert [(ref["type"], ref["value"], ref["where"]) for ref in config_references(config)] == [
        ("state_key", "var.scene", "Page 1, Key 1"),
        ("macro_ref", "lights_on", "Page 1, Key 1"),
        ("state_key", "var.scene", "Dial 1"),
        ("state_key", "var.scene", "Touch strip, Zone 1"),
    ]


def test_a_set_variable_the_deck_does_not_write_names_nothing():
    config = {"buttons": [
        _key(0, _set("device.projector.power")),
        _key(1, _set("plugin.streamdeck.mode")),
        _key(2, _set("")),
        _key(3, {"action": "state.set", "key": 5}),
        _key(4, _macro("evening"), mode="tap_hold", hold_action=_set("var.held"), hold_threshold_ms=500),
        _key(5, _macro("evening"), off_action=_set("var.not_sent")),
    ]}
    assert _keys_by_place(config) == {"Page 1, Key 5": ["var.held"]}


def test_a_variable_only_a_set_variable_writes_is_in_use_on_the_platform(deck_registered):
    try:
        from openavc.cloud.tools.key_reads import plugin_settings_reading
    except ImportError as exc:
        pytest.skip(f"needs an OpenAVC checkout whose key readers read plugin settings: {exc}")
    project = _project_with_deck({"buttons": [_key(0, _set("var.scene"))]})
    assert [found["message"] for found in plugin_settings_reading(project, "var.scene")] == [
        f'Plugin "{deck_registered}": Page 1, Key 1',
    ]
