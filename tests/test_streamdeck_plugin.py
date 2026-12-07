"""
Tests for the Elgato Stream Deck plugin's state-driven logic.

Covers the parts that don't need physical hardware or the StreamDeck/PIL
libraries:
- the vendored condition evaluator (operators + type coercion)
- condition key extraction (single / any / all)
- visible_when evaluation and the button-visibility helper
- auto_page rule evaluation (first match wins, clamping, no match)
- subscription key collection (feedback + toggle + visible_when + auto_page)
- dial turn/push routing, adjust clamping, touchscreen zones
- Neo touch keys (color-only) and the info strip
- auto-brightness rules and idle dim
- multi-deck sessions (per-serial config, state, and teardown)

The plugin's start()/render paths need the StreamDeck + PIL libraries and a
physical deck, so they aren't exercised here. These tests bind a PluginAPI
directly (mirroring PluginTestHarness.start_plugin) without calling start(),
which is what pulls in those libraries.

Run from the openavc-plugins root: pytest tests/test_streamdeck_plugin.py -v
"""

import itertools
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

# The openavc checkout on the import path, for PluginAPI / the test harness.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402
from _reach_devices import OWN, PINNED, needs_network  # noqa: E402

add_platform_to_path()

# plugins root, so the plugin imports by its package path
_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

# The plugin module imports only the standard library at import time
# (StreamDeck/PIL are imported lazily inside start()), so it always imports.
from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin  # noqa: E402
from control_surfaces.streamdeck.conditions import (  # noqa: E402
    SURFACE,
    condition_state_keys,
    eval_operator,
)
from control_surfaces.streamdeck.virtual_deck import VIRTUAL_MODELS  # noqa: E402
from control_surfaces.streamdeck.declared_decks import virtual_deck_entries  # noqa: E402
from control_surfaces.streamdeck.dials import live_adjust  # noqa: E402
from control_surfaces.streamdeck.looks import hex_to_rgb, lighten_hex  # noqa: E402
from control_surfaces.streamdeck.key_entries import press_actions  # noqa: E402
from control_surfaces.streamdeck.key_press import press_entry, press_entry_at  # noqa: E402
from control_surfaces.streamdeck.pages import key_target_page  # noqa: E402
from control_surfaces.streamdeck.screens import info_items  # noqa: E402
from control_surfaces.streamdeck.watch_keys import button_watches_key  # noqa: E402
import control_surfaces.streamdeck.streamdeck_plugin as sd_module  # noqa: E402
from control_surfaces.streamdeck.looks import (  # noqa: E402
    METER_DEFAULT_COLOR,
    Look,
    meter_fill,
)
import control_surfaces.streamdeck.net_deck as net_deck  # noqa: E402

try:
    from openavc.core.plugin_api import PluginAPI
    from openavc.core.plugin_registry import PluginRegistry
    from openavc.core.state_store import StateStore
    from openavc.core.event_bus import EventBus
    from openavc.core.plugin_test_harness import MockDeviceManager, MockMacroEngine
except ModuleNotFoundError:
    pytest.skip(
        "openavc repo not available as sibling directory",
        allow_module_level=True,
    )


# ──── Helpers ────


def _make_plugin_with_recorders(config=None):
    """Build a StreamDeckPlugin bound to a real StateStore via PluginAPI.

    Returns (plugin, state_store, macro_engine, device_manager) so a test can
    assert what the plugin executed. start() is intentionally not called (that
    is what pulls in the StreamDeck/PIL libraries and needs hardware).
    """
    state = StateStore()
    events = EventBus()
    state.set_event_bus(events)
    registry = PluginRegistry("streamdeck")
    macros = MockMacroEngine()
    devices = MockDeviceManager()
    logs: list[dict] = []
    api = PluginAPI(
        plugin_id="streamdeck",
        capabilities=StreamDeckPlugin.PLUGIN_INFO["capabilities"],
        config=config or {},
        registry=registry,
        state_store=state,
        event_bus=events,
        macro_engine=macros,
        device_manager=devices,
        platform_id="test",
        log_fn=lambda pid, msg, level="info": logs.append({"level": level, "message": msg}),
    )
    plugin = StreamDeckPlugin()
    plugin.api = api
    plugin._test_logs = logs  # captured log entries, for assertions
    return plugin, state, macros, devices


def _make_plugin(config=None):
    """Build a StreamDeckPlugin bound to a real StateStore via PluginAPI.

    Returns (plugin, state_store). start() is intentionally not called.
    """
    plugin, state, _macros, _devices = _make_plugin_with_recorders(config)
    return plugin, state


def _session_for(plugin, deck=None):
    """Create and register a _DeckSession the way _open_deck would.

    Most logic tests need a session but no hardware; with deck=None every
    render path stays inert (the guards check session.deck).
    """
    session = sd_module._DeckSession(deck)
    if deck is not None:
        session.serial = deck.get_serial_number() or "unknown"
        session.model = deck.deck_type()
        session.device_id = deck.id() if hasattr(deck, "id") else f"fake-{id(deck)}"
    else:
        session.device_id = f"session-{id(session)}"
    plugin._sessions[session.device_id] = session
    return session


# ──── Vendored operator evaluator ────


def test_eval_operator_eq_ne_strings():
    assert eval_operator("eq", "on", "on") is True
    assert eval_operator("eq", "on", "off") is False
    assert eval_operator("ne", "on", "off") is True
    assert eval_operator("ne", "on", "on") is False


def test_eval_operator_numeric_string_coercion():
    # Strings that look like numbers compare numerically, not lexically.
    assert eval_operator("gt", "10", "5") is True
    assert eval_operator("lt", "10", "5") is False
    assert eval_operator("gte", "5", "5") is True
    assert eval_operator("lte", "5", "5") is True
    assert eval_operator("eq", 5, "5") is True


def test_eval_operator_bool_coercion():
    assert eval_operator("eq", True, "on") is True
    assert eval_operator("eq", False, "off") is True
    assert eval_operator("eq", True, "off") is False


def test_eval_operator_truthy_falsy():
    assert eval_operator("truthy", 1, None) is True
    assert eval_operator("truthy", 0, None) is False
    assert eval_operator("truthy", "", None) is False
    assert eval_operator("falsy", 0, None) is True
    assert eval_operator("falsy", "x", None) is False


def test_eval_operator_none_guards():
    assert eval_operator("gt", None, 5) is False
    assert eval_operator("lt", 5, None) is False


def test_eval_operator_aliases():
    assert eval_operator("equals", "a", "a") is True
    assert eval_operator(">", "10", "5") is True


def test_eval_operator_unknown_raises():
    with pytest.raises(ValueError):
        eval_operator("bogus", 1, 1)


# ──── Condition key extraction ────


def test_condition_state_keys_single():
    assert condition_state_keys({"key": "device.a.power", "operator": "eq", "value": "on"}) == [
        "device.a.power"
    ]


def test_condition_state_keys_any_all_nested():
    cond = {"any": [{"key": "a"}, {"all": [{"key": "b"}, {"key": "c"}]}]}
    assert condition_state_keys(cond) == ["a", "b", "c"]


def test_condition_state_keys_add_the_key_a_value_names():
    """A change to the key a condition's value names can change its answer too."""
    cond = {"any": [
        {"key": "device.proj.power", "operator": "eq", "value": "$var.wanted"},
        {"key": "var.level", "operator": "gt", "value": "$var.level"},
        {"key": "var.mode", "operator": "eq", "value": "$"},
    ]}
    assert condition_state_keys(cond) == ["device.proj.power", "var.wanted", "var.level", "var.mode"]


def test_condition_state_keys_empty_and_invalid():
    assert condition_state_keys(None) == []
    assert condition_state_keys({}) == []
    assert condition_state_keys({"any": []}) == []


# ──── _eval_condition (single / any / all) ────


@pytest.mark.asyncio
async def test_eval_condition_single():
    plugin, state = _make_plugin()
    state.set("device.proj.power", "on", source="test")
    assert await plugin._eval_condition({"key": "device.proj.power", "operator": "eq", "value": "on"}) is True
    assert await plugin._eval_condition({"key": "device.proj.power", "operator": "eq", "value": "off"}) is False


@pytest.mark.asyncio
async def test_eval_condition_compares_with_the_key_its_value_names():
    plugin, state = _make_plugin()
    state.set("device.proj.power", "on", source="test")
    state.set("var.wanted", "on", source="test")
    cond = {"key": "device.proj.power", "operator": "eq", "value": "$var.wanted"}
    assert await plugin._eval_condition(cond) is True
    state.set("var.wanted", "off", source="test")
    assert await plugin._eval_condition(cond) is False
    assert await plugin._eval_condition({**cond, "operator": "ne"}) is True


@pytest.mark.asyncio
async def test_eval_condition_truthy_on_unset_key():
    plugin, _ = _make_plugin()
    # Unset key reads as None -> truthy is False, falsy is True.
    assert await plugin._eval_condition({"key": "var.missing", "operator": "truthy"}) is False
    assert await plugin._eval_condition({"key": "var.missing", "operator": "falsy"}) is True


@pytest.mark.asyncio
async def test_eval_condition_any_or():
    plugin, state = _make_plugin()
    state.set("var.a", "no", source="test")
    state.set("var.b", "yes", source="test")
    cond = {"any": [
        {"key": "var.a", "operator": "eq", "value": "yes"},
        {"key": "var.b", "operator": "eq", "value": "yes"},
    ]}
    assert await plugin._eval_condition(cond) is True
    state.set("var.b", "no", source="test")
    assert await plugin._eval_condition(cond) is False


@pytest.mark.asyncio
async def test_eval_condition_all_and():
    plugin, state = _make_plugin()
    state.set("var.a", "yes", source="test")
    state.set("var.b", "yes", source="test")
    cond = {"all": [
        {"key": "var.a", "operator": "eq", "value": "yes"},
        {"key": "var.b", "operator": "eq", "value": "yes"},
    ]}
    assert await plugin._eval_condition(cond) is True
    state.set("var.b", "no", source="test")
    assert await plugin._eval_condition(cond) is False


@pytest.mark.asyncio
async def test_eval_condition_empty_groups_ask_nothing_as_on_the_panel():
    """A group with no condition in it asks nothing, so a block with only
    that is a condition with no key, which is false: the panel hides the
    same control."""
    plugin, _ = _make_plugin()
    assert await plugin._eval_condition({"all": []}) is False
    assert await plugin._eval_condition({"any": []}) is False


@pytest.mark.asyncio
async def test_eval_condition_a_key_beside_a_group_holds_when_both_do():
    plugin, state = _make_plugin()
    state.set("var.a", "yes", source="test")
    state.set("var.b", "yes", source="test")
    for group in ("any", "all"):
        cond = {"key": "var.a", "value": "yes", group: [{"key": "var.b", "value": "yes"}]}
        assert await plugin._eval_condition(cond) is True
        assert await plugin._eval_condition({**cond, "value": "no"}) is False
        assert await plugin._eval_condition(
            {**cond, group: [{"key": "var.b", "value": "no"}]}
        ) is False


@pytest.mark.asyncio
async def test_eval_condition_both_groups_must_hold():
    plugin, state = _make_plugin()
    state.set("var.a", "yes", source="test")
    state.set("var.b", "no", source="test")
    every = [{"key": "var.a", "value": "yes"}]
    one_of = [{"key": "var.b", "value": "yes"}, {"key": "var.b", "value": "no"}]
    assert await plugin._eval_condition({"all": every, "any": one_of}) is True
    assert await plugin._eval_condition({"all": every, "any": one_of[:1]}) is False
    assert await plugin._eval_condition(
        {"all": [{"key": "var.a", "value": "no"}], "any": one_of}
    ) is False


@pytest.mark.asyncio
async def test_eval_condition_reads_a_block_inside_a_group_as_a_block():
    """The deck reads a group's condition that is itself a block the same way,
    at any depth."""
    plugin, state = _make_plugin()
    state.set("var.a", "yes", source="test")
    state.set("var.b", "yes", source="test")
    inner = {"key": "var.a", "value": "yes", "any": [{"key": "var.b", "value": "yes"}]}
    assert await plugin._eval_condition({"all": [inner]}) is True
    state.set("var.b", "no", source="test")
    assert await plugin._eval_condition({"all": [inner]}) is False


@pytest.mark.asyncio
async def test_eval_condition_unknown_operator_is_false():
    plugin, state = _make_plugin()
    state.set("var.a", "x", source="test")
    assert await plugin._eval_condition({"key": "var.a", "operator": "bogus", "value": "x"}) is False


@pytest.mark.asyncio
async def test_eval_condition_an_operator_that_is_not_text_is_false():
    """An operator written as a list, a map or a number is no operator: the
    key stays hidden and the rule never matches, as with a word nobody knows."""
    plugin, state = _make_plugin()
    state.set("var.a", 2, source="test")
    for op in (["gt"], {"op": "gt"}, 3):
        assert await plugin._eval_condition({"key": "var.a", "operator": op, "value": 1}) is False
        with pytest.raises(ValueError):
            eval_operator(op, 2, 1)


@pytest.mark.asyncio
async def test_eval_condition_missing_key_is_false():
    plugin, _ = _make_plugin()
    assert await plugin._eval_condition({"operator": "eq", "value": "on"}) is False
    assert await plugin._eval_condition("not a dict") is False


# ──── _is_button_visible ────


@pytest.mark.asyncio
async def test_is_button_visible_no_condition():
    plugin, _ = _make_plugin()
    assert await plugin._is_button_visible({"index": 0}) is True
    assert await plugin._is_button_visible({"index": 0, "bindings": {}}) is True


@pytest.mark.asyncio
async def test_is_button_visible_with_condition():
    plugin, state = _make_plugin()
    state.set("device.proj.power", "off", source="test")
    btn = {"index": 1, "bindings": {"visible_when": {"key": "device.proj.power", "operator": "eq", "value": "on"}}}
    assert await plugin._is_button_visible(btn) is False
    state.set("device.proj.power", "on", source="test")
    assert await plugin._is_button_visible(btn) is True


@pytest.mark.asyncio
async def test_a_key_shown_while_a_device_is_not_on_shows_before_it_reports():
    """A key's visibility shows or hides: a reading that has not arrived is
    unequal to every value, as on a touch panel, so a key shown while the
    power is not on shows, and one shown while it is on stays hidden."""
    plugin, state = _make_plugin()
    def shown_when(op):
        return {"index": 1, "bindings": {"visible_when": {
            "key": "device.proj.power", "operator": op, "value": "On"}}}
    assert await plugin._is_button_visible(shown_when("ne")) is True
    assert await plugin._is_button_visible(shown_when("eq")) is False
    state.set("device.proj.power", "on", source="test")
    assert await plugin._is_button_visible(shown_when("ne")) is False
    assert await plugin._is_button_visible(shown_when("eq")) is True


# ──── _evaluate_auto_page ────


@pytest.mark.asyncio
async def test_auto_page_first_match_wins():
    config = {
        "auto_page": [
            {"page": 1, "when": {"key": "device.proj.power", "operator": "eq", "value": "on"}},
            {"page": 0, "when": {"key": "device.proj.power", "operator": "ne", "value": "on"}},
        ]
    }
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)

    state.set("device.proj.power", "on", source="test")
    assert await plugin._evaluate_auto_page(session) == 1

    state.set("device.proj.power", "off", source="test")
    assert await plugin._evaluate_auto_page(session) == 0


@pytest.mark.asyncio
async def test_auto_page_order_matters():
    # Both rules match; the first one in the array wins.
    config = {
        "auto_page": [
            {"page": 2, "when": {"key": "var.x", "operator": "truthy"}},
            {"page": 3, "when": {"key": "var.x", "operator": "truthy"}},
        ]
    }
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    state.set("var.x", "1", source="test")
    assert await plugin._evaluate_auto_page(session) == 2


@pytest.mark.asyncio
async def test_auto_page_makes_no_decision_before_the_device_reports():
    """A page rule acts: a reading that has not arrived is neither equal nor
    not equal, so a rule for "not on" waits for the device, as a macro does."""
    config = {"auto_page": [
        {"page": 1, "when": {"key": "device.proj.power", "operator": "ne", "value": "on"}},
    ]}
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    assert await plugin._evaluate_auto_page(session) is None
    state.set("device.proj.power", "off", source="test")
    assert await plugin._evaluate_auto_page(session) == 1


@pytest.mark.asyncio
async def test_auto_page_no_match_returns_none():
    config = {"auto_page": [{"page": 1, "when": {"key": "var.x", "operator": "eq", "value": "yes"}}]}
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    state.set("var.x", "no", source="test")
    assert await plugin._evaluate_auto_page(session) is None


@pytest.mark.asyncio
async def test_auto_page_target_creates_its_page():
    # Pages are emergent: a rule referencing page 99 means pages 0..99 exist,
    # so the rule lands exactly where it points.
    config = {"auto_page": [{"page": 99, "when": {"key": "var.x", "operator": "truthy"}}]}
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    state.set("var.x", "1", source="test")
    assert await plugin._evaluate_auto_page(session) == 99


@pytest.mark.asyncio
async def test_auto_page_absent_or_malformed():
    plugin, _ = _make_plugin({})
    session = _session_for(plugin)
    assert await plugin._evaluate_auto_page(session) is None

    plugin2, state = _make_plugin({"auto_page": [{"page": 1}, {"when": {"key": "a"}}, "junk"]})
    session2 = _session_for(plugin2)
    state.set("a", "1", source="test")
    # Entries missing page or when are skipped; nothing valid matches.
    assert await plugin2._evaluate_auto_page(session2) is None


# ──── _setup_feedback_subscriptions key collection ────


@pytest.mark.asyncio
async def test_subscriptions_collect_all_key_sources():
    config = {
        "buttons": [
            {
                "index": 0,
                "page": 0,
                "bindings": {
                    "feedback": {"key": "device.a.power"},
                    "press": [{"action": "macro", "macro": "m", "mode": "toggle", "toggle_key": "device.a.mute"}],
                    "visible_when": {"key": "device.a.online", "operator": "truthy"},
                },
            },
            {"index": 1, "page": 0, "bindings": {"feedback": {"key": "var.status"}}},
        ],
        "auto_page": [
            {"page": 1, "when": {"any": [{"key": "device.b.power"}, {"key": "device.c.power"}]}},
        ],
    }
    plugin, _ = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)

    # Auto-page keys tracked separately
    assert session.watch.auto_page == {"device.b.power", "device.c.power"}

    # One subscription per unique watched key: feedback, toggle_key, the
    # presence of the device they report from, visible_when, second
    # feedback, 2 auto_page keys = 7
    assert len(session.feedback_subs) == 7


@pytest.mark.asyncio
async def test_subscriptions_empty_config():
    plugin, _ = _make_plugin({})
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.auto_page == set()
    assert session.feedback_subs == []


# ──── press_actions normalization ────


def test_press_actions_list():
    assert press_actions(
        {"press": [{"action": "macro", "macro": "a"}, {"action": "macro", "macro": "b"}]}
    ) == [{"action": "macro", "macro": "a"}, {"action": "macro", "macro": "b"}]


def test_press_actions_single_dict_wrapped():
    assert press_actions({"press": {"action": "macro", "macro": "a"}}) == [
        {"action": "macro", "macro": "a"}
    ]


def test_press_actions_absent_or_invalid():
    assert press_actions({}) == []
    assert press_actions({"press": None}) == []
    assert press_actions("not a dict") == []
    # Non-dict entries inside the array are dropped.
    assert press_actions({"press": ["x", {"action": "macro", "macro": "a"}]}) == [
        {"action": "macro", "macro": "a"}
    ]


def test_the_press_reads_its_first_action_object_wherever_it_sits():
    assert press_entry_at([{"action": "macro"}, {"mode": "toggle"}]) == 0
    assert press_entry_at({"action": "macro"}) == 0
    assert press_entry_at(["x", 5, None, {"mode": "toggle"}]) == 3
    assert press_entry_at([{}]) == 0
    for press in (["x"], [], None, "x", 5):
        assert press_entry_at(press) is None, press
    first = {"mode": "toggle", "toggle_key": "var.on"}
    assert press_entry({"press": ["x", first, {"mode": "tap"}]}) is first
    assert press_entry({"press": ["x"]}) == {}


# ──── Press execution: tap fires every action, in order ────


@pytest.mark.asyncio
async def test_tap_fires_all_actions_in_order():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "first"},
        {"action": "macro", "macro": "second"},
    ]}}]}
    plugin, _state, macros, _devices = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["first", "second"]


@pytest.mark.asyncio
async def test_tap_fires_only_on_press_not_release():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "m"},
    ]}}]}
    plugin, _state, macros, _devices = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, False)  # release
    assert macros.executed == []
    await plugin._on_key_change(session, None, 0, True)   # press
    assert macros.executed == ["m"]


@pytest.mark.asyncio
async def test_hidden_button_fires_nothing():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {
        "press": [{"action": "macro", "macro": "m"}],
        "visible_when": {"key": "device.p.power", "operator": "eq", "value": "on"},
    }}]}
    plugin, state, macros, _devices = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("device.p.power", "off", source="test")
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == []
    # Visible again -> fires normally.
    state.set("device.p.power", "on", source="test")
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["m"]


@pytest.mark.asyncio
async def test_toggle_fires_off_action_when_active_else_primary():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "turn_on", "mode": "toggle",
         "toggle_key": "device.p.power", "toggle_value": "on",
         "off_action": {"action": "macro", "macro": "turn_off"}},
        # Every action runs on the press, as on a touch panel; the Off action
        # alone runs while the toggle is on.
        {"action": "macro", "macro": "extra"},
    ]}}]}
    plugin, state, macros, _devices = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("device.p.power", "on", source="test")
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["turn_off"]
    state.set("device.p.power", "off", source="test")
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["turn_off", "turn_on", "extra"]


@pytest.mark.asyncio
async def test_toggle_ignores_release():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "on", "mode": "toggle",
         "toggle_key": "var.x", "toggle_value": "1",
         "off_action": {"action": "macro", "macro": "off"}},
    ]}}]}
    plugin, _state, macros, _devices = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, False)
    assert macros.executed == []


# ──── state.set scope (mirrors the panel plugin bridge) ────


@pytest.mark.asyncio
async def test_state_set_writes_own_plugin_namespace():
    plugin, state, _m, _d = _make_plugin_with_recorders()
    session = _session_for(plugin)
    await plugin._execute_action(
        session, {"action": "state.set", "key": "plugin.streamdeck.mode", "value": "show"}, 0)
    assert state.get("plugin.streamdeck.mode") == "show"


@pytest.mark.asyncio
async def test_state_set_writes_var_via_variable_set():
    plugin, state, _m, _d = _make_plugin_with_recorders()
    session = _session_for(plugin)
    await plugin._execute_action(
        session, {"action": "state.set", "key": "var.volume", "value": 42}, 0)
    assert state.get("var.volume") == 42


@pytest.mark.asyncio
async def test_state_set_drops_foreign_device_key_with_warning():
    plugin, state, _m, _d = _make_plugin_with_recorders()
    session = _session_for(plugin)
    await plugin._execute_action(
        session, {"action": "state.set", "key": "device.proj.power", "value": "on"}, 0)
    # The confused-deputy write is dropped, not applied.
    assert state.get("device.proj.power") is None
    assert any(e["level"] == "warning" for e in plugin._test_logs)


@pytest.mark.asyncio
async def test_state_set_drops_other_plugin_namespace():
    plugin, state, _m, _d = _make_plugin_with_recorders()
    session = _session_for(plugin)
    await plugin._execute_action(
        session, {"action": "state.set", "key": "plugin.other.x", "value": "y"}, 0)
    assert state.get("plugin.other.x") is None


@pytest.mark.asyncio
async def test_tap_runs_state_set_alongside_macro():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "state.set", "key": "var.scene", "value": "movie"},
        {"action": "macro", "macro": "dim_lights"},
    ]}}]}
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, True)
    assert state.get("var.scene") == "movie"
    assert macros.executed == ["dim_lights"]


# ──── navigate (deck pages) ────


@pytest.mark.asyncio
async def test_navigate_next_and_prev_page():
    # A named page 1 exists, so next/prev have somewhere to go.
    plugin, state, _m, _d = _make_plugin_with_recorders({"page_names": {"1": "Audio"}})
    session = _session_for(plugin)
    await plugin._execute_action(session, {"action": "navigate", "page": "__next_page__"}, 0)
    assert session.current_page == 1
    assert state.get("plugin.streamdeck.current_page") == 1
    await plugin._execute_action(session, {"action": "navigate", "page": "__prev_page__"}, 0)
    assert session.current_page == 0


@pytest.mark.asyncio
async def test_navigate_to_page_index():
    plugin, state, _m, _d = _make_plugin_with_recorders({"page_names": {"2": "Lights"}})
    session = _session_for(plugin)
    await plugin._execute_action(session, {"action": "navigate", "page": "2"}, 0)
    assert session.current_page == 2
    assert state.get("plugin.streamdeck.current_page") == 2
    # A non-numeric, non-special target is ignored (no crash, no move).
    await plugin._execute_action(session, {"action": "navigate", "page": "garbage"}, 0)
    assert session.current_page == 2
    # A target past the last existing page clamps to it.
    await plugin._execute_action(session, {"action": "navigate", "page": "9"}, 0)
    assert session.current_page == 2


@pytest.mark.asyncio
async def test_navigate_clamps_when_only_one_page_exists():
    # Fresh config: a single page, so next stays put (relative targets do
    # not create pages — only config references do).
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin)
    await plugin._execute_action(session, {"action": "navigate", "page": "__next_page__"}, 0)
    assert session.current_page == 0


# ──── Watchdog: connect / unplug recovery / late connect ────
#
# A non-visual fake deck (is_visual() False, like a Pedal) lets us exercise
# the open/teardown path without PIL or the StreamDeck library: rendering is
# skipped for non-visual decks, so no image code runs.


class _FakeDeck:
    def __init__(self, serial="ABC123"):
        self._open = False
        self._connected = True
        self.serial = serial
        self.closed = False
        self.brightness = None
        self.key_cb = None

    def id(self):
        return f"hid-{self.serial}"

    def open(self):
        self._open = True

    def reset(self):
        pass

    def close(self):
        self._open = False
        self.closed = True

    def is_open(self):
        return self._open

    def connected(self):
        return self._connected

    def is_visual(self):
        return False  # skip rendering -> no PIL needed

    def deck_type(self):
        return "Stream Deck Pedal"

    def get_serial_number(self):
        return self.serial

    def key_count(self):
        return 3

    def key_layout(self):
        return (1, 3)

    def dial_count(self):
        return 0

    def touch_key_count(self):
        return 0

    def is_touch(self):
        return False

    def set_brightness(self, b):
        self.brightness = b

    def set_key_callback_async(self, cb, loop=None):
        self.key_cb = cb


class _FakeManager:
    def __init__(self, decks):
        self._decks = decks

    def enumerate(self):
        return list(self._decks)


class _FakeStreamDeck:
    """Stand-in for the StreamDeck module's DeviceManager factory."""

    def __init__(self, decks):
        self._decks = decks

    def DeviceManager(self):
        return _FakeManager(self._decks)


@pytest.mark.asyncio
async def test_watchdog_opens_deck_when_present(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    deck = _FakeDeck()
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([deck]))
    await plugin._watchdog()
    session = plugin._primary_session()
    assert session is not None and session.deck is deck
    assert deck.is_open()
    assert state.get("plugin.streamdeck.connected") is True
    assert state.get("plugin.streamdeck.model") == "Stream Deck Pedal"


@pytest.mark.asyncio
async def test_watchdog_recovers_after_unplug(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    deck = _FakeDeck()
    fake_sd = _FakeStreamDeck([deck])
    monkeypatch.setattr(sd_module, "StreamDeck", fake_sd)

    await plugin._watchdog()
    assert plugin._primary_session().deck is deck

    # Unplug: the library closes the deck object and it stops enumerating.
    deck._open = False
    deck._connected = False
    fake_sd._decks = []
    await plugin._watchdog()
    assert plugin._sessions == {}
    assert state.get("plugin.streamdeck.connected") is False
    assert deck.closed is True

    # A deck reappears -> the same watchdog re-opens it.
    deck2 = _FakeDeck(serial="XYZ789")
    fake_sd._decks = [deck2]
    await plugin._watchdog()
    assert plugin._primary_session().deck is deck2
    assert state.get("plugin.streamdeck.connected") is True
    assert state.get("plugin.streamdeck.serial") == "XYZ789"


# ──── Hardware detection: geometry published to state ────


@pytest.mark.asyncio
async def test_open_deck_publishes_detected_geometry(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([_FakeDeck()]))
    await plugin._watchdog()
    assert state.get("plugin.streamdeck.rows") == 1
    assert state.get("plugin.streamdeck.columns") == 3
    assert state.get("plugin.streamdeck.key_count") == 3
    assert state.get("plugin.streamdeck.dial_count") == 0
    assert state.get("plugin.streamdeck.touch_key_count") == 0
    assert state.get("plugin.streamdeck.has_touchscreen") is False


class _FakePlusDeck(_FakeDeck):
    """Plus-shaped fake: 4x2 LCD keys, 4 dials, a touchscreen.

    is_visual() stays False (from _FakeDeck) so render paths skip PIL;
    the strip-render test uses _VisualPlusDeck below.
    """

    def __init__(self, serial="PLUS01"):
        super().__init__(serial)
        self.dial_cb = None
        self.touch_cb = None

    def deck_type(self):
        return "Stream Deck +"

    def key_count(self):
        return 8

    def key_layout(self):
        return (2, 4)

    def dial_count(self):
        return 4

    def is_touch(self):
        return True

    def touchscreen_image_format(self):
        return {"size": (800, 100), "format": "JPEG"}

    def set_dial_callback_async(self, cb, loop=None):
        self.dial_cb = cb

    def set_touchscreen_callback_async(self, cb, loop=None):
        self.touch_cb = cb


@pytest.mark.asyncio
async def test_open_deck_publishes_dials_and_touchscreen(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([_FakePlusDeck()]))
    await plugin._watchdog()
    assert state.get("plugin.streamdeck.model") == "Stream Deck +"
    assert state.get("plugin.streamdeck.rows") == 2
    assert state.get("plugin.streamdeck.columns") == 4
    assert state.get("plugin.streamdeck.dial_count") == 4
    assert state.get("plugin.streamdeck.has_touchscreen") is True


@pytest.mark.asyncio
async def test_open_deck_wires_dial_and_touch_callbacks(monkeypatch):
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plus = _FakePlusDeck()
    basic = _FakeDeck()
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([plus]))
    await plugin._watchdog()
    assert plus.dial_cb is not None
    assert plus.touch_cb is not None
    # A deck without dials/touch never gets those callbacks registered
    # (the basic fake has no setter methods, so wiring it would raise).
    plugin2, _s2, _m2, _d2 = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([basic]))
    await plugin2._watchdog()
    assert plugin2._primary_session().deck is basic


# ──── Dials: turn / push routing, adjust clamping ────


class _Evt:
    """Stand-in for the library's DialEventType/TouchscreenEventType members
    (the plugin matches events by their .name, never by enum identity)."""

    def __init__(self, name):
        self.name = name


TURN = _Evt("TURN")
PUSH = _Evt("PUSH")
TOUCH_SHORT = _Evt("SHORT")
TOUCH_DRAG = _Evt("DRAG")


@pytest.mark.asyncio
async def test_dial_turn_routes_cw_and_ccw_per_detent():
    config = {"dials": [{
        "index": 0,
        "cw": [{"action": "macro", "macro": "vol_up"}],
        "ccw": [{"action": "macro", "macro": "vol_down"}],
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert macros.executed == ["vol_up"]
    # A fast spin fires the action list once per detent moved.
    await plugin._on_dial_event(session, None, 0, TURN, -2)
    assert macros.executed == ["vol_up", "vol_down", "vol_down"]


@pytest.mark.asyncio
async def test_dial_per_detent_firing_is_capped():
    config = {"dials": [{
        "index": 0,
        "cw": [{"action": "macro", "macro": "up"}],
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, TURN, 20)
    assert macros.executed == ["up"] * 8


@pytest.mark.asyncio
async def test_dial_long_press_vs_quick_press():
    import asyncio as _asyncio
    config = {"dials": [{
        "index": 0,
        "press": [{"action": "macro", "macro": "mute"}],
        "long_press": [{"action": "macro", "macro": "reset"}],
        "hold_threshold_ms": 50,
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    # Quick tap: push fires nothing (deferred), quick release fires press.
    await plugin._on_dial_event(session, None, 0, PUSH, True)
    assert macros.executed == []
    await plugin._on_dial_event(session, None, 0, PUSH, False)
    assert macros.executed == ["mute"]
    # Held past the threshold: release fires long_press.
    await plugin._on_dial_event(session, None, 0, PUSH, True)
    await _asyncio.sleep(0.08)
    await plugin._on_dial_event(session, None, 0, PUSH, False)
    assert macros.executed == ["mute", "reset"]


@pytest.mark.asyncio
async def test_dial_push_and_turn_chords_fine_adjust():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.volume", "step": 5, "min": 0, "max": 100},
        "pressed_adjust": {"key": "var.volume", "step": 1, "min": 0, "max": 100},
        "press": [{"action": "macro", "macro": "mute"}],
    }]}
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    state.set("var.volume", 50, source="test")
    session = _session_for(plugin)
    # Held + turn: the fine (pressed) adjust applies, not the coarse one.
    await plugin._on_dial_event(session, None, 0, PUSH, True)
    await plugin._on_dial_event(session, None, 0, TURN, 2)
    assert state.get("var.volume") == 52
    # Releasing after a turn is a grip, not a click: press never fires.
    await plugin._on_dial_event(session, None, 0, PUSH, False)
    assert macros.executed == []
    # An ordinary turn still uses the coarse adjust.
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert state.get("var.volume") == 57


@pytest.mark.asyncio
async def test_dial_turn_while_held_suppresses_click_without_pressed_config():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.volume", "step": 2, "min": 0, "max": 100},
        "press": [{"action": "macro", "macro": "mute"}],
        "long_press": [{"action": "macro", "macro": "reset"}],
    }]}
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    state.set("var.volume", 10, source="test")
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, PUSH, True)
    # No pressed_* config: the turn acts normally (coarse adjust)...
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert state.get("var.volume") == 12
    # ...but the release still fires neither press nor long_press.
    await plugin._on_dial_event(session, None, 0, PUSH, False)
    assert macros.executed == []


@pytest.mark.asyncio
async def test_dial_push_fires_press_only_on_press():
    config = {"dials": [{
        "index": 1,
        "press": [{"action": "macro", "macro": "mute"}],
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 1, PUSH, False)  # release
    assert macros.executed == []
    await plugin._on_dial_event(session, None, 1, PUSH, True)
    assert macros.executed == ["mute"]


@pytest.mark.asyncio
async def test_dial_unconfigured_or_zero_turn_is_ignored():
    plugin, _state, macros, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, TURN, 3)
    await plugin._on_dial_event(session, None, 0, PUSH, True)
    await plugin._on_dial_event(session, None, 0, TURN, 0)
    assert macros.executed == []


@pytest.mark.asyncio
async def test_dial_adjust_steps_and_clamps():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.volume", "step": 2, "min": 0, "max": 10},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.volume", 8, source="test")

    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert state.get("var.volume") == 10

    # Already at max — clamped
    await plugin._on_dial_event(session, None, 0, TURN, 3)
    assert state.get("var.volume") == 10

    await plugin._on_dial_event(session, None, 0, TURN, -1)
    assert state.get("var.volume") == 8

    # Big CCW spin clamps at min
    await plugin._on_dial_event(session, None, 0, TURN, -50)
    assert state.get("var.volume") == 0


@pytest.mark.asyncio
async def test_dial_adjust_turn_magnitude_scales_step():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.level", "step": 1},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.level", 0, source="test")
    # 5 detents in one event (fast spin) moves 5 steps.
    await plugin._on_dial_event(session, None, 0, TURN, 5)
    assert state.get("var.level") == 5


@pytest.mark.asyncio
async def test_dial_adjust_unset_value_starts_at_min():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.fresh", "step": 1, "min": 20, "max": 30},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert state.get("var.fresh") == 21


@pytest.mark.asyncio
async def test_dial_adjust_respects_state_scope_rule():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "device.proj.volume", "step": 1},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    # Foreign namespace write is dropped with a warning, like state.set.
    assert state.get("device.proj.volume") is None
    assert any(e["level"] == "warning" for e in plugin._test_logs)


@pytest.mark.asyncio
async def test_dial_adjust_float_step():
    config = {"dials": [{
        "index": 0,
        "adjust": {"key": "var.gain", "step": 0.5},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.gain", 0, source="test")
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert state.get("var.gain") == 0.5
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    # Whole numbers come back as ints so state stays clean.
    assert state.get("var.gain") == 1


# ──── Touchscreen: zones, hit-testing, touch routing ────


@pytest.mark.asyncio
async def test_default_zones_follow_dials():
    config = {"dials": [
        {"index": 0, "label": "Volume", "adjust": {"key": "var.volume"}},
        {"index": 2, "label": "Mics", "adjust": {"key": "var.mic_gain"}},
    ]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    zones = plugin._touch_zones(session)
    # One zone per dial (the Plus has 4), evenly split across 800px.
    assert len(zones) == 4
    assert [z["x"] for z in zones] == [0, 200, 400, 600]
    assert all(z["w"] == 200 for z in zones)
    assert zones[0]["label"] == "Volume"
    assert zones[0]["value_source"] == "var.volume"
    assert zones[2]["label"] == "Mics"
    assert zones[1]["label"] == ""  # unconfigured dial -> empty zone


@pytest.mark.asyncio
async def test_explicit_zones_override_and_even_split():
    config = {"touchscreen": {"zones": [
        {"label": "A"}, {"label": "B"}, {"label": "C"},
    ]}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    zones = plugin._touch_zones(session)
    assert len(zones) == 3
    assert [z["x"] for z in zones] == [0, 266, 532]
    # Explicit pixel bounds win over the even split.
    config2 = {"touchscreen": {"zones": [
        {"label": "Wide", "x": 0, "w": 600}, {"label": "Narrow", "x": 600, "w": 200},
    ]}}
    plugin2, _s2, _m2, _d2 = _make_plugin_with_recorders(config2)
    session2 = _session_for(plugin2, _FakePlusDeck())
    zones2 = plugin2._touch_zones(session2)
    assert zones2[0]["w"] == 600
    assert zones2[1]["x"] == 600


@pytest.mark.asyncio
async def test_zone_hit_testing():
    config = {"touchscreen": {"zones": [
        {"label": "A"}, {"label": "B"}, {"label": "C"}, {"label": "D"},
    ]}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    assert plugin._zone_at(session, 0)["label"] == "A"
    assert plugin._zone_at(session, 199)["label"] == "A"
    assert plugin._zone_at(session, 200)["label"] == "B"
    assert plugin._zone_at(session, 750)["label"] == "D"
    assert plugin._zone_at(session, 9999) is None


@pytest.mark.asyncio
async def test_touch_event_runs_zone_actions():
    config = {"touchscreen": {"zones": [
        {"label": "A", "touch": [{"action": "macro", "macro": "zone_a"}]},
        {"label": "B", "touch": [{"action": "macro", "macro": "zone_b"}]},
    ]}}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 500, "y": 50})
    assert macros.executed == ["zone_b"]
    # Drag events and malformed payloads are ignored.
    await plugin._on_touchscreen_event(session, None, TOUCH_DRAG, {"x": 100, "y": 50})
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, "junk")
    assert macros.executed == ["zone_b"]


@pytest.mark.asyncio
async def test_default_zone_tap_mirrors_dial_press():
    config = {"dials": [{
        "index": 0, "label": "Volume",
        "adjust": {"key": "var.volume", "min": 0, "max": 100},
        "press": [{"action": "macro", "macro": "mute"}],
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    # Tap in dial 0's zone (x 0-199): fires the dial's press actions.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 50, "y": 50})
    assert macros.executed == ["mute"]
    # Long-press with nothing configured falls back the same way.
    await plugin._on_touchscreen_event(session, None, _Evt("LONG"), {"x": 50, "y": 50})
    assert macros.executed == ["mute", "mute"]
    # An unconfigured dial's zone still fires nothing.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 300, "y": 50})
    assert macros.executed == ["mute", "mute"]


@pytest.mark.asyncio
async def test_default_zone_touch_override_beats_press():
    config = {"dials": [{
        "index": 0,
        "press": [{"action": "macro", "macro": "mute"}],
        "touch": [{"action": "macro", "macro": "tap_action"}],
    }]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 50, "y": 50})
    assert macros.executed == ["tap_action"]


@pytest.mark.asyncio
async def test_touch_fader_tap_and_drag_set_absolute():
    config = {"touchscreen": {"zones": [{
        "label": "Vol",
        "drag_adjust": {
            "key": "var.volume", "step": 5, "min": 0, "max": 100, "fader": True,
        },
    }]}}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    # One full-width zone: tapping at 3/4 of it sets 75.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 600, "y": 50})
    assert state.get("var.volume") == 75
    # Positions snap to the step grid.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 423, "y": 50})
    assert state.get("var.volume") == 55
    # A drag lands on its end position (absolute), not relative detents.
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 600, "y": 50, "x_out": 0, "y_out": 50}
    )
    assert state.get("var.volume") == 0


@pytest.mark.asyncio
async def test_touch_fader_without_bounds_falls_back():
    config = {"touchscreen": {"zones": [{
        "drag_adjust": {"key": "var.volume", "step": 1, "fader": True},
    }]}}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    state.set("var.volume", 50, source="test")
    session = _session_for(plugin, _FakePlusDeck())
    # Tap: without bounds a position can't map to a value; nothing fires.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 600, "y": 50})
    assert state.get("var.volume") == 50
    # Drag falls back to relative stepping (80 px = 10 detents at step 1).
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 100, "y": 50, "x_out": 180, "y_out": 50}
    )
    assert state.get("var.volume") == 60


@pytest.mark.asyncio
async def test_touch_flash_marks_zone_and_clear_redraws(monkeypatch):
    import asyncio as _asyncio
    config = {"touchscreen": {"zones": [{"label": "A"}, {"label": "B"}]}}
    plugin, state, session, writes = _strip_render_rig(monkeypatch, config)
    await plugin._render_touchscreen(session)
    writes.clear()

    await plugin._flash_touch_zone(session, 1)
    assert 1 in session.flash_zones
    # The flash painted zone 1 immediately (partial write at its x offset).
    assert writes and writes[-1][1] == 400
    session.flash_zones[1].cancel()

    writes.clear()
    plugin._end_zone_flash(session, 1)
    assert 1 not in session.flash_zones
    # The clear scheduled a redraw of the same zone.
    await _asyncio.wait_for(session.strip_render_task, timeout=2)
    assert writes and writes[-1][1] == 400


def test_meter_resolution_rules():
    plugin, _state = _make_plugin({})
    # Explicit meter with explicit bounds.
    assert meter_fill({"min": 0, "max": 200}, 50) == (
        0.25, METER_DEFAULT_COLOR)
    # Bounds default from the surrounding adjust when the meter is implicit.
    assert meter_fill(
        None, 25, {"key": "var.v", "min": 0, "max": 50}) == (
        0.5, METER_DEFAULT_COLOR)
    # Implicit meter with no adjust bounds never draws.
    assert meter_fill(None, 25, {"key": "var.v"}) is None
    assert meter_fill(None, 25, None) is None
    # Explicit meter without bounds anywhere defaults to 0..100.
    assert meter_fill({}, 50) == (0.5, METER_DEFAULT_COLOR)
    assert meter_fill(True, 150) == (1.0, METER_DEFAULT_COLOR)
    # meter: false always disables; non-numeric values never draw.
    assert meter_fill(False, 50, {"min": 0, "max": 100}) is None
    assert meter_fill({}, "HDMI 1") is None
    assert meter_fill({}, None) is None
    # Clamping below min.
    assert meter_fill({"min": 10, "max": 20}, 5)[0] == 0.0


def test_meter_threshold_colors():
    plugin, _state = _make_plugin({})
    meter = {
        "min": 0, "max": 100, "color": "#00ff00",
        "thresholds": [
            {"above": 80, "color": "#ffaa00"},
            {"above": 95, "color": "#ff0000"},
        ],
    }
    assert meter_fill(meter, 50)[1] == "#00ff00"
    assert meter_fill(meter, 85)[1] == "#ffaa00"
    assert meter_fill(meter, 99)[1] == "#ff0000"


@pytest.mark.asyncio
async def test_default_zone_carries_dial_display_fields():
    config = {"dials": [{
        "index": 0, "label": "Volume", "icon": "volume-2", "unit": "%",
        "adjust": {"key": "var.volume", "min": 0, "max": 100},
    }]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    zones = plugin._touch_zones(session)
    assert zones[0]["icon"] == "volume-2"
    assert zones[0]["unit"] == "%"
    # The adjust declares bounds, so the zone meters automatically once the
    # value exists; with the value unset there is no bar yet.
    resolved = await plugin._resolve_display(zones[0], "#000", "#fff")
    assert resolved.meter is None
    state.set("var.volume", 70, source="test")
    resolved = await plugin._resolve_display(zones[0], "#000", "#fff")
    assert resolved.meter == (0.7, METER_DEFAULT_COLOR)


@pytest.mark.asyncio
async def test_resolve_display_value_unit_and_feedback():
    plugin, state = _make_plugin({})
    state.set("var.mic_gain", 42, source="test")
    state.set("device.amp.clip", True, source="test")
    element = {
        "label": "Mics", "value_source": "var.mic_gain", "unit": "dB",
        "drag_adjust": {"key": "var.mic_gain", "min": 0, "max": 100},
        "feedback": {
            "key": "device.amp.clip",
            "condition": {"equals": True},
            "style_active": {"bg_color": "#ff0000"},
            "style_inactive": {"bg_color": "#101010"},
        },
    }
    resolved = await plugin._resolve_display(element, "#000", "#fff")
    assert resolved.value_text == "42 dB"
    assert resolved.bg_color == "#ff0000"          # clip active -> red zone
    assert resolved.meter == (0.42, METER_DEFAULT_COLOR)
    state.set("device.amp.clip", False, source="test")
    resolved = await plugin._resolve_display(element, "#000", "#fff")
    assert resolved.bg_color == "#101010"
    # Percent units attach without a space.
    state.set("var.mic_gain", 50, source="test")
    element2 = {"value_source": "var.mic_gain", "unit": "%"}
    resolved2 = await plugin._resolve_display(element2, "#000", "#fff")
    assert resolved2.value_text == "50%"


@pytest.mark.asyncio
async def test_key_live_sources_watched_and_rendered():
    config = {"buttons": [{
        "index": 0, "page": 0, "label": "Mic 2",
        "label_source": "var.mic_name", "value_source": "var.mic_level",
        "meter": {"min": 0, "max": 100},
        "bindings": {"press": [{"action": "macro", "macro": "m"}]},
    }]}
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    btn = config["buttons"][0]
    assert button_watches_key(btn, "var.mic_name")
    assert button_watches_key(btn, "var.mic_level")
    assert not button_watches_key(btn, "var.other")
    # Both live sources are subscribed for re-render.
    assert len(session.feedback_subs) == 2


@pytest.mark.asyncio
async def test_zone_feedback_key_watched():
    config = {"touchscreen": {"zones": [{
        "label": "Amp", "feedback": {"key": "device.amp.clip"},
    }]}}
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert "device.amp.clip" in session.watch.touch_strip


@pytest.mark.asyncio
async def test_subscriptions_include_touch_strip_keys():
    config = {
        "dials": [{"index": 0, "adjust": {"key": "var.volume"}}],
        "touchscreen": {"zones": [
            {"label_source": "var.zone_label", "value_source": "var.mic_gain"},
        ]},
    }
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.touch_strip == {"var.volume", "var.zone_label", "var.mic_gain"}
    assert len(session.feedback_subs) == 3


@pytest.mark.asyncio
async def test_render_touchscreen_draws_zones(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    sent = {}

    class _FakePILHelper:
        @staticmethod
        def to_native_touchscreen_format(deck, img):
            sent["size"] = img.size
            return b"native-strip"

    monkeypatch.setattr(sd_module, "PILHelper", _FakePILHelper)

    class _VisualPlusDeck(_FakePlusDeck):
        def is_visual(self):
            return True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def set_touchscreen_image(self, image, x=0, y=0, w=0, h=0):
            sent["image"] = image
            sent["rect"] = (x, y, w, h)

    config = {"dials": [{"index": 0, "label": "Volume", "adjust": {"key": "var.volume"}}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    state.set("var.volume", 42, source="test")
    session = _session_for(plugin, _VisualPlusDeck())

    await plugin._render_touchscreen(session)
    assert sent["image"] == b"native-strip"
    assert sent["size"] == (800, 100)
    assert sent["rect"] == (0, 0, 800, 100)


def _strip_render_rig(monkeypatch, config):
    """Visual Plus deck + PIL patched in, recording every strip write."""
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    writes = []

    class _FakePILHelper:
        @staticmethod
        def to_native_touchscreen_format(deck, img):
            return img.size

        @staticmethod
        def to_native_screen_format(deck, img):
            return img.size

    monkeypatch.setattr(sd_module, "PILHelper", _FakePILHelper)

    class _VisualPlusDeck(_FakePlusDeck):
        def is_visual(self):
            return True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def set_touchscreen_image(self, image, x=0, y=0, w=0, h=0):
            writes.append((image, x, y, w, h))

    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _VisualPlusDeck())
    return plugin, state, session, writes


@pytest.mark.asyncio
async def test_partial_strip_render_ships_one_zone_region(monkeypatch):
    config = {"touchscreen": {"zones": [
        {"label": "A"}, {"label": "B", "value_source": "var.b"},
        {"label": "C"}, {"label": "D"},
    ]}}
    plugin, state, session, writes = _strip_render_rig(monkeypatch, config)
    state.set("var.b", 5, source="test")

    await plugin._render_touchscreen(session)
    assert writes[-1] == ((800, 100), 0, 0, 800, 100)
    assert session.strip_image is not None

    await plugin._render_strip_zone(session, 1)
    # Only zone 1's 200px region was encoded and shipped at its x offset.
    assert writes[-1] == ((200, 100), 200, 0, 200, 100)


@pytest.mark.asyncio
async def test_scheduled_strip_render_coalesces_and_targets_zones(monkeypatch):
    import asyncio as _asyncio
    config = {"touchscreen": {"zones": [
        {"label": "A", "value_source": "var.a"},
        {"label": "B", "value_source": "var.b"},
    ]}}
    plugin, state, session, writes = _strip_render_rig(monkeypatch, config)
    await plugin._render_touchscreen(session)
    writes.clear()

    # Two rapid changes to the same zone coalesce into one partial write.
    plugin._schedule_strip_render(session, [1])
    plugin._schedule_strip_render(session, [1])
    assert session.strip_render_task is not None
    await _asyncio.wait_for(session.strip_render_task, timeout=2)
    assert writes == [((400, 100), 400, 0, 400, 100)]

    # A full-strip request redraws everything once.
    writes.clear()
    plugin._schedule_strip_render(session, None)
    await _asyncio.wait_for(session.strip_render_task, timeout=2)
    assert writes == [((800, 100), 0, 0, 800, 100)]


def test_clock_text_has_time_and_date():
    time_str, date_str = StreamDeckPlugin._clock_text()
    assert ":" in time_str
    assert date_str  # e.g. "Wed Jun 10"


@pytest.mark.asyncio
async def test_strip_idle_modes():
    # Nothing configured -> clock.
    plugin, _state = _make_plugin({})
    session = _session_for(plugin, _FakePlusDeck())
    assert plugin._strip_idle_mode(session) == "clock"
    # Explicit blank opt-out.
    plugin2, _s2 = _make_plugin({"touchscreen": {"idle": "blank"}})
    session2 = _session_for(plugin2, _FakePlusDeck())
    assert plugin2._strip_idle_mode(session2) == "blank"
    # Any configured dial wakes the zones up.
    plugin3, _s3 = _make_plugin(
        {"dials": [{"index": 0, "adjust": {"key": "var.v"}}]}
    )
    session3 = _session_for(plugin3, _FakePlusDeck())
    assert plugin3._strip_idle_mode(session3) is None
    # Custom zones too.
    plugin4, _s4 = _make_plugin({"touchscreen": {"zones": [{"label": "A"}]}})
    session4 = _session_for(plugin4, _FakePlusDeck())
    assert plugin4._strip_idle_mode(session4) is None


@pytest.mark.asyncio
async def test_strip_idle_clock_renders_full_strip(monkeypatch):
    plugin, _state, session, writes = _strip_render_rig(monkeypatch, {})
    await plugin._render_touchscreen(session)
    assert writes[-1] == ((800, 100), 0, 0, 800, 100)
    # Partial zone renders redirect to the full idle repaint.
    writes.clear()
    await plugin._render_strip_zone(session, 0)
    assert writes[-1] == ((800, 100), 0, 0, 800, 100)


@pytest.mark.asyncio
async def test_info_idle_modes():
    plugin, _state = _make_plugin({})
    session = _session_for(plugin)
    assert plugin._info_idle_mode(session) == "clock"
    plugin2, _s2 = _make_plugin({"info_strip": {"source": "blank"}})
    session2 = _session_for(plugin2)
    assert plugin2._info_idle_mode(session2) == "blank"
    plugin3, _s3 = _make_plugin(
        {"info_strip": {"source": "state", "key": "var.temp"}}
    )
    session3 = _session_for(plugin3)
    assert plugin3._info_idle_mode(session3) is None
    plugin4, _s4 = _make_plugin(
        {"info_strip": {"items": [{"value_source": "var.a"}]}}
    )
    session4 = _session_for(plugin4)
    assert plugin4._info_idle_mode(session4) is None
    plugin5, _s5 = _make_plugin({"info_strip": {"source": "clock"}})
    session5 = _session_for(plugin5)
    assert plugin5._info_idle_mode(session5) == "clock"


def test_info_strip_items_split_and_legacy():
    # Two items split the screen; sources normalize like zones.
    items = info_items(
        {"items": [
            {"label": "Temp", "key": "var.temp"},
            {"source": "text", "text": "Room A"},
        ]},
        248,
    )
    assert [(i["x"], i["w"]) for i in items] == [(0, 124), (124, 124)]
    assert items[0]["value_source"] == "var.temp"
    assert items[1]["value_static"] == "Room A"
    # More than two items: the screen fits two.
    many = info_items(
        {"items": [{"label": str(n)} for n in range(4)]}, 248
    )
    assert len(many) == 2
    # Legacy single shape -> one full-width element.
    legacy = info_items(
        {"source": "state", "key": "var.x", "label": "X"}, 248
    )
    assert legacy[0]["x"] == 0 and legacy[0]["w"] == 248
    assert legacy[0]["value_source"] == "var.x"


@pytest.mark.asyncio
async def test_clock_tick_rerenders_on_minute_change(monkeypatch):
    plugin, _state, session, writes = _strip_render_rig(monkeypatch, {})
    session.clock_minute = -1
    await plugin._tick_clock(session)
    assert writes  # idle clock painted
    count = len(writes)
    # Same minute again: no extra render.
    await plugin._tick_clock(session)
    assert len(writes) == count


@pytest.mark.asyncio
async def test_info_items_subscriptions_collected():
    config = {"info_strip": {"items": [
        {"value_source": "var.temp"},
        {"label_source": "var.room", "feedback": {"key": "var.alert"}},
    ]}}
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.info_strip == {"var.temp", "var.room", "var.alert"}


# ──── Neo: touch keys (color-only) + info strip ────


class _FakeNeoDeck(_FakeDeck):
    """Neo-shaped fake: 8 LCD keys (2x4), 2 color-only touch keys, an info
    screen. is_visual() is True; image/color setters are recorders. Touch-key
    rendering goes through set_key_color, which needs no PIL."""

    def __init__(self, serial="NEO01"):
        super().__init__(serial)
        self.key_images = {}
        self.key_colors = {}
        self.screen_image = None

    def deck_type(self):
        return "Stream Deck Neo"

    def key_count(self):
        return 8

    def key_layout(self):
        return (2, 4)

    def touch_key_count(self):
        return 2

    def is_visual(self):
        return True

    def screen_image_format(self):
        return {"size": (248, 58), "format": "JPEG"}

    def key_image_format(self):
        return {"size": (96, 96), "format": "JPEG"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def set_key_image(self, key, image):
        self.key_images[key] = image

    def set_key_color(self, key, r, g, b):
        self.key_colors[key] = (r, g, b)

    def set_screen_image(self, image):
        self.screen_image = image


def test_hex_color_parsing():
    assert hex_to_rgb("#ff0000") == (255, 0, 0)
    assert hex_to_rgb("00ff00") == (0, 255, 0)
    assert hex_to_rgb("#0f0") == (0, 255, 0)
    assert hex_to_rgb("junk") == (0, 0, 0)
    assert hex_to_rgb(None) == (0, 0, 0)
    assert lighten_hex("#000000", 0.25) == "#3f3f3f"


@pytest.mark.asyncio
async def test_touch_key_renders_color_not_image():
    config = {"buttons": [{"index": 8, "page": 0, "bg_color": "#ff0000",
                           "bindings": {"press": [{"action": "macro", "macro": "m"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._render_button(session, 8)
    assert session.deck.key_colors[8] == (255, 0, 0)
    assert 8 not in session.deck.key_images


@pytest.mark.asyncio
async def test_touch_key_unassigned_goes_dark():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._render_button(session, 9)
    assert session.deck.key_colors[9] == (0, 0, 0)


@pytest.mark.asyncio
async def test_touch_key_hidden_goes_dark():
    config = {"buttons": [{"index": 8, "page": 0, "bg_color": "#ff0000", "bindings": {
        "visible_when": {"key": "var.show", "operator": "truthy"},
    }}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    state.set("var.show", "", source="test")
    await plugin._render_button(session, 8)
    assert session.deck.key_colors[8] == (0, 0, 0)


@pytest.mark.asyncio
async def test_touch_key_feedback_drives_color():
    config = {"buttons": [{"index": 9, "page": 0, "bg_color": "#111111", "bindings": {
        "feedback": {
            "key": "var.mute",
            "condition": {"equals": "1"},
            "style_active": {"bg_color": "#00ff00"},
        },
    }}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    state.set("var.mute", "1", source="test")
    await plugin._render_button(session, 9)
    assert session.deck.key_colors[9] == (0, 255, 0)
    state.set("var.mute", "0", source="test")
    await plugin._render_button(session, 9)
    assert session.deck.key_colors[9] == (17, 17, 17)


@pytest.mark.asyncio
async def test_touch_key_press_fires_actions_and_highlights():
    config = {"buttons": [{"index": 8, "page": 0, "bg_color": "#000000",
                           "bindings": {"press": [{"action": "macro", "macro": "m"}]}}]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._on_key_change(session, None, 8, True)
    assert macros.executed == ["m"]
    # While held, the key color is brightened toward white.
    assert session.deck.key_colors[8] == (63, 63, 63)
    await plugin._on_key_change(session, None, 8, False)
    assert session.deck.key_colors[8] == (0, 0, 0)


@pytest.mark.asyncio
async def test_open_deck_publishes_info_screen_and_touch_keys(monkeypatch):
    class _NonVisualNeo(_FakeNeoDeck):
        def is_visual(self):
            return False  # skip rendering -> no PIL needed

    plugin, state, _m, _d = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([_NonVisualNeo()]))
    await plugin._watchdog()
    assert state.get("plugin.streamdeck.touch_key_count") == 2
    assert state.get("plugin.streamdeck.has_info_screen") is True


@pytest.mark.asyncio
async def test_render_all_buttons_covers_touch_keys(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    class _FakePILHelper:
        @staticmethod
        def to_native_key_format(deck, img):
            return b"native-key"

    monkeypatch.setattr(sd_module, "PILHelper", _FakePILHelper)

    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._render_all_buttons(session)
    # 8 LCD keys get images, 2 touch keys get colors.
    assert sorted(session.deck.key_images) == list(range(8))
    assert sorted(session.deck.key_colors) == [8, 9]


@pytest.mark.asyncio
async def test_info_strip_renders_state_value(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    sent = {}

    class _FakePILHelper:
        @staticmethod
        def to_native_screen_format(deck, img):
            sent["size"] = img.size
            return b"native-screen"

    monkeypatch.setattr(sd_module, "PILHelper", _FakePILHelper)

    config = {"info_strip": {"source": "state", "key": "var.temp", "label": "Temp"}}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    state.set("var.temp", 72, source="test")
    session = _session_for(plugin, _FakeNeoDeck())

    await plugin._render_info_strip(session)
    assert session.deck.screen_image == b"native-screen"
    assert sent["size"] == (248, 58)


@pytest.mark.asyncio
async def test_info_strip_skipped_on_deck_without_screen(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    monkeypatch.setattr(sd_module, "Image", img_mod)

    class _NoScreenDeck(_FakeNeoDeck):
        def screen_image_format(self):
            return {"size": (0, 0), "format": ""}

    plugin, _state, _m, _d = _make_plugin_with_recorders(
        {"info_strip": {"source": "text", "text": "hi"}}
    )
    session = _session_for(plugin, _NoScreenDeck())
    await plugin._render_info_strip(session)
    assert session.deck.screen_image is None


@pytest.mark.asyncio
async def test_info_strip_state_key_is_watched():
    config = {"info_strip": {"source": "state", "key": "var.temp"}}
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.info_strip == {"var.temp"}
    assert len(session.feedback_subs) == 1

    # A static-text strip watches nothing.
    plugin2, _s2 = _make_plugin({"info_strip": {"source": "text", "text": "Room A"}})
    session2 = _session_for(plugin2)
    await plugin2._setup_feedback_subscriptions(session2)
    assert session2.watch.info_strip == set()
    assert session2.feedback_subs == []


# ──── Brightness: auto rules + idle dim ────


@pytest.mark.asyncio
async def test_brightness_rule_first_match_wins():
    config = {
        "brightness": 70,
        "auto_brightness": [
            {"level": 20, "when": {"key": "var.night", "operator": "truthy"}},
            {"level": 90, "when": {"key": "var.night", "operator": "falsy"}},
        ],
    }
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    state.set("var.night", "1", source="test")
    assert await plugin._current_brightness_level(session) == 20
    state.set("var.night", "", source="test")
    assert await plugin._current_brightness_level(session) == 90


@pytest.mark.asyncio
async def test_brightness_no_match_uses_base_and_clamps():
    config = {"brightness": 70, "auto_brightness": [
        {"level": 150, "when": {"key": "var.x", "operator": "truthy"}}]}
    plugin, state = _make_plugin(config)
    session = _session_for(plugin)
    # No rule matches -> base brightness.
    assert await plugin._current_brightness_level(session) == 70
    # Match -> level clamped to 100.
    state.set("var.x", "1", source="test")
    assert await plugin._current_brightness_level(session) == 100
    # Malformed rules are skipped (no when / not a dict).
    plugin2, _ = _make_plugin({"auto_brightness": ["junk", {"level": 5}], "brightness": 40})
    session2 = _session_for(plugin2)
    assert await plugin2._current_brightness_level(session2) == 40


@pytest.mark.asyncio
async def test_brightness_rule_keys_watched_and_applied():
    config = {"brightness": 70, "auto_brightness": [
        {"level": 25, "when": {"key": "var.movie", "operator": "truthy"}}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.brightness == {"var.movie"}

    state.set("var.movie", "1", source="test")
    await plugin._on_state_change(session, "var.movie", "1", None)
    assert session.deck.brightness == 25

    state.set("var.movie", "", source="test")
    await plugin._on_state_change(session, "var.movie", "", "1")
    assert session.deck.brightness == 70


@pytest.mark.asyncio
async def test_idle_dim_after_timeout_and_wake_on_input():
    import asyncio as _a
    config = {"brightness": 70, "idle_dim": {"after_seconds": 10, "level": 5}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    now = _a.get_event_loop().time()
    session.last_input = now - 11

    await plugin._check_idle_dim(session)
    assert session.idle_dimmed is True
    assert session.deck.brightness == 5

    # Any input wakes the deck, restores brightness, resets the timer.
    await plugin._on_key_change(session, None, 0, True)
    assert session.idle_dimmed is False
    assert session.deck.brightness == 70
    assert session.last_input >= now


@pytest.mark.asyncio
async def test_idle_dim_waits_for_timeout():
    import asyncio as _a
    config = {"idle_dim": {"after_seconds": 1000, "level": 5}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    session.last_input = _a.get_event_loop().time()
    await plugin._check_idle_dim(session)
    assert session.idle_dimmed is False
    assert session.deck.brightness is None  # untouched


@pytest.mark.asyncio
async def test_watchdog_tick_drives_idle_dim(monkeypatch):
    config = {"idle_dim": {"after_seconds": 10, "level": 5}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    deck = _FakeDeck()
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([deck]))
    await plugin._watchdog()  # opens the deck, applies base brightness
    assert deck.brightness == 70
    session = plugin._primary_session()
    session.last_input -= 11
    await plugin._watchdog()  # healthy tick doubles as the idle clock
    assert session.idle_dimmed is True
    assert deck.brightness == 5


@pytest.mark.asyncio
async def test_dial_input_wakes_idle_dimmed_deck():
    config = {"brightness": 60, "idle_dim": {"after_seconds": 10, "level": 0}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakeNeoDeck())
    session.idle_dimmed = True
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert session.idle_dimmed is False
    assert session.deck.brightness == 60


# ──── Multi-deck: sessions, per-serial config and state ────


@pytest.mark.asyncio
async def test_two_decks_open_with_per_serial_state(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    deck_a = _FakeDeck(serial="AAA")
    deck_b = _FakePlusDeck(serial="BBB")
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([deck_a, deck_b]))
    await plugin._watchdog()

    assert len(plugin._sessions) == 2
    assert state.get("plugin.streamdeck.deck_count") == 2
    assert state.get("plugin.streamdeck.deck_serials") == "AAA,BBB"
    # Singleton keys track the primary (first-connected) deck.
    assert state.get("plugin.streamdeck.serial") == "AAA"
    assert state.get("plugin.streamdeck.model") == "Stream Deck Pedal"
    # Per-serial keys exist for both decks.
    assert state.get("plugin.streamdeck.AAA.connected") is True
    assert state.get("plugin.streamdeck.BBB.connected") is True
    assert state.get("plugin.streamdeck.AAA.dial_count") == 0
    assert state.get("plugin.streamdeck.BBB.dial_count") == 4
    assert state.get("plugin.streamdeck.BBB.model") == "Stream Deck +"


@pytest.mark.asyncio
async def test_decks_mirror_flat_config_by_default(monkeypatch):
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "shared"}]}}]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    monkeypatch.setattr(
        sd_module, "StreamDeck",
        _FakeStreamDeck([_FakeDeck(serial="AAA"), _FakeDeck(serial="BBB")]),
    )
    await plugin._watchdog()
    sess_a, sess_b = plugin._sessions.values()
    await plugin._on_key_change(sess_a, None, 0, True)
    await plugin._on_key_change(sess_b, None, 0, True)
    # Without a decks override, both decks run the same (flat) assignments.
    assert macros.executed == ["shared", "shared"]


@pytest.mark.asyncio
async def test_decks_override_gives_independent_assignments(monkeypatch):
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "main_cfg"}]}}],
        "decks": {"BBB": {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "deck_b"}]}}]}},
    }
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    monkeypatch.setattr(
        sd_module, "StreamDeck",
        _FakeStreamDeck([_FakeDeck(serial="AAA"), _FakeDeck(serial="BBB")]),
    )
    await plugin._watchdog()
    sess_a, sess_b = plugin._sessions.values()
    await plugin._on_key_change(sess_a, None, 0, True)
    assert macros.executed == ["main_cfg"]
    await plugin._on_key_change(sess_b, None, 0, True)
    assert macros.executed == ["main_cfg", "deck_b"]


@pytest.mark.asyncio
async def test_decks_have_independent_pages(monkeypatch):
    # Pages 0..2 exist via a page name; each deck moves through them alone.
    plugin, state, _m, _d = _make_plugin_with_recorders({"page_names": {"2": "Lights"}})
    monkeypatch.setattr(
        sd_module, "StreamDeck",
        _FakeStreamDeck([_FakeDeck(serial="AAA"), _FakeDeck(serial="BBB")]),
    )
    await plugin._watchdog()
    sess_a, sess_b = plugin._sessions.values()

    await plugin._change_page(sess_b, 2)
    assert sess_b.current_page == 2
    assert sess_a.current_page == 0
    assert state.get("plugin.streamdeck.BBB.current_page") == 2
    assert state.get("plugin.streamdeck.AAA.current_page") == 0
    # The singleton key tracks the primary deck (AAA), which didn't move.
    assert state.get("plugin.streamdeck.current_page") == 0


@pytest.mark.asyncio
async def test_removing_one_deck_leaves_other_running(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    deck_a = _FakeDeck(serial="AAA")
    deck_b = _FakeDeck(serial="BBB")
    fake_sd = _FakeStreamDeck([deck_a, deck_b])
    monkeypatch.setattr(sd_module, "StreamDeck", fake_sd)
    await plugin._watchdog()
    assert len(plugin._sessions) == 2

    # Unplug B only.
    deck_b._open = False
    deck_b._connected = False
    fake_sd._decks = [deck_a]
    await plugin._watchdog()

    assert len(plugin._sessions) == 1
    assert plugin._primary_session().deck is deck_a
    assert state.get("plugin.streamdeck.AAA.connected") is True
    assert state.get("plugin.streamdeck.BBB.connected") is False
    assert state.get("plugin.streamdeck.deck_serials") == "AAA"
    assert state.get("plugin.streamdeck.deck_count") == 1
    assert state.get("plugin.streamdeck.connected") is True
    assert deck_b.closed is True
    assert deck_a.is_open()


@pytest.mark.asyncio
async def test_primary_failover_when_first_deck_leaves(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    deck_a = _FakeDeck(serial="AAA")
    deck_b = _FakePlusDeck(serial="BBB")
    fake_sd = _FakeStreamDeck([deck_a, deck_b])
    monkeypatch.setattr(sd_module, "StreamDeck", fake_sd)
    await plugin._watchdog()
    assert state.get("plugin.streamdeck.serial") == "AAA"

    # The primary deck goes away -> the singleton keys fail over to BBB.
    deck_a._open = False
    deck_a._connected = False
    fake_sd._decks = [deck_b]
    await plugin._watchdog()

    assert state.get("plugin.streamdeck.connected") is True
    assert state.get("plugin.streamdeck.serial") == "BBB"
    assert state.get("plugin.streamdeck.model") == "Stream Deck +"
    assert state.get("plugin.streamdeck.dial_count") == 4


@pytest.mark.asyncio
async def test_watchdog_no_deck_stays_disconnected(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([]))
    await plugin._watchdog()
    assert plugin._sessions == {}
    assert state.get("plugin.streamdeck.connected") in (None, False)


@pytest.mark.asyncio
async def test_watchdog_skips_while_opening(monkeypatch):
    # The re-entrancy guard prevents a second open while one is in progress.
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([_FakeDeck()]))
    plugin._opening = True
    await plugin._watchdog()
    assert plugin._sessions == {}  # guard short-circuited the open


# ──── Virtual decks + live mirror + simulated input ────


def _patch_pil(monkeypatch):
    """Wire real PIL + a recording PILHelper, as _lazy_import() would."""
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    class _FakePILHelper:
        @staticmethod
        def to_native_key_format(deck, img):
            return b"native-key"

        @staticmethod
        def to_native_screen_format(deck, img):
            return b"native-screen"

        @staticmethod
        def to_native_touchscreen_format(deck, img):
            return b"native-strip"

    monkeypatch.setattr(sd_module, "PILHelper", _FakePILHelper)


@pytest.mark.asyncio
async def test_virtual_deck_materializes_from_config(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"virtual_decks": [{"model": "Stream Deck Neo", "serial": "VIRT-1"}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    # No StreamDeck library at all (sd_module.StreamDeck is None) — the
    # enumerate failure is swallowed and virtual decks still open.
    await plugin._watchdog()

    session = plugin._primary_session()
    assert session is not None and session.is_virtual
    assert state.get("plugin.streamdeck.connected") is True
    assert state.get("plugin.streamdeck.model") == "Stream Deck Neo"
    assert state.get("plugin.streamdeck.serial") == "VIRT-1"
    assert state.get("plugin.streamdeck.VIRT-1.virtual") is True
    assert state.get("plugin.streamdeck.rows") == 2
    assert state.get("plugin.streamdeck.touch_key_count") == 2
    assert state.get("plugin.streamdeck.has_info_screen") is True

    # Virtual decks always mirror: rendered key images are stored as PNGs.
    assert ("VIRT-1", "key_0") in plugin._mirror_blobs
    assert ("VIRT-1", "screen") in plugin._mirror_blobs
    data, media = plugin._mirror_blobs[("VIRT-1", "key_0")]
    assert media == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"

    # The debounced render_version bump lands shortly after rendering.
    import asyncio as _a
    await _a.sleep(0.08)
    assert state.get("plugin.streamdeck.VIRT-1.render_version") >= 1


@pytest.mark.asyncio
async def test_virtual_deck_removed_from_config_tears_down(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"virtual_decks": [{"model": "Stream Deck Pedal", "serial": "VIRT-2"}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    await plugin._watchdog()
    assert plugin._primary_session() is not None

    plugin.api._config["virtual_decks"] = []
    await plugin._watchdog()
    assert plugin._sessions == {}
    assert state.get("plugin.streamdeck.connected") is False


def test_virtual_deck_entries_validation():
    plugin, _state = _make_plugin({"virtual_decks": [
        {"model": "Stream Deck XL", "serial": "A B/C.D"},   # sanitized -> ABCD
        {"model": "Bogus Model", "serial": "NOPE"},          # unknown model
        {"model": "Stream Deck XL", "serial": "ABCD"},       # duplicate of #1
        "junk",
    ]})
    assert plugin._virtual_deck_entries() == [
        {"model": "Stream Deck XL", "serial": "ABCD"},
    ]


def test_a_virtual_deck_model_that_is_not_text_makes_no_deck():
    # The watchdog reads this list at the top of every tick, so a model it
    # cannot look up must be skipped, not stop every deck's health check.
    plugin, _state = _make_plugin({"virtual_decks": [
        {"model": ["Stream Deck XL"], "serial": "A"},
        {"model": {"name": "Stream Deck XL"}, "serial": "B"},
        {"model": "Stream Deck XL", "serial": "A"},
    ]})
    assert plugin._virtual_deck_entries() == [
        {"model": "Stream Deck XL", "serial": "A"},
    ]


# Every shape an entry of virtual_decks can take, and lists of them, for the
# check and the watchdog to read alike.
_VIRTUAL_ENTRIES = [
    None, True, 3, "Stream Deck XL", ["Stream Deck XL"], {},
    {"model": "Stream Deck XL", "serial": "A"},
    {"model": "Stream Deck Mini", "serial": "A"},
    {"model": "Stream Deck XL", "serial": "A b"},
    {"model": "Stream Deck XL", "serial": "Ab"},
    {"model": "Stream Deck XL", "serial": "!!"},
    {"model": "Stream Deck XL"},
    {"model": "bogus", "serial": "A"},
    {"model": "bogus", "serial": "C"},
    {"model": None, "serial": "C"},
    {"model": 7, "serial": "C"},
    {"model": True, "serial": "C"},
    {"model": ["Stream Deck XL"], "serial": "C"},
    {"model": {"Stream Deck XL": 1}, "serial": "C"},
    {"model": "Stream Deck Neo", "serial": "C"},
    {"model": "Stream Deck Neo", "serial": 5},
    {"model": "Stream Deck Neo", "serial": ["D"]},
]


def _virtual_lists():
    """Every list of one or two entries, and every seventh of three."""
    yield from itertools.product(_VIRTUAL_ENTRIES, repeat=1)
    yield from itertools.product(_VIRTUAL_ENTRIES, repeat=2)
    yield from itertools.islice(itertools.product(_VIRTUAL_ENTRIES, repeat=3), 0, None, 7)


def test_the_check_names_exactly_the_virtual_entries_the_watchdog_skips():
    for entries in _virtual_lists():
        raw = [dict(e) if isinstance(e, dict) else e for e in entries]
        made = virtual_deck_entries(raw)
        problems = StreamDeckPlugin.validate_config({"virtual_decks": raw})
        named = {
            i for i in range(len(raw))
            if any(p.startswith((f"virtual_decks[{i}] ", f"virtual_decks[{i}]:")) for p in problems)
        }
        assert len(made) + len(named) == len(raw), (raw, made, problems)


def test_virtual_deck_serial_sanitized():
    plugin, _state = _make_plugin({"virtual_decks": [
        {"model": "Stream Deck Mini", "serial": "My Deck.1"},
        {"model": "Stream Deck Neo", "serial": "Desk_2-b"},
    ]})
    entries = plugin._virtual_deck_entries()
    assert entries == [
        {"model": "Stream Deck Mini", "serial": "MyDeck1"},
        {"model": "Stream Deck Neo", "serial": "Desk_2-b"},
    ]


@pytest.mark.asyncio
async def test_simulate_input_key_tap_fires_actions(monkeypatch):
    _patch_pil(monkeypatch)
    config = {
        "virtual_decks": [{"model": "Stream Deck Neo", "serial": "VIRT-1"}],
        "buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "hello"}]}}],
    }
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    await plugin._watchdog()

    await plugin._on_context_action(
        "plugin.streamdeck.action.simulate_input",
        {"serial": "VIRT-1", "type": "key", "index": 0},
    )
    assert macros.executed == ["hello"]

    # Unknown serial logs a warning and fires nothing.
    await plugin._on_context_action(
        "plugin.streamdeck.action.simulate_input",
        {"serial": "GHOST", "type": "key", "index": 0},
    )
    assert macros.executed == ["hello"]


@pytest.mark.asyncio
async def test_simulate_input_dials_and_touch_on_virtual_plus(monkeypatch):
    _patch_pil(monkeypatch)
    config = {
        "virtual_decks": [{"model": "Stream Deck +", "serial": "VPLUS"}],
        "dials": [{"index": 0, "adjust": {"key": "var.volume", "step": 5, "min": 0, "max": 100}}],
        "touchscreen": {"zones": [
            {"label": "A", "touch": [{"action": "macro", "macro": "zone_a"}]},
        ]},
    }
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    state.set("var.volume", 50, source="test")
    await plugin._watchdog()

    await plugin._simulate_input({"serial": "VPLUS", "type": "dial_turn", "index": 0, "amount": 2})
    assert state.get("var.volume") == 60
    await plugin._simulate_input({"serial": "VPLUS", "type": "touch", "x": 100})
    assert macros.executed == ["zone_a"]


@pytest.mark.asyncio
async def test_simulate_touch_long_and_drag(monkeypatch):
    _patch_pil(monkeypatch)
    config = {
        "virtual_decks": [{"model": "Stream Deck +", "serial": "VPLUS"}],
        "touchscreen": {"zones": [{
            "label": "A",
            "touch": [{"action": "macro", "macro": "tap_a"}],
            "long_touch": [{"action": "macro", "macro": "long_a"}],
            "drag_adjust": {"key": "var.level", "step": 1, "min": 0, "max": 100},
        }]},
    }
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    state.set("var.level", 50, source="test")
    await plugin._watchdog()

    await plugin._simulate_input(
        {"serial": "VPLUS", "type": "touch", "x": 100, "touch_type": "long"}
    )
    assert macros.executed == ["long_a"]

    # 80px of drag travel = 10 detents at 8px each, step 1.
    await plugin._simulate_input(
        {"serial": "VPLUS", "type": "touch", "x": 100, "x_out": 180,
         "touch_type": "drag"}
    )
    assert state.get("var.level") == 60

    # A drag without x_out is malformed and ignored.
    await plugin._simulate_input(
        {"serial": "VPLUS", "type": "touch", "x": 100, "touch_type": "drag"}
    )
    assert state.get("var.level") == 60
    assert macros.executed == ["long_a"]


@pytest.mark.asyncio
async def test_simulate_dial_push_full_tap_and_edges(monkeypatch):
    _patch_pil(monkeypatch)
    config = {
        "virtual_decks": [{"model": "Stream Deck +", "serial": "VPLUS"}],
        "dials": [{"index": 1, "press": [{"action": "macro", "macro": "pushed"}]}],
    }
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    await plugin._watchdog()

    # No "pressed" -> a full tap (push + release) that fires press once.
    await plugin._simulate_input({"serial": "VPLUS", "type": "dial_push", "index": 1})
    assert macros.executed == ["pushed"]

    # Explicit edges: press fires, release alone does not.
    await plugin._simulate_input(
        {"serial": "VPLUS", "type": "dial_push", "index": 1, "pressed": True}
    )
    assert macros.executed == ["pushed", "pushed"]
    await plugin._simulate_input(
        {"serial": "VPLUS", "type": "dial_push", "index": 1, "pressed": False}
    )
    assert macros.executed == ["pushed", "pushed"]


@pytest.mark.asyncio
async def test_ext_router_serves_mirror_blobs():
    plugin, _state = _make_plugin({})
    plugin._mirror_blobs[("VIRT-1", "key_0")] = (b"png-bytes", "image/png")
    router = plugin._build_ext_router()
    # The route handler is the endpoint of the only registered route.
    handler = router.routes[0].endpoint
    ok = await handler("VIRT-1", "key_0")
    assert ok.status_code == 200
    assert ok.body == b"png-bytes"
    assert ok.media_type == "image/png"
    missing = await handler("VIRT-1", "nope")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_set_live_mirror_toggles_physical_mirroring(monkeypatch):
    _patch_pil(monkeypatch)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())

    # Off by default for physical decks: rendering mirrors nothing.
    await plugin._render_all_buttons(session)
    assert not any(k[0] == "NEO01" for k in plugin._mirror_blobs)

    # Turning it on re-renders and populates the mirror.
    await plugin._on_context_action(
        "plugin.streamdeck.action.set_live_mirror", {"on": True}
    )
    assert ("NEO01", "key_0") in plugin._mirror_blobs

    # Turning it off drops the physical deck's blobs.
    await plugin._on_context_action(
        "plugin.streamdeck.action.set_live_mirror", {"on": False}
    )
    assert not any(k[0] == "NEO01" for k in plugin._mirror_blobs)


# ──── Touchscreen long-press + drag-to-adjust ────


TOUCH_LONG = _Evt("LONG")


@pytest.mark.asyncio
async def test_long_touch_runs_long_actions_with_tap_fallback():
    config = {"touchscreen": {"zones": [
        {"label": "A",
         "touch": [{"action": "macro", "macro": "tap_a"}],
         "long_touch": [{"action": "macro", "macro": "long_a"}]},
        {"label": "B", "touch": [{"action": "macro", "macro": "tap_b"}]},
    ]}}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())

    await plugin._on_touchscreen_event(session, None, TOUCH_LONG, {"x": 100, "y": 50})
    assert macros.executed == ["long_a"]
    # Zone B has no long_touch -> LONG falls back to its tap actions.
    await plugin._on_touchscreen_event(session, None, TOUCH_LONG, {"x": 500, "y": 50})
    assert macros.executed == ["long_a", "tap_b"]
    # SHORT still runs tap actions, never long_touch.
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 100, "y": 50})
    assert macros.executed == ["long_a", "tap_b", "tap_a"]


@pytest.mark.asyncio
async def test_drag_adjusts_zone_value():
    config = {"touchscreen": {"zones": [
        {"label": "Vol", "drag_adjust": {"key": "var.volume", "step": 1, "min": 0, "max": 100}},
    ]}}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    state.set("var.volume", 50, source="test")

    # 80 px right = 10 detents.
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 100, "y": 50, "x_out": 180, "y_out": 50})
    assert state.get("var.volume") == 60
    # 40 px left = -5 detents.
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 400, "y": 50, "x_out": 360, "y_out": 50})
    assert state.get("var.volume") == 55
    # Sub-8px travel is a no-op.
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 100, "y": 50, "x_out": 105, "y_out": 50})
    assert state.get("var.volume") == 55


@pytest.mark.asyncio
async def test_default_dial_zone_drag_follows_dial_adjust():
    config = {"dials": [
        {"index": 0, "label": "Volume",
         "adjust": {"key": "var.volume", "step": 2, "min": 0, "max": 100}},
    ]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, _FakePlusDeck())
    state.set("var.volume", 10, source="test")

    # Swipe right under dial 0 (zone 0 spans x 0-199 on the default split).
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 50, "y": 50, "x_out": 90, "y_out": 50})
    assert state.get("var.volume") == 20  # 5 detents x step 2
    # An unconfigured dial's zone has no drag_adjust -> no-op.
    await plugin._on_touchscreen_event(
        session, None, TOUCH_DRAG, {"x": 250, "y": 50, "x_out": 350, "y_out": 50})
    assert state.get("var.volume") == 20


# ──── Automation actions: set_page / set_brightness / flash / show_message ────


@pytest.mark.asyncio
async def test_action_set_page_targets_one_or_all_decks(monkeypatch):
    plugin, state, _m, _d = _make_plugin_with_recorders({"page_names": {"2": "Lights"}})
    deck_a = _FakeDeck(serial="AAA")
    deck_b = _FakeDeck(serial="BBB")
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([deck_a, deck_b]))
    await plugin._watchdog()
    sess_a, sess_b = plugin._sessions.values()

    await plugin._on_context_action(
        "plugin.streamdeck.action.set_page", {"page": 2, "serial": "BBB"}
    )
    assert sess_a.current_page == 0
    assert sess_b.current_page == 2

    await plugin._on_context_action(
        "plugin.streamdeck.action.set_page", {"page": 1}
    )
    assert sess_a.current_page == 1
    assert sess_b.current_page == 1
    assert state.get("plugin.streamdeck.AAA.current_page") == 1


@pytest.mark.asyncio
async def test_action_set_brightness_clamps_and_applies(monkeypatch):
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    deck = _FakeDeck(serial="AAA")
    monkeypatch.setattr(sd_module, "StreamDeck", _FakeStreamDeck([deck]))
    await plugin._watchdog()

    await plugin._on_context_action(
        "plugin.streamdeck.action.set_brightness", {"level": 250}
    )
    assert deck.brightness == 100
    await plugin._on_context_action(
        "plugin.streamdeck.action.set_brightness", {"level": 15}
    )
    assert deck.brightness == 15


@pytest.mark.asyncio
async def test_show_message_overlay_suppresses_and_dismisses(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "m"}]}}]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())

    await plugin._on_context_action(
        "plugin.streamdeck.action.show_message", {"text": "Mics are LIVE"}
    )
    assert session.overlay_active is True
    # The message was tiled across the LCD keys and the touch keys glow white.
    assert sorted(session.deck.key_images) == list(range(8))
    assert session.deck.key_colors[8] == (255, 255, 255)
    # The info screen carries the text too.
    assert session.deck.screen_image == b"native-screen"

    # Normal renders are suppressed while the overlay is up.
    session.deck.key_images.clear()
    await plugin._render_all_buttons(session)
    assert session.deck.key_images == {}

    # First press dismisses without firing; the next press acts normally.
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == []
    assert session.overlay_active is False
    await plugin._on_key_change(session, None, 0, False)
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["m"]


@pytest.mark.asyncio
async def test_show_message_auto_restores_after_timeout(monkeypatch):
    import asyncio as _a
    _patch_pil(monkeypatch)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())

    await plugin._on_context_action(
        "plugin.streamdeck.action.show_message", {"text": "Hi", "seconds": 0.05}
    )
    assert session.overlay_active is True
    await _a.sleep(0.12)
    assert session.overlay_active is False
    # Restore re-rendered the page.
    assert sorted(session.deck.key_images) == list(range(8))


@pytest.mark.asyncio
async def test_dial_input_dismisses_overlay_without_actions(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"dials": [{"index": 0, "cw": [{"action": "macro", "macro": "vol"}]}]}
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())

    await plugin._show_message(session, "Hello", 5.0)
    await plugin._on_dial_event(session, None, 0, TURN, 1)
    assert session.overlay_active is False
    assert macros.executed == []  # the dismissing input never fires actions


@pytest.mark.asyncio
async def test_flash_key_writes_white_then_restores(monkeypatch):
    _patch_pil(monkeypatch)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())

    writes_before = len(session.deck.key_images)
    await plugin._on_context_action(
        "plugin.streamdeck.action.flash_key", {"index": 0, "times": 1}
    )
    # White write + restore render both landed on key 0.
    assert 0 in session.deck.key_images
    assert len(session.deck.key_images) >= writes_before


# ──── Hot config apply (on_config_changed) ────


@pytest.mark.asyncio
async def test_on_config_changed_hot_applies_without_closing_decks(monkeypatch):
    _patch_pil(monkeypatch)
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"feedback": {"key": "var.a"}}}],
        "brightness": 70,
        "page_names": {"7": "Far"},
    }
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    assert len(session.feedback_subs) == 1
    session.current_page = 7

    new_config = {
        "buttons": [{"index": 1, "page": 0, "bindings": {"feedback": {"key": "var.b"}}}],
        "brightness": 30,
        "page_names": {"1": "Audio"},
    }
    # An in-flight hold-repeat must not survive a config swap.
    session.hold_tasks[0] = plugin.api.create_periodic_task(
        lambda: None, interval_seconds=999, name="stale_hold"
    )

    plugin.api._update_config(new_config)
    assert await plugin.on_config_changed(new_config) is True

    assert session.hold_tasks == {}
    assert plugin.api._periodic_tasks == {}
    # Re-subscribed against the new config view (one feedback key again).
    assert len(session.feedback_subs) == 1
    # Page clamped to the pages that still exist (0..1).
    assert session.current_page == 1
    # Brightness re-applied from the new base level.
    assert session.deck.brightness == 30
    # The deck handle was never closed — no blank/reconnect flicker.
    assert session.deck.closed is False


@pytest.mark.asyncio
async def test_a_config_change_wakes_an_idle_dimmed_deck_and_it_dims_again_after_the_new_delay(monkeypatch):
    import asyncio as _a
    _patch_pil(monkeypatch)
    config = {"brightness": 70, "idle_dim": {"after_seconds": 10, "level": 5}}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    session.last_input = _a.get_event_loop().time() - 11
    await plugin._check_idle_dim(session)
    assert session.idle_dimmed is True and session.deck.brightness == 5

    new_config = {"brightness": 60, "idle_dim": {"after_seconds": 20, "level": 3}}
    changed_at = _a.get_event_loop().time()
    plugin.api._update_config(new_config)
    await plugin.on_config_changed(new_config)
    assert session.idle_dimmed is False and session.deck.brightness == 60
    assert session.last_input >= changed_at

    # The new delay runs from the change: not yet dimmed just short of it,
    # dimmed to the new level once it has passed.
    session.last_input = _a.get_event_loop().time() - 19
    await plugin._check_idle_dim(session)
    assert session.idle_dimmed is False and session.deck.brightness == 60
    session.last_input = _a.get_event_loop().time() - 21
    await plugin._check_idle_dim(session)
    assert session.idle_dimmed is True and session.deck.brightness == 3


@pytest.mark.asyncio
async def test_a_config_change_drops_a_macro_mark_its_key_would_keep_for_good(monkeypatch):
    _patch_pil(monkeypatch)

    def _key_runs(macro):
        return {"buttons": [{"index": 8, "page": 0, "bg_color": "#111111",
                             "bindings": {"press": [{"action": "macro", "macro": macro}]}}]}

    plugin, _state, _m, _d = _make_plugin_with_recorders(_key_runs("m"))
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    await plugin._on_macro_event("macro.started.m", {})
    assert session.deck.key_colors[8] == (245, 158, 11)  # amber while m runs

    # The key is changed to run another macro while m is still running.
    plugin.api._update_config(_key_runs("other"))
    await plugin.on_config_changed(_key_runs("other"))
    await plugin._on_macro_event("macro.completed.m", {})
    assert session.macro_marks == {} and session.macro_clear_handles == {}
    assert session.deck.key_colors[8] == (0x11, 0x11, 0x11)


@pytest.mark.asyncio
async def test_a_config_change_ends_a_macro_result_flash_still_showing(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"buttons": [{"index": 8, "page": 0, "bg_color": "#111111",
                           "bindings": {"press": [{"action": "macro", "macro": "m"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    await plugin._on_macro_event("macro.completed.m", {})
    assert session.macro_marks == {(0, 8): "done"} and len(session.macro_clear_handles) == 1
    handle = session.macro_clear_handles[(0, 8)]

    plugin.api._update_config(config)
    await plugin.on_config_changed(config)
    assert session.macro_marks == {} and session.macro_clear_handles == {}
    assert handle.cancelled()
    assert session.deck.key_colors[8] == (0x11, 0x11, 0x11)


# ──── Deck names ────


@pytest.mark.asyncio
async def test_deck_name_published_from_config(monkeypatch):
    config = {"deck_names": {"AAA": "Lectern"}}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    monkeypatch.setattr(
        sd_module, "StreamDeck",
        _FakeStreamDeck([_FakeDeck(serial="AAA"), _FakeDeck(serial="BBB")]),
    )
    await plugin._watchdog()
    assert state.get("plugin.streamdeck.AAA.name") == "Lectern"
    assert state.get("plugin.streamdeck.BBB.name") == ""


# ──── Input echo (last_input convention) ────


@pytest.mark.asyncio
async def test_input_echo_published_with_monotonic_seq():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "m"}]}}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)

    await plugin._on_key_change(session, None, 0, True)
    assert state.get("plugin.streamdeck.unknown.last_input") == "key:0:1"
    # Release is not an echo; a second press of the SAME key still changes
    # state because the seq increments.
    await plugin._on_key_change(session, None, 0, False)
    assert state.get("plugin.streamdeck.unknown.last_input") == "key:0:1"
    await plugin._on_key_change(session, None, 0, True)
    assert state.get("plugin.streamdeck.unknown.last_input") == "key:0:2"


@pytest.mark.asyncio
async def test_input_echo_for_dials_and_touch():
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin, _FakePlusDeck())

    await plugin._on_dial_event(session, None, 2, TURN, 1)
    assert state.get("plugin.streamdeck.PLUS01.last_input") == "dial:2:1"
    await plugin._on_dial_event(session, None, 2, PUSH, False)  # release: no echo
    assert state.get("plugin.streamdeck.PLUS01.last_input") == "dial:2:1"
    await plugin._on_touchscreen_event(session, None, TOUCH_SHORT, {"x": 412, "y": 50})
    assert state.get("plugin.streamdeck.PLUS01.last_input") == "touch:412:2"


@pytest.mark.asyncio
async def test_overlay_dismissing_input_is_not_echoed(monkeypatch):
    _patch_pil(monkeypatch)
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._show_message(session, "Hi", 5.0)
    await plugin._on_key_change(session, None, 0, True)
    assert state.get("plugin.streamdeck.NEO01.last_input") is None


# ──── Macro run feedback on keys ────


@pytest.mark.asyncio
async def test_macro_key_map_holds_what_each_key_s_press_runs():
    """Every press action, and the Off or Long Press action the key's mode
    sends; an Off action left on a tap never runs, so it lights nothing."""
    config = {"buttons": [
        {"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "m1",
             "off_action": {"action": "macro", "macro": "m_tap_off"}},
            {"action": "macro", "macro": "m2"},
        ]}},
        {"index": 3, "page": 1, "bindings": {"press": [
            {"action": "macro", "macro": "m1", "mode": "toggle",
             "toggle_key": "var.x", "toggle_value": "on",
             "off_action": {"action": "macro", "macro": "m_off"}},
        ]}},
    ]}
    plugin, _state = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.macro_keys == {
        "m1": {(0, 0), (1, 3)},
        "m2": {(0, 0)},
        "m_off": {(1, 3)},
    }


@pytest.mark.asyncio
async def test_macro_started_marks_and_completed_flashes(monkeypatch):
    import asyncio as _a
    _patch_pil(monkeypatch)
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "movie_time"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)

    await plugin._on_macro_event("macro.started.movie_time", {})
    assert session.macro_marks[(0, 0)] == "running"
    assert 0 in session.deck.key_images  # re-rendered with the mark

    await plugin._on_macro_event("macro.completed.movie_time", {})
    assert session.macro_marks[(0, 0)] == "done"
    # The result flash clears itself shortly after.
    await _a.sleep(0.9)
    assert (0, 0) not in session.macro_marks


@pytest.mark.asyncio
async def test_macro_cancelled_clears_mark_immediately(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"buttons": [{"index": 1, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "m"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)

    await plugin._on_macro_event("macro.started.m", {})
    assert session.macro_marks[(0, 1)] == "running"
    await plugin._on_macro_event("macro.cancelled.m", {})
    assert session.macro_marks == {}


@pytest.mark.asyncio
async def test_macro_mark_colors_touch_key(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"buttons": [{"index": 8, "page": 0, "bg_color": "#111111",
                           "bindings": {"press": [{"action": "macro", "macro": "m"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)

    await plugin._on_macro_event("macro.started.m", {})
    # Touch keys can't show a border, so the mark takes over the RGB color.
    assert session.deck.key_colors[8] == (245, 158, 11)  # amber


@pytest.mark.asyncio
async def test_macro_event_for_unreferenced_macro_is_ignored():
    plugin, _state = _make_plugin({})
    session = _session_for(plugin)
    await plugin._on_macro_event("macro.started.someone_elses", {})
    assert session.macro_marks == {}


# ──── Bundled text font + button image rendering ────


def test_text_font_path_resolves():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    assert plugin._text_font_path is not None
    assert plugin._text_font_path.endswith("DejaVuSans.ttf")
    assert Path(plugin._text_font_path).exists()


def test_create_button_image_sizes_and_wraps(monkeypatch):
    # Rendering needs PIL; wire it the way _lazy_import() would. Skips cleanly
    # if Pillow isn't installed so the suite still runs without it.
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()

    class _VisualDeck:
        def key_image_format(self):
            return {"size": (72, 72)}

    session = sd_module._DeckSession(_VisualDeck())

    # Short and long labels both yield a correctly-sized image without raising.
    for label in ["OK", "Presentation Mode",
                  "A really long multi word button label that must wrap"]:
        img = plugin._create_button_image(session, Look(label, None, "#1a1a2e", "#e0e0e0"))
        assert img.size == (72, 72)
        assert img.mode == "RGB"

    # Rendered labels are cached (text caching, like icons).
    assert len(plugin._label_cache) >= 1

    # Icon + label path also renders to the right size.
    plugin._load_icon_font()
    img = plugin._create_button_image(session, Look("Power", "power", "#1a1a2e", "#e0e0e0"))
    assert img.size == (72, 72)


def test_wrap_greedy_packs_and_breaks(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)

    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    layer = img_mod.new("RGBA", (60, 60), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font = plugin._text_font(12)
    # Empty string -> no lines; a multi-word phrase wraps onto >1 line at a
    # narrow width.
    assert plugin._wrap_greedy(draw, "", font, 60) == []
    wrapped = plugin._wrap_greedy(draw, "one two three four five six", font, 40)
    assert len(wrapped) >= 2


# ──── Momentary press highlight ────


@pytest.mark.asyncio
async def test_press_highlight_marker_set_and_cleared():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": [
        {"action": "macro", "macro": "m"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, True)
    assert 0 in session.pressed_keys
    await plugin._on_key_change(session, None, 0, False)
    assert 0 not in session.pressed_keys


@pytest.mark.asyncio
async def test_press_highlight_not_set_for_hidden_button():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {
        "press": [{"action": "macro", "macro": "m"}],
        "visible_when": {"key": "var.show", "operator": "truthy"},
    }}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.show", "", source="test")  # hidden
    await plugin._on_key_change(session, None, 0, True)
    assert 0 not in session.pressed_keys


@pytest.mark.asyncio
async def test_press_highlight_cleared_when_hidden_mid_press():
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {
        "press": [{"action": "macro", "macro": "m"}],
        "visible_when": {"key": "var.show", "operator": "truthy"},
    }}]}
    plugin, state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.show", "1", source="test")
    await plugin._on_key_change(session, None, 0, True)
    assert 0 in session.pressed_keys
    state.set("var.show", "", source="test")  # hidden before release
    await plugin._on_key_change(session, None, 0, False)
    assert 0 not in session.pressed_keys


def test_press_highlight_image_same_size(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    base = img_mod.new("RGB", (72, 72), "#1a1a2e")
    out = plugin._apply_press_highlight(base)
    assert out.size == (72, 72)
    assert out.mode == "RGB"


# ──── Emergent page count ────


def test_effective_page_count_empty_config_is_one():
    plugin, _ = _make_plugin({})
    session = _session_for(plugin)
    assert plugin._effective_page_count(session) == 1


def test_effective_page_count_from_all_reference_sources():
    config = {
        "buttons": [
            {"index": 0, "page": 2, "bindings": {}},
            {"index": 1, "page": 0, "bindings": {"press": [
                {"action": "macro", "macro": "m",
                 "off_action": {"action": "navigate", "page": 4}},
            ]}},
        ],
        "global_buttons": [
            {"index": 7, "bindings": {"press": [{"action": "navigate", "page": "3"}]}},
        ],
        "auto_page": [{"page": 1, "when": {"key": "var.x", "operator": "truthy"}}],
        "page_names": {"5": "Lights"},
        "dials": [{"index": 0, "cw": [{"action": "navigate", "page": 6}]}],
        "touchscreen": {"zones": [{"touch": [{"action": "navigate", "page": 7}]}]},
    }
    plugin, _ = _make_plugin(config)
    session = _session_for(plugin)
    # Highest reference is the zone's page 7 -> pages 0..7 exist.
    assert plugin._effective_page_count(session) == 8


def test_effective_page_count_ignores_relative_and_junk_targets():
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "navigate", "page": "__next_page__"},
        ]}}],
        "page_names": {"junk": "x"},
    }
    plugin, _ = _make_plugin(config)
    session = _session_for(plugin)
    assert plugin._effective_page_count(session) == 1


def test_effective_page_count_respects_deck_override():
    config = {
        "page_names": {"4": "Shared Far"},
        "decks": {"BBB": {"buttons": [{"index": 0, "page": 1}]}},
    }
    plugin, _ = _make_plugin(config)
    shared = _session_for(plugin, _FakeDeck(serial="AAA"))
    own = _session_for(plugin, _FakeDeck(serial="BBB"))
    assert plugin._effective_page_count(shared) == 5
    # The override fully replaces the per-deck sections, pages included.
    assert plugin._effective_page_count(own) == 2


# ──── Locked keys (global_buttons) ────


@pytest.mark.asyncio
async def test_locked_key_wins_on_every_page():
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "page_macro"}]}}],
        "global_buttons": [{"index": 0, "bindings": {"press": [
            {"action": "macro", "macro": "locked_macro"}]}}],
        "page_names": {"1": "Audio"},
    }
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    await plugin._on_key_change(session, None, 0, True)
    session.current_page = 1
    await plugin._on_key_change(session, None, 0, True)
    assert macros.executed == ["locked_macro", "locked_macro"]


def test_unlocking_restores_the_shadowed_page_entry():
    # The shadowed page entry stays in config; without the lock it resolves.
    locked = {
        "buttons": [{"index": 0, "page": 0, "label": "Page A"}],
        "global_buttons": [{"index": 0, "label": "Locked"}],
    }
    plugin, _ = _make_plugin(locked)
    session = _session_for(plugin)
    assert plugin._get_button_assignment(session, 0, 0)["label"] == "Locked"
    assert plugin._get_button_assignment(session, 3, 0)["label"] == "Locked"

    unlocked = {"buttons": [{"index": 0, "page": 0, "label": "Page A"}]}
    plugin2, _ = _make_plugin(unlocked)
    session2 = _session_for(plugin2)
    assert plugin2._get_button_assignment(session2, 0, 0)["label"] == "Page A"


@pytest.mark.asyncio
async def test_locked_key_watch_keys_replace_shadowed_entry_keys():
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"feedback": {"key": "var.shadowed"}}}],
        "global_buttons": [{"index": 0, "bindings": {"feedback": {"key": "var.locked"}}}],
    }
    plugin, _ = _make_plugin(config)
    session = _session_for(plugin)
    await plugin._setup_feedback_subscriptions(session)
    # Only the locked key's feedback is watched; the shadowed entry is inert.
    assert len(session.feedback_subs) == 1
    assert session.watch.macro_keys == {}


@pytest.mark.asyncio
async def test_locked_key_macro_marks_on_any_page(monkeypatch):
    _patch_pil(monkeypatch)
    config = {"global_buttons": [{"index": 0, "bindings": {"press": [
        {"action": "macro", "macro": "mute_all"}]}}]}
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.macro_keys == {"mute_all": {(None, 0)}}

    session.current_page = 3  # not page 0 — the mark still lands and renders
    await plugin._on_macro_event("macro.started.mute_all", {})
    assert session.macro_marks[(None, 0)] == "running"
    assert 0 in session.deck.key_images


@pytest.mark.asyncio
async def test_locked_key_hidden_by_visible_when_keeps_reservation():
    config = {
        "buttons": [{"index": 0, "page": 0, "bindings": {"press": [
            {"action": "macro", "macro": "page_macro"}]}}],
        "global_buttons": [{"index": 0, "bindings": {
            "press": [{"action": "macro", "macro": "locked_macro"}],
            "visible_when": {"key": "var.show", "operator": "truthy"},
        }}],
    }
    plugin, state, macros, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin)
    state.set("var.show", "", source="test")  # locked key hidden
    await plugin._on_key_change(session, None, 0, True)
    # The reservation stands: neither the hidden lock nor the shadowed
    # page entry fires.
    assert macros.executed == []


@pytest.mark.asyncio
async def test_hot_apply_rebuilds_locked_key_map(monkeypatch):
    _patch_pil(monkeypatch)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    plugin._load_text_font()
    session = _session_for(plugin, _FakeNeoDeck())
    await plugin._setup_feedback_subscriptions(session)
    assert session.watch.macro_keys == {}

    new_config = {"global_buttons": [{"index": 1, "bindings": {"press": [
        {"action": "macro", "macro": "help"}]}}]}
    plugin.api._update_config(new_config)
    assert await plugin.on_config_changed(new_config) is True
    assert session.watch.macro_keys == {"help": {(None, 1)}}


@pytest.mark.asyncio
async def test_deck_override_replaces_global_buttons():
    config = {
        "global_buttons": [{"index": 0, "bindings": {"press": [
            {"action": "macro", "macro": "shared_lock"}]}}],
        "decks": {"BBB": {"buttons": [], "global_buttons": [
            {"index": 0, "bindings": {"press": [{"action": "macro", "macro": "own_lock"}]}},
        ]}},
    }
    plugin, _state, macros, _d = _make_plugin_with_recorders(config)
    shared = _session_for(plugin, _FakeDeck(serial="AAA"))
    own = _session_for(plugin, _FakeDeck(serial="BBB"))
    await plugin._on_key_change(shared, None, 0, True)
    await plugin._on_key_change(own, None, 0, True)
    assert macros.executed == ["shared_lock", "own_lock"]


# ──── Per-deck brightness (deck_settings) ────


@pytest.mark.asyncio
async def test_deck_settings_brightness_is_a_unit_property():
    config = {
        "brightness": 70,
        "deck_settings": {"AAA": {"brightness": 40}},
        # Brightness inside a layout override is ignored — unit property only.
        "decks": {"AAA": {"buttons": [], "brightness": 20}},
    }
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    bright = _session_for(plugin, _FakeDeck(serial="AAA"))
    plain = _session_for(plugin, _FakeDeck(serial="BBB"))
    assert await plugin._current_brightness_level(bright) == 40
    assert await plugin._current_brightness_level(plain) == 70


@pytest.mark.asyncio
async def test_deck_settings_absent_defaults_to_70():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin, _FakeDeck(serial="AAA"))
    assert await plugin._current_brightness_level(session) == 70


# ──── Page-key "you are here" highlight ────


def test_nav_target_page_extraction():
    nav = {"bindings": {"press": [{"action": "navigate", "page": 2}]}}
    assert key_target_page(nav) == 2
    nav_str = {"bindings": {"press": [{"action": "navigate", "page": "3"}]}}
    assert key_target_page(nav_str) == 3
    relative = {"bindings": {"press": [{"action": "navigate", "page": "__next_page__"}]}}
    assert key_target_page(relative) is None
    macro = {"bindings": {"press": [{"action": "macro", "macro": "m"}]}}
    assert key_target_page(macro) is None
    assert key_target_page({}) is None


def test_apply_nav_active_image_same_size(monkeypatch):
    img_mod = pytest.importorskip("PIL.Image")
    from PIL import ImageDraw, ImageFont
    monkeypatch.setattr(sd_module, "Image", img_mod)
    monkeypatch.setattr(sd_module, "ImageDraw", ImageDraw)
    monkeypatch.setattr(sd_module, "ImageFont", ImageFont)
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    base = img_mod.new("RGB", (72, 72), "#1a1a2e")
    out = plugin._apply_nav_active(base)
    assert out.size == (72, 72)
    assert out.mode == "RGB"


# ──── Network decks: framing ────


def test_cora_pack_layout():
    frame = net_deck.cora_pack(0x8000, 0x02, 0x123456, b"\x84")
    assert frame[:4] == b"\x43\x93\x8a\x41"
    flags, op, res, mid, length = __import__("struct").unpack("<HBBII", frame[4:16])
    assert (flags, op, res, mid, length) == (0x8000, 0x02, 0, 0x123456, 1)
    assert frame[16:] == b"\x84"


def test_cora_stream_parses_split_frames_and_resyncs():
    stream = net_deck.CoraStream()
    frame1 = net_deck.cora_pack(0x0000, 0x00, 7, b"\x01\x0a\x00\x00\x00\x05")
    frame2 = net_deck.cora_pack(0x8000, 0x00, 0, b"\x01\x00\x00\x01" + b"\x00" * 8)
    blob = b"\xde\xad\xbe\xef" + frame1 + frame2  # garbage prefix -> resync
    # Feed in awkward chunk sizes spanning frame boundaries
    frames = []
    for i in range(0, len(blob), 7):
        frames.extend(stream.feed(blob[i:i + 7]))
    assert len(frames) == 2
    assert frames[0][3][:2] == b"\x01\x0a"
    assert frames[1][0] == 0x8000
    assert frames[1][3][0] == 0x01


def test_parse_device2_layout():
    payload = bytearray(130)
    payload[0], payload[1] = 0x01, 0x0B
    payload[4] = 0x02  # child connected
    payload[26:28] = (0x0FD9).to_bytes(2, "little")
    payload[28:30] = (0x0080).to_bytes(2, "little")
    payload[94:94 + 7] = b"ABC123\x00"
    payload[126:128] = (5344).to_bytes(2, "little")
    info = net_deck.parse_device2(bytes(payload))
    assert info == {"vid": 0x0FD9, "pid": 0x0080, "serial": "ABC123", "port": 5344}
    payload[4] = 0x00  # child gone
    assert net_deck.parse_device2(bytes(payload)) is None
    assert net_deck.parse_device2(b"\x01\x0b") is None


# ──── Network decks: live TCP transport against a fake dock ────


class _FakeDock:
    """Minimal Cora-speaking dock on a localhost socket for transport tests."""

    def __init__(self, keepalives=True, host="127.0.0.1"):
        import socket as _socket
        self.sock = _socket.socket()
        self.sock.bind((host, 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.keepalives = keepalives
        self.received = []          # parsed (flags, op, mid, payload) from client
        self.conn = None
        self.peer = None            # the address the client connected from
        self.stop = False
        self.feature_responses = {}  # report_id -> response payload bytes
        import threading as _threading
        self.thread = _threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        import struct as _struct
        import time as _time
        try:
            self.conn, addr = self.sock.accept()
        except OSError:
            return
        self.peer = addr[0]
        self.conn.settimeout(0.1)
        stream = net_deck.CoraStream()
        last_ka = 0.0
        while not self.stop:
            now = _time.monotonic()
            if self.keepalives and now - last_ka >= 0.4:
                ka = net_deck.cora_pack(
                    0x4000, 0x01, 99, b"\x01\x0a\x00\x00\x00\x07"
                )
                try:
                    self.conn.sendall(ka)
                except OSError:
                    break
                last_ka = now
            try:
                data = self.conn.recv(65536)
            except TimeoutError:
                continue
            except OSError:
                break
            if not data:
                break
            for frame in stream.feed(data):
                self.received.append(frame)
                flags, op, mid, payload = frame
                if op == net_deck.CORA_OP_GET_REPORT:
                    rid = payload[1] if payload[0] == 0x03 else payload[0]
                    resp = self.feature_responses.get(rid)
                    if resp is not None:
                        rflags = 0x8000 if not (payload[0] == 0x03) else 0x0100
                        try:
                            self.conn.sendall(
                                net_deck.cora_pack(rflags, op, mid, resp)
                            )
                        except OSError:
                            break
            _ = _struct  # quiet linters

    def send_frame(self, flags, op, mid, payload):
        self.conn.sendall(net_deck.cora_pack(flags, op, mid, payload))

    def close(self):
        self.stop = True
        for s in (self.conn, self.sock):
            try:
                s and s.close()
            except OSError:
                pass


def test_net_device_connects_acks_keepalives_and_reports_liveness():
    dock = _FakeDock()
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        assert dev.is_open() and dev.connected()
        # The client must have ACKed the keepalive: ACK_NAK flags, echoed
        # op/mid, 32-byte payload 03 1A <connection_no from byte 5>
        import time as _time
        deadline = _time.monotonic() + 2.0
        acks = []
        while _time.monotonic() < deadline and not acks:
            acks = [f for f in dock.received if f[0] & net_deck.CORA_FLAG_ACK_NAK]
            _time.sleep(0.05)
        assert acks, "no keepalive ACK reached the dock"
        flags, op, mid, payload = acks[0]
        assert (op, mid) == (0x01, 99)
        assert payload[:3] == b"\x03\x1a\x07" and len(payload) == 32
    finally:
        dev.close()
        dock.close()


def test_net_device_liveness_decays_without_keepalives():
    dock = _FakeDock()
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        dock.keepalives = False
        dev._last_rx -= net_deck.NET_IDLE_TIMEOUT + 1  # simulate silence
        assert not dev.connected()
        assert dev.is_open()  # socket itself still up; watchdog reaps via connected()
    finally:
        dev.close()
        dock.close()


def test_net_device_input_reports_and_nonblocking_read():
    dock = _FakeDock()
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        assert dev.read(14) is None  # nothing queued -> non-blocking None
        report = b"\x01\x00\x00\x00\x01" + b"\x00" * 9
        dock.send_frame(0x8000, 0x00, 0, report)
        import time as _time
        got = None
        deadline = _time.monotonic() + 2.0
        while _time.monotonic() < deadline and got is None:
            got = dev.read(14)
            _time.sleep(0.01)
        assert got is not None
        assert got[:5] == report[:5] and len(got) == 14  # padded to length
    finally:
        dev.close()
        dock.close()


def test_net_device_feature_roundtrip_and_write_framing():
    dock = _FakeDock()
    dock.feature_responses[0x06] = b"\x06\x00\x00\x00\x00NETSN77\x00"
    dock.feature_responses[0x80] = (
        b"\x03\x80" + b"\x00" * 10 + (0x0FD9).to_bytes(2, "little")
        + (0x00AA).to_bytes(2, "little") + b"\x00" * 16
    )
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        # Verbatim (child/deck) feature read: payload [id], response keyed on it
        data = dev.read_feature(0x06, 32)
        assert data[:1] == b"\x06" and data[5:12] == b"NETSN77"
        assert len(data) == 32
        # Endpoint probe: 0x80 answered -> bridge/unit; vid/pid at 12/14
        assert dev.probe_endpoint(timeout=3.0) == "primary"
        assert (dev.vendor_id(), dev.product_id()) == (0x0FD9, 0x00AA)
        # hid write -> Cora WRITE|VERBATIM with the full report as payload
        dev.write(b"\x02\x07\x00\x01\x00\x00\x00\x00")
        import time as _time
        _time.sleep(0.3)
        writes = [
            f for f in dock.received
            if f[1] == net_deck.CORA_OP_WRITE
            and f[0] & net_deck.CORA_FLAG_VERBATIM
        ]
        assert writes and writes[0][3][:2] == b"\x02\x07"
    finally:
        dev.close()
        dock.close()


def test_net_device_legacy_mode_keepalive_and_padded_writes():
    import socket as _socket
    import threading as _threading
    srv = _socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    received = []
    ready = _threading.Event()

    def serve():
        conn, _ = srv.accept()
        # Legacy keepalive: 512-byte packet, 01 0A, connection_no at byte 5
        ka = bytearray(512)
        ka[0], ka[1], ka[5] = 0x01, 0x0A, 0x09
        conn.sendall(bytes(ka))
        conn.settimeout(3.0)
        buf = b""
        while len(buf) < 1024 + 1024:  # the ACK plus one padded write
            try:
                chunk = conn.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        received.append(buf)
        ready.set()
        conn.close()

    thread = _threading.Thread(target=serve, daemon=True)
    thread.start()
    dev = net_deck.NetDeckDevice("127.0.0.1", port)
    try:
        dev.connect(timeout=3.0)
        assert dev._mode == "legacy"
        dev.write(b"\x02\x10\x00\x11\x22\x33")  # unpadded LED report
        assert ready.wait(3.0)
        buf = received[0]
        # First 1024 bytes: the raw keepalive ACK
        assert buf[:3] == b"\x03\x1a\x09" and len(buf) >= 2048
        # Next 1024: the write padded to exactly 1024
        assert buf[1024:1030] == b"\x02\x10\x00\x11\x22\x33"
        assert buf[1024 + 6:2048] == b"\x00" * (1024 - 6)
    finally:
        dev.close()
        srv.close()


def test_net_device_hotplug_device2_updates():
    dock = _FakeDock()
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        payload = bytearray(130)
        payload[0], payload[1], payload[4] = 0x01, 0x0B, 0x02
        payload[26:28] = (0x0FD9).to_bytes(2, "little")
        payload[28:30] = (0x0090).to_bytes(2, "little")
        payload[94:94 + 4] = b"SN1\x00"
        payload[126:128] = (4242).to_bytes(2, "little")
        dock.send_frame(0x0000, 0x01, 0, bytes(payload))
        import time as _time
        deadline = _time.monotonic() + 2.0
        while _time.monotonic() < deadline and not dev.device2_seen:
            _time.sleep(0.02)
        assert dev.device2 == {
            "vid": 0x0FD9, "pid": 0x0090, "serial": "SN1", "port": 4242
        }
        # Child removed: status byte != 0x02 -> device2 becomes None
        payload[4] = 0x00
        dock.send_frame(0x0000, 0x01, 0, bytes(payload))
        deadline = _time.monotonic() + 2.0
        while _time.monotonic() < deadline and dev.device2 is not None:
            _time.sleep(0.02)
        assert dev.device2 is None and dev.device2_seen
    finally:
        dev.close()
        dock.close()


def _device2_payload(pid=0x0084, serial=b"PLUSSN9", port=20001):
    payload = bytearray(130)
    payload[0], payload[1], payload[4] = 0x01, 0x0B, 0x02
    payload[26:28] = (0x0FD9).to_bytes(2, "little")
    payload[28:30] = pid.to_bytes(2, "little")
    payload[94:94 + len(serial) + 1] = serial + b"\x00"
    payload[126:128] = port.to_bytes(2, "little")
    return bytes(payload)


def test_probe_endpoint_classifies_deck_port():
    # The shape a real Network Dock advertises: the deck's own endpoint,
    # which ignores 0x80 and answers the gen2 0x08 verbatim query.
    dock = _FakeDock()
    dock.feature_responses[0x08] = b"\x08" + b"\x00" * 31
    dev = net_deck.NetDeckDevice("127.0.0.1", dock.port)
    try:
        dev.connect(timeout=3.0)
        assert dev.probe_endpoint(timeout=3.0) == "deck"
    finally:
        dev.close()
        dock.close()


def test_dock_link_deck_endpoint_identity_from_device2():
    # Full link bring-up against a deck endpoint: identity comes from the
    # Device-2 payload on the same socket; no second connection is dialed.
    dock = _FakeDock()
    dock.feature_responses[0x08] = b"\x08" + b"\x00" * 31
    dock.feature_responses[0x1C] = _device2_payload(pid=0x0084, serial=b"PLUSSN9")
    link = net_deck.DockLink("127.0.0.1", dock.port)
    try:
        link._connect_blocking()
        assert link.is_deck_endpoint is True
        assert link.child is None
        assert link.primary.product_id() == 0x0084
        # The Device-2 serial is the ADVERTISED alias, not the deck's own
        # identity — that comes later from get_serial_number in _open_deck.
        assert link.advertised_serial == "PLUSSN9"
        assert link.observed_serial == ""
        live = link._live_transports()
        assert live == [link.primary]
    finally:
        link.close()
        dock.close()


def test_network_deck_serial_alias_does_not_flap_or_double_card():
    # A Network Dock advertises the deck under one serial (Device-2 alias,
    # e.g. A00WA6111J9SAM) while the deck reports another for itself
    # (WA6111J9SAM). Reconnects must NOT overwrite the deck's own serial on
    # the config entry with the alias — that flip-flop made the same deck
    # appear as two cards. observed_serial (real) and advertised_serial
    # (alias) are kept apart and persisted to separate fields.
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.50", "port": 20001,
                           "serial": "WA6111J9SAM", "mdns_sn": "A00WA6111J9SAM"}]
    })
    saved = {}

    async def fake_save(config):
        saved.update(config)
        plugin.api._update_config(config)

    plugin.api.save_config = fake_save
    loop = __import__("asyncio").new_event_loop()
    plugin._loop = loop

    async def fake_ensure(self, _loop, _log):
        # Simulate a reconnect: the connect path learned the advertised
        # alias, but the deck isn't open yet so observed_serial is unset.
        self.advertised_serial = "A00WA6111J9SAM"
        self.status = "connected"
        return []

    original = net_deck.DockLink.ensure
    net_deck.DockLink.ensure = fake_ensure
    try:
        loop.run_until_complete(plugin._reconcile_network_decks([]))
    finally:
        net_deck.DockLink.ensure = original
        loop.close()

    # The entry's own serial is untouched; the alias persisted separately.
    entry = plugin.api.config["network_decks"][0]
    assert entry["serial"] == "WA6111J9SAM"
    assert entry["mdns_sn"] == "A00WA6111J9SAM"


# ──── Network decks: config, reconcile, and routes ────


def test_network_deck_entries_validation():
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [
            {"host": "192.168.1.40"},                      # default port
            {"host": "192.168.1.41", "port": 5400},
            {"host": "192.168.1.41", "port": 5400},        # duplicate dropped
            {"host": "", "port": 5343},                    # no host dropped
            {"host": "192.168.1.42", "port": "bad"},       # bad port dropped
            {"host": "192.168.1.43", "port": 99999},       # out of range
            "not-a-dict",
        ]
    })
    entries = plugin._network_deck_entries()
    assert [(e["host"], e["port"]) for e in entries] == [
        ("192.168.1.40", 5343),
        ("192.168.1.41", 5400),
    ]
    assert entries[0]["key"] == "192.168.1.40:5343"


def test_dock_link_backoff_grows_and_caps(monkeypatch):
    link = net_deck.DockLink("192.0.2.1", 5343)  # TEST-NET, never answers

    def fail_connect():
        raise ConnectionRefusedError()

    monkeypatch.setattr(link, "_connect_blocking", fail_connect)
    logs = []
    loop = __import__("asyncio").new_event_loop()

    async def run():
        delays = []
        for _ in range(7):
            link.next_attempt = 0.0  # bypass the wait, measure the schedule
            before = sd_module.time.monotonic()
            out = await link.ensure(loop, lambda m, level="info": logs.append(m))
            assert out == []
            delays.append(link.next_attempt - before)
        return delays

    try:
        delays = loop.run_until_complete(run())
    finally:
        loop.close()
    assert delays[0] == pytest.approx(3.0, abs=0.5)
    assert delays[1] == pytest.approx(6.0, abs=0.5)
    assert delays[2] == pytest.approx(12.0, abs=0.5)
    assert max(delays) <= 30.5  # capped
    assert link.status == "connection refused"
    assert any("retry in" in m for m in logs)


def test_reconcile_creates_links_publishes_status_and_drops_removed():
    plugin, state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.7", "port": 5343}]
    })
    loop = __import__("asyncio").new_event_loop()
    plugin._loop = loop
    try:
        async def fake_ensure(self, _loop, _log):
            self.status = "connecting"
            return []

        original = net_deck.DockLink.ensure
        net_deck.DockLink.ensure = fake_ensure
        try:
            loop.run_until_complete(plugin._reconcile_network_decks([]))
            assert "192.0.2.7:5343" in plugin._dock_links
            assert state.get(
                "plugin.streamdeck.net.192_0_2_7_5343.status"
            ) == "connecting"
            # Entry removed from config -> link closed, status says removed
            plugin.api._update_config({"network_decks": []})
            loop.run_until_complete(plugin._reconcile_network_decks([]))
            assert plugin._dock_links == {}
            assert state.get(
                "plugin.streamdeck.net.192_0_2_7_5343.status"
            ) == "removed"
        finally:
            net_deck.DockLink.ensure = original
    finally:
        loop.close()


def test_reconcile_opens_a_live_network_transport_as_its_library_deck(monkeypatch):
    # A transport the link reports up becomes a deck of the class the
    # library names for its product id; one already open, or one whose id
    # the library does not know, does not.
    dm = pytest.importorskip("StreamDeck.DeviceManager")
    monkeypatch.setattr(sd_module, "StreamDeck", dm)
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.8", "port": 5343}]
    })
    loop = __import__("asyncio").new_event_loop()
    plugin._loop = loop

    class _Transport:
        def __init__(self, path, pid):
            self._path, self._pid = path, pid

        def path(self):
            return self._path

        def product_id(self):
            return self._pid

        def close(self):
            pass

    known = _Transport("tcp:192.0.2.8:20001", 0x0080)
    already_open = _Transport("tcp:192.0.2.8:20002", 0x0080)
    unknown = _Transport("tcp:192.0.2.8:20003", 0x1234)
    plugin._sessions[already_open.path()] = object()

    async def fake_ensure(self, _loop, _log):
        return [known, already_open, unknown]

    monkeypatch.setattr(net_deck.DockLink, "ensure", fake_ensure)
    new_decks = []
    try:
        loop.run_until_complete(plugin._reconcile_network_decks(new_decks))
    finally:
        loop.close()
    assert [type(d) for d in new_decks] == [dm.StreamDeckOriginalV2]
    assert new_decks[0].device is known


def test_persist_network_serials_records_observed_serial():
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.9", "port": 5343}]
    })
    saved = {}

    async def fake_save(config):
        saved.update(config)
        plugin.api._update_config(config)

    plugin.api.save_config = fake_save
    link = net_deck.DockLink("192.0.2.9", 5343)
    link.observed_serial = "NETSN77"
    plugin._dock_links[link.key] = link
    loop = __import__("asyncio").new_event_loop()
    try:
        loop.run_until_complete(plugin._persist_network_serials())
    finally:
        loop.close()
    assert saved["network_decks"][0]["serial"] == "NETSN77"


def test_net_reresolve_follows_serial_to_new_host():
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.9", "port": 5343, "serial": "SN42"}]
    })
    saved = {}

    async def fake_save(config):
        saved.update(config)
        plugin.api._update_config(config)

    async def fake_browse(service_types, duration=5.0):
        assert service_types == [net_deck.NET_MDNS_SERVICE]
        return [
            {"ip": "192.0.2.50", "port": 5343,
             "service_type": "_elg._tcp.local.", "txt": {"sn": "OTHER"}},
            {"ip": "192.0.2.77", "port": 5343,
             "service_type": "_elg._tcp.local.", "txt": {"sn": "SN42"}},
        ]

    plugin.api.save_config = fake_save
    plugin.api.mdns_browse = fake_browse
    loop = __import__("asyncio").new_event_loop()
    try:
        loop.run_until_complete(plugin._net_reresolve("192.0.2.9:5343", {"SN42"}))
    finally:
        loop.close()
    assert saved["network_decks"][0]["host"] == "192.0.2.77"
    assert any("following it" in log["message"] for log in plugin._test_logs)


def test_scan_route_maps_results_and_marks_already_added():
    plugin, _state, _m, _d = _make_plugin_with_recorders({
        "network_decks": [{"host": "192.0.2.7", "port": 5343}]
    })

    async def fake_browse(service_types, duration=5.0):
        return [
            {"ip": "192.0.2.7", "port": 5343, "service_type": "_elg._tcp.local.",
             "instance_name": "Booth Dock", "txt": {"dt": "215", "sn": "AA"}},
            {"ip": "192.0.2.8", "port": 5343, "service_type": "_elg._tcp.local.",
             "instance_name": "Rack Studio", "txt": {"dt": "9", "sn": "BB"}},
            {"ip": "192.0.2.9", "port": 80, "service_type": "_http._tcp.local.",
             "instance_name": "Printer", "txt": {}},
        ]

    plugin.api.mdns_browse = fake_browse
    router = plugin._build_ext_router()
    scan = next(
        r.endpoint for r in router.routes if r.path == "/network/scan"
    )
    loop = __import__("asyncio").new_event_loop()
    try:
        result = loop.run_until_complete(scan())
    finally:
        loop.close()
    assert result["browse_available"] is True
    assert len(result["found"]) == 2  # the printer is filtered out
    dock = next(f for f in result["found"] if f["host"] == "192.0.2.7")
    assert dock["kind"] == "Network Dock" and dock["already_added"] is True
    studio = next(f for f in result["found"] if f["host"] == "192.0.2.8")
    assert studio["kind"] == "Stream Deck" and studio["already_added"] is False


def test_scan_route_degrades_without_mdns_browse():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    # Older cores: PluginAPI has no mdns_browse attribute at all
    if hasattr(plugin.api, "mdns_browse"):
        plugin.api.mdns_browse = None
    router = plugin._build_ext_router()
    scan = next(r.endpoint for r in router.routes if r.path == "/network/scan")
    loop = __import__("asyncio").new_event_loop()
    try:
        result = loop.run_until_complete(scan())
    finally:
        loop.close()
    assert result == {"browse_available": False, "found": []}


@pytest.mark.asyncio
async def test_release_cancels_hold_even_when_buttons_deleted():
    # Press a hold_repeat key, then delete the buttons (config edit / AI
    # rewrite / page change all look the same to the release path). The
    # release must still cancel the repeat and clear the press highlight —
    # this is the "volume keeps going on its own" leak.
    config = {
        "buttons": [{
            "index": 4, "page": 0,
            "bindings": {"press": [{
                "mode": "hold_repeat", "hold_repeat_ms": 50,
                "action": "macro", "macro": "vol_down",
            }]},
        }],
    }
    plugin, _state, _m, _d = _make_plugin_with_recorders(config)
    session = _session_for(plugin, None)
    session.serial = "TESTDECK"

    await plugin._on_key_change(session, None, 4, True)
    assert 4 in session.hold_tasks
    assert len(plugin.api._periodic_tasks) == 1
    assert 4 in session.pressed_keys

    plugin.api._update_config({"buttons": []})  # the button is gone now
    await plugin._on_key_change(session, None, 4, False)

    assert session.hold_tasks == {}
    assert plugin.api._periodic_tasks == {}
    assert 4 not in session.pressed_keys


@pytest.mark.asyncio
async def test_release_during_overlay_clears_press_state():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    session = _session_for(plugin, None)
    session.serial = "TESTDECK"
    session.overlay_active = True
    session.pressed_keys.add(3)
    session.hold_tasks[3] = plugin.api.create_periodic_task(
        lambda: None, interval_seconds=999, name="stale_hold"
    )

    await plugin._on_key_change(session, None, 3, False)

    assert 3 not in session.pressed_keys
    assert session.hold_tasks == {}
    assert plugin.api._periodic_tasks == {}
    assert session.overlay_active is True  # release never dismisses it


def test_test_route_validates_and_reports_refused():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    router = plugin._build_ext_router()
    test_ep = next(r.endpoint for r in router.routes if r.path == "/network/test")
    loop = __import__("asyncio").new_event_loop()
    try:
        bad = loop.run_until_complete(test_ep({"host": ""}))
        assert bad["success"] is False
        # A localhost port nothing listens on -> connection refused
        import socket as _socket
        probe = _socket.socket()
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
        probe.close()
        refused = loop.run_until_complete(
            test_ep({"host": "127.0.0.1", "port": free_port})
        )
        assert refused["success"] is False and refused["error"]
        # And a live listener -> ok
        srv = _socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        ok = loop.run_until_complete(
            test_ep({"host": "127.0.0.1", "port": srv.getsockname()[1]})
        )
        srv.close()
        assert ok["success"] is True
    finally:
        loop.close()


# ──── Network decks: Settings > Network > Reach devices through ────


@pytest.fixture
def pin(monkeypatch):
    """Pin Reach devices through to an address for the test."""
    from openavc import reach_devices

    def set_to(address):
        monkeypatch.setattr(reach_devices, "address", lambda: address)

    set_to("")
    return set_to


def _deck_at(host):
    dock = _FakeDock(host=host)
    dock.feature_responses[0x08] = b"\x08" + b"\x00" * 31
    dock.feature_responses[0x1C] = _device2_payload(pid=0x0084, serial=b"PLUSSN9")
    return dock


@needs_network
def test_a_network_deck_connects_from_the_chosen_adapter(pin):
    pin(PINNED)
    plugin, _state = _make_plugin({})
    dock = _deck_at(OWN)
    link = net_deck.DockLink(OWN, dock.port, plugin.api.local_address)
    try:
        link._connect_blocking()
        assert link.primary.product_id() == 0x0084
    finally:
        link.close()
        dock.close()
    assert dock.peer == PINNED


@needs_network
def test_with_no_adapter_chosen_a_network_deck_is_not_bound(pin):
    plugin, _state = _make_plugin({})
    dock = _deck_at(OWN)
    link = net_deck.DockLink(OWN, dock.port, plugin.api.local_address)
    try:
        link._connect_blocking()
    finally:
        link.close()
        dock.close()
    assert dock.peer == OWN


@needs_network
def test_the_docked_deck_connection_leaves_from_the_chosen_adapter_too(pin):
    pin(PINNED)
    plugin, _state = _make_plugin({})
    child = _deck_at(OWN)
    link = net_deck.DockLink(OWN, 1, plugin.api.local_address)
    link.primary = type("Primary", (), {"device2": {
        "vid": 0x0FD9, "pid": 0x0084, "serial": "PLUSSN9", "port": child.port,
    }})()
    try:
        link._connect_child_blocking()
        assert link.child is not None
    finally:
        if link.child is not None:
            link.child.close()
        child.close()
    assert child.peer == PINNED


@needs_network
def test_the_network_test_button_says_when_the_chosen_adapter_has_no_address():
    said = "Ethernet 2, chosen in Settings > Network > Reach devices through, has no address."
    plugin, _state, _m, _d = _make_plugin_with_recorders({})

    def refused(host):
        raise ConnectionError(said)

    plugin.api.local_address = refused
    router = plugin._build_ext_router()
    test_ep = next(r.endpoint for r in router.routes if r.path == "/network/test")
    loop = __import__("asyncio").new_event_loop()
    try:
        answer = loop.run_until_complete(test_ep({"host": "192.0.2.10", "port": 5343}))
    finally:
        loop.close()
    assert answer == {"success": False, "error": said}


def test_the_network_test_button_dials_from_the_chosen_adapter(pin):
    import socket as _socket

    pin(PINNED)
    plugin, _state = _make_plugin({})
    router = plugin._build_ext_router()
    test_ep = next(r.endpoint for r in router.routes if r.path == "/network/test")
    srv = _socket.socket()
    srv.bind((OWN, 0))
    srv.listen(1)
    loop = __import__("asyncio").new_event_loop()
    try:
        ok = loop.run_until_complete(test_ep({"host": OWN, "port": srv.getsockname()[1]}))
        assert ok["success"] is True
        srv.settimeout(2.0)
        conn, addr = srv.accept()
        conn.close()
    finally:
        loop.close()
        srv.close()
    assert addr[0] == PINNED


# ──── validate_config: what OpenAVC asks before storing a config ────


def _configurator_config():
    """A config shaped the way the Stream Deck view writes one, including the
    half-filled entries it saves while someone is still choosing (an action
    with no type yet, a rule with no state key yet). The deck uses every part
    of it as written, so nothing here may be reported."""
    return {
        "brightness": 70,
        "button_color": "#1e293b",
        "buttons": [
            {"index": 0, "page": 0, "label": "Power", "bindings": {
                "press": [{"action": "macro", "macro": "system_on"}],
                "feedback": {"key": "var.on", "style_active": {"bg_color": "#16a34a"}},
                "visible_when": {"all": [{"key": "var.on", "operator": "truthy"}]},
            }},
            {"index": 1, "page": 0, "bindings": {"press": [
                {"action": "device.command", "device": "proj", "command": "power", "params": {"on": True},
                 "mode": "toggle", "toggle_key": "var.on", "off_action": {"action": "macro", "macro": "off"}},
            ]}},
            {"index": 2, "page": 1, "bindings": {"press": [
                {"action": "state.set", "key": "var.level", "value": 5, "mode": "hold_repeat", "hold_repeat_ms": 200},
            ]}},
            {"index": 3, "page": 1, "bindings": {"press": [
                {"action": "navigate", "page": "2", "mode": "tap_hold", "hold_threshold_ms": 500,
                 "hold_action": {"action": "navigate", "page": "__prev_page__"}},
            ]}},
            {"index": 4, "page": 0, "bindings": {"press": [{"action": ""}]}},
            {"index": 5, "page": 0, "label_source": "var.name", "value_source": "var.level", "bindings": {}},
        ],
        "global_buttons": [
            {"index": 7, "bindings": {"press": [{"action": "navigate", "page": "__next_page__"}]}},
        ],
        "auto_page": [
            {"page": 1, "when": {"key": "device.proj.power", "operator": "eq", "value": "on"}},
            {"page": 0, "when": {"key": "", "operator": "truthy"}},
        ],
        "auto_brightness": [
            {"level": 30, "when": {"any": [{"key": "var.night", "operator": "=="}]}},
            {"level": 30, "when": {"key": "", "operator": "truthy"}},
        ],
        "idle_dim": {"after_seconds": 300, "level": 10},
        "page_names": {"0": "Home", "1": "Audio"},
        "dials": [
            {"index": 0, "label": "Volume", "adjust": {"key": "var.volume", "step": 2, "min": 0, "max": 100},
             "press": [{"action": "state.set", "key": "var.mute", "value": True}],
             "cw": [{"action": "state.set", "key": "plugin.streamdeck.mode", "value": "trim"}],
             "ccw": [{"action": ""}], "long_press": [{"action": "macro", "macro": "reset"}],
             "pressed_adjust": {"key": "var.bass", "step": 1}, "hold_threshold_ms": 600},
        ],
        "touchscreen": {"idle": "blank", "zones": [
            {"label": "Vol", "x": 0, "w": 200, "value_source": "var.volume",
             "touch": [{"action": "macro", "macro": "mute"}], "drag_adjust": {"key": "var.volume", "step": 1}},
            {"label": "Bass", "feedback": {"key": "var.bass"}},
        ]},
        "info_strip": {"items": [
            {"label": "Room", "value_source": "var.room"},
            {"source": "text", "text": "Hello"},
        ]},
        "virtual_decks": [{"model": "Stream Deck +", "serial": "VIRT-1"}],
        "network_decks": [{"host": "192.0.2.20", "port": 5343, "serial": "", "mdns_sn": ""}],
        "deck_names": {"VIRT-1": "Lectern"},
        "deck_settings": {"VIRT-1": {"brightness": 40}},
        "decks": {"ABC123": {"buttons": [{"index": 0, "page": 0, "bindings": {"press": []}}]}},
    }


def test_validate_config_has_nothing_to_say_about_what_the_view_writes():
    assert StreamDeckPlugin.validate_config(_configurator_config()) == []
    assert StreamDeckPlugin.validate_config({}) == []
    # Anything typed into the view's zone boxes saves, whatever the deck
    # makes of it: the view re-sends the whole config on every edit. (Its
    # network port box takes only a port from 1 to 65535.)
    typed = _configurator_config()
    typed["touchscreen"]["zones"][0].update({"x": -40, "w": 0})
    assert StreamDeckPlugin.validate_config(typed) == []



def test_a_stored_press_that_starts_with_a_non_action_keeps_saving_through_the_view():
    """The Stream Deck view's edits of a stored key whose press starts with an
    entry that is not an action: the entries before the first action written
    back where they were, the first action edited in place. OpenAVC refuses
    only a sentence a save adds, counted with list positions blanked, so none
    of these may add one."""
    def check(press):
        config = _configurator_config()
        config["buttons"][0]["bindings"]["press"] = press
        return Counter(re.sub(r"\[\d+\]", "[]", s) for s in StreamDeckPlugin.validate_config(config))

    toggle = {"action": "macro", "macro": "a", "mode": "toggle", "toggle_key": "var.on", "on_label": "On"}
    later = {"action": "macro", "macro": "b", "mode": "tap"}
    stored = check(["x", toggle, later])
    edits = {
        "a label": ["x", {**toggle, "on_label": "Muted"}, later],
        "a mode change, which drops the later actions": [
            "x", {"action": "macro", "macro": "a", "mode": "hold_repeat"}],
        "a remove, which promotes the next action without its own mode": [
            "x", {"mode": "toggle", "toggle_key": "var.on", "on_label": "On", "action": "macro", "macro": "b"}],
    }
    for edit, press in edits.items():
        assert not check(press) - stored, edit


# Adjusts the dial and the strip read as changing nothing, and ones they use.
_ADJUSTS = [{}, {"step": 5}, {"key": ""}, {"key": None}, {"key": False, "min": 0},
            {"key": 5}, {"key": ["var.v"]},
            {"key": "var.v"}, {"key": "var.v", "step": "2"}]


@pytest.mark.parametrize("adjust", _ADJUSTS, ids=[repr(a) for a in _ADJUSTS])
def test_the_config_check_speaks_for_every_adjust_the_deck_reads_as_none(adjust):
    config = {
        "dials": [{"index": 0, "adjust": adjust, "pressed_adjust": adjust}],
        "touchscreen": {"zones": [{"drag_adjust": adjust}]},
    }
    # One sentence each for the adjust, the pressed_adjust and the drag_adjust.
    problems = StreamDeckPlugin.validate_config(config)
    assert len(problems) == (3 if live_adjust(adjust) is None else 0), problems


def test_a_stored_keyless_adjust_and_idle_dim_of_0_keep_saving_through_the_view():
    """A deck saved before the check spoke of an adjust with no key or an
    idle dim that never comes: the view re-sends both with every other edit,
    and OpenAVC refuses only a sentence a save adds."""
    def check(config):
        return Counter(re.sub(r"\[\d+\]", "[]", s) for s in StreamDeckPlugin.validate_config(config))

    stored_config = _configurator_config()
    stored_config["dials"][0]["pressed_adjust"] = {"step": 1}
    stored_config["touchscreen"]["zones"][0]["drag_adjust"] = {}
    stored_config["idle_dim"] = {"after_seconds": 0, "level": 10}
    stored = check(stored_config)
    assert sum(stored.values()) == 3

    edited = _configurator_config()
    edited.update(idle_dim=stored_config["idle_dim"], touchscreen=stored_config["touchscreen"])
    edited["dials"][0] = {**stored_config["dials"][0], "label": "Master"}
    edited["buttons"].pop(0)
    assert not check(edited) - stored

def _set(path, value):
    def apply(config):
        target = config
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value
    return apply


def _append(path, value):
    def apply(config):
        target = config
        for step in path:
            target = target[step]
        target.append(value)
    return apply


# (what is wrong, the change that makes it wrong, the path the sentence names)
_MALFORMED = [
    ("buttons not a list", _set(["buttons"], {"index": 0}), "buttons is not a list"),
    ("button with no index", _append(["buttons"], {"page": 0}), "buttons[6] has no index"),
    ("index as text", _set(["buttons", 0, "index"], "0"), "buttons[0]: index \"0\""),
    ("negative page", _set(["buttons", 0, "page"], -1), "buttons[0]: page -1"),
    ("unknown action", _set(["buttons", 0, "bindings", "press", 0, "action"], "script.call"),
     "buttons[0].bindings.press[0]: action \"script.call\""),
    ("navigate to a word", _set(["buttons", 3, "bindings", "press", 0, "page"], "home"),
     "buttons[3].bindings.press[0]: page \"home\""),
    ("params not an object", _set(["buttons", 1, "bindings", "press", 0, "params"], "on"),
     "buttons[1].bindings.press[0]: params"),
    ("unknown mode", _set(["buttons", 2, "bindings", "press", 0, "mode"], "hold"),
     "buttons[2].bindings.press[0]: mode \"hold\""),
    ("repeat rate a word", _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], "fast"),
     "buttons[2].bindings.press[0].hold_repeat_ms"),
    ("press as text", _set(["buttons", 4, "bindings", "press"], "macro"),
     "buttons[4].bindings.press is not an action"),
    ("visible_when as text", _set(["buttons", 0, "bindings", "visible_when"], "var.on"),
     "buttons[0].bindings.visible_when is not a condition"),
    ("unknown operator", _set(["auto_page", 0, "when", "operator"], "contains"),
     "auto_page[0].when: operator \"contains\""),
    ("rule with no page", _set(["auto_page", 0], {"when": {"key": "var.on"}}), "auto_page[0] has no page"),
    ("level as a word", _set(["auto_brightness", 0, "level"], "dim"), "auto_brightness[0].level \"dim\""),
    ("idle dim with no delay", _set(["idle_dim"], {"level": 5}), "idle_dim has no after_seconds"),
    ("dial index as text", _set(["dials", 0, "index"], "0"), "dials[0]: index \"0\""),
    ("adjust step as a word", _set(["dials", 0, "adjust", "step"], "big"), "dials[0].adjust.step \"big\""),
    ("a key sets a panel control", _set(["buttons", 2, "bindings", "press", 0, "key"], "ui.btn_1.label"),
     "buttons[2].bindings.press[0]: \"ui.btn_1.label\" is not a variable"),
    ("a dial adjusts a device state", _set(["dials", 0, "adjust", "key"], "device.proj.volume"),
     "dials[0].adjust: \"device.proj.volume\" is not a variable"),
    ("a swipe adjusts another plugin's state", _set(["touchscreen", "zones", 0, "drag_adjust", "key"], "plugin.other.level"),
     "touchscreen.zones[0].drag_adjust: \"plugin.other.level\" is not a variable"),
    ("zone x as text", _set(["touchscreen", "zones", 0, "x"], "0"), "touchscreen.zones[0].x \"0\""),
    ("strip idle unknown", _set(["touchscreen", "idle"], "off"), "touchscreen.idle \"off\""),
    ("three info items", _append(["info_strip", "items"], {"label": "Extra"}), "info_strip.items holds 3"),
    ("unknown virtual model", _set(["virtual_decks", 0, "model"], "Stream Deck Pro"),
     "virtual_decks[0]: model \"Stream Deck Pro\""),
    ("repeated virtual serial", _append(["virtual_decks"], {"model": "Stream Deck XL", "serial": "VIRT-1"}),
     "virtual_decks[1] repeats serial VIRT-1"),
    ("port as a word", _set(["network_decks", 0, "port"], "deck"), "network_decks[0]: port \"deck\""),
    ("deck override not an object", _set(["decks", "ABC123"], []), "decks.ABC123 is not an object"),
    ("problem inside a deck override", _set(["decks", "ABC123", "buttons", 0, "index"], "zero"),
     "decks.ABC123.buttons[0]: index \"zero\""),
    ("brightness as a word", _set(["brightness"], "bright"), "brightness \"bright\""),
]


@pytest.mark.parametrize("change,named", [(c, n) for _, c, n in _MALFORMED],
                         ids=[label for label, _, _ in _MALFORMED])
def test_validate_config_names_the_part_the_deck_would_skip(change, named):
    config = _configurator_config()
    change(config)
    problems = StreamDeckPlugin.validate_config(config)
    assert len(problems) == 1, problems
    assert problems[0].startswith(named), problems[0]


def test_validate_config_is_called_on_the_class_and_never_raises():
    # OpenAVC asks before the plugin is running, so the hook is a class
    # method, and it reads anything it is handed without raising.
    for junk in (None, [], "text", {"buttons": [None, 3, "x"], "dials": [[]], "decks": {"A": None}}):
        assert isinstance(StreamDeckPlugin.validate_config(junk), list)


# ──── validate_config: every sentence, word for word ────
#
# The table above checks that one change produces one sentence naming the
# right part. These pin the whole list the check returns for each shape it
# reads, the wording included, and the shapes it says nothing about.

_EXACT = [
    ('brightness none is fine', _set(["brightness"], None),
     []),
    ('brightness numeric text is fine', _set(["brightness"], "70"),
     []),
    ('deck_names not an object', _set(["deck_names"], ["VIRT-1"]),
     [
         'deck_names is not an object keyed by deck serial, so it is ignored.',
     ]),
    ('decks not an object', _set(["decks"], "ABC123"),
     [
         'decks is not an object keyed by deck serial, so it is ignored.',
     ]),
    ('deck_settings not an object', _set(["deck_settings"], 4),
     [
         'deck_settings is not an object keyed by deck serial, so it is ignored.',
     ]),
    ('deck_settings entry not an object', _set(["deck_settings", "VIRT-1"], 40),
     [
         'deck_settings.VIRT-1 is not an object, so it is ignored.',
     ]),
    ('deck_settings brightness a word', _set(["deck_settings", "VIRT-1", "brightness"], "dim"),
     [
         'deck_settings.VIRT-1.brightness "dim" is not a number, so it is ignored.',
     ]),
    ('deck_settings brightness numeric text', _set(["deck_settings", "VIRT-1", "brightness"], "40"),
     []),
    ('virtual_decks not a list', _set(["virtual_decks"], {"model": "Stream Deck XL"}),
     [
         'virtual_decks is not a list, so no virtual deck is created.',
     ]),
    ('virtual deck not an object', _append(["virtual_decks"], "Stream Deck XL"),
     [
         'virtual_decks[1] is not an object, so no deck is created for it.',
     ]),
    ('virtual deck serial only symbols', _set(["virtual_decks", 0, "serial"], "!!"),
     [
         'virtual_decks[0] has no serial made of letters, digits, - or _, so no deck is created for it.',
     ]),
    ('virtual deck no serial', _set(["virtual_decks", 0], {"model": "Stream Deck XL"}),
     [
         'virtual_decks[0] has no serial made of letters, digits, - or _, so no deck is created for it.',
     ]),
    ('virtual deck serial cleaned to a repeat', _append(["virtual_decks"], {"model": "Stream Deck XL", "serial": "VIRT 1!"}),
     []),
    ('virtual deck bad model and no serial', _set(["virtual_decks", 0], {"model": 7}),
     [
         'virtual_decks[0]: model 7 is not a virtual deck model (Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream Deck XL, Stream Deck +, Stream Deck Pedal), so no deck is created for it.',
         'virtual_decks[0] has no serial made of letters, digits, - or _, so no deck is created for it.',
     ]),
    # The first entry makes no deck, so serial A is free and the second
    # entry makes the XL deck A: only the first is named.
    ('virtual repeat after a bad model', _set(["virtual_decks"], [{"model": "bogus", "serial": "A"}, {"model": "Stream Deck XL", "serial": "A"}]),
     [
         'virtual_decks[0]: model "bogus" is not a virtual deck model (Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream Deck XL, Stream Deck +, Stream Deck Pedal), so no deck is created for it.',
     ]),
    # An entry with no model the plugin has makes no deck whatever its
    # serial, so its serial repeating an earlier deck's is not a reason.
    ('virtual bad model repeating a deck', _append(["virtual_decks"], {"model": "bogus", "serial": "VIRT-1"}),
     [
         'virtual_decks[1]: model "bogus" is not a virtual deck model (Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream Deck XL, Stream Deck +, Stream Deck Pedal), so no deck is created for it.',
     ]),
    ('virtual deck model a list', _set(["virtual_decks", 0, "model"], ["Stream Deck XL"]),
     [
         'virtual_decks[0]: model list is not a virtual deck model (Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream Deck XL, Stream Deck +, Stream Deck Pedal), so no deck is created for it.',
     ]),
    ('virtual deck model an object', _set(["virtual_decks", 0, "model"], {"name": "Stream Deck XL"}),
     [
         'virtual_decks[0]: model dict is not a virtual deck model (Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream Deck XL, Stream Deck +, Stream Deck Pedal), so no deck is created for it.',
     ]),
    ('network_decks not a list', _set(["network_decks"], "192.0.2.20"),
     [
         'network_decks is not a list, so no network deck is added.',
     ]),
    ('network deck not an object', _append(["network_decks"], "192.0.2.21"),
     [
         'network_decks[1] is not an object, so no deck is added for it.',
     ]),
    ('network deck no host', _set(["network_decks", 0, "host"], "  "),
     [
         'network_decks[0] has no host, so no deck is added for it.',
     ]),
    ('network deck no host and bad port', _set(["network_decks", 0], {"port": "x"}),
     [
         'network_decks[0] has no host, so no deck is added for it.',
         'network_decks[0]: port "x" is not a number, so no deck is added for it.',
     ]),
    ('network deck repeated', _append(["network_decks"], {"host": " 192.0.2.20 ", "port": "5343"}),
     [
         'network_decks[1] repeats 192.0.2.20:5343, so no second deck is added.',
     ]),
    ('network deck default port repeat', _append(["network_decks"], {"host": "192.0.2.20"}),
     [
         'network_decks[1] repeats 192.0.2.20:5343, so no second deck is added.',
     ]),
    ('network deck port 0 then a repeat', _set(["network_decks"], [{"host": "h", "port": 0}, {"host": "h", "port": 0}, {"host": "h", "port": 70000}]),
     [
         'network_decks[0]: port 0 is not between 1 and 65535, so no deck is added for it.',
         'network_decks[1]: port 0 is not between 1 and 65535, so no deck is added for it.',
         'network_decks[2]: port 70000 is not between 1 and 65535, so no deck is added for it.',
     ]),
    ('network deck port infinite', _set(["network_decks", 0, "port"], float("inf")),
     [
         'network_decks[0]: port Infinity is not a number, so no deck is added for it.',
     ]),
    ('network deck port a list', _set(["network_decks", 0, "port"], [5343]),
     [
         'network_decks[0]: port list is not a number, so no deck is added for it.',
     ]),
    ('global_buttons not a list', _set(["global_buttons"], {}),
     [
         'global_buttons is not a list, so it is ignored.',
     ]),
    ('auto_page not a list', _set(["auto_page"], "x"),
     [
         'auto_page is not a list, so it is ignored.',
     ]),
    ('auto_brightness not a list', _set(["auto_brightness"], 1),
     [
         'auto_brightness is not a list, so it is ignored.',
     ]),
    ('dials not a list', _set(["dials"], {"index": 0}),
     [
         'dials is not a list, so it is ignored.',
     ]),
    ('page_names not an object', _set(["page_names"], ["Home"]),
     [
         'page_names is not an object, so it is ignored.',
     ]),
    ('button not an object', _append(["buttons"], 3),
     [
         'buttons[6] is not an object, so it is on no key.',
     ]),
    # The deck finds a key whose index equals the key's number, as true
    # equals 1.
    ('button index a bool', _set(["buttons", 0, "index"], True),
     []),
    ('button page null', _set(["buttons", 0, "page"], None),
     [
         'buttons[0]: page null is not a page number (0 or more), so the key never shows.',
     ]),
    ('button index a fraction', _set(["buttons", 0, "index"], 1.5),
     [
         'buttons[0]: index 1.5 is not a key number (0 or more), so it is on no key.',
     ]),
    ('button index whole float', _set(["buttons", 0, "index"], 2.0),
     []),
    ('global button with a bad page', _set(["global_buttons", 0, "page"], "x"),
     []),
    ('button label_source not text', _set(["buttons", 5, "label_source"], 4),
     [
         'buttons[5].label_source is not a state key, so the deck stops updating its keys.',
     ]),
    ('button value_source not text', _set(["buttons", 5, "value_source"], ["var.level"]),
     [
         'buttons[5].value_source is not a state key, so the deck stops updating its keys.',
     ]),
    ('bindings not an object', _set(["buttons", 0, "bindings"], []),
     [
         'buttons[0].bindings is not an object, so the key does nothing.',
     ]),
    ('press is one action object', _set(["buttons", 0, "bindings", "press"], {"action": "script.call"}),
     [
         'buttons[0].bindings.press: action "script.call" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
     ]),
    ('press holds a number', _set(["buttons", 0, "bindings", "press"], [5]),
     [
         'buttons[0].bindings.press[0] is not an action, so it does nothing.',
     ]),
    ('press empty list', _set(["buttons", 0, "bindings", "press"], []),
     []),
    ('press first not an object', _set(["buttons", 0, "bindings", "press"], ["x", {"action": "macro"}]),
     [
         'buttons[0].bindings.press[0] is not an action, so it does nothing.',
         'buttons[0].bindings.press[1] is the first action in the list, so the key takes its mode from it.',
     ]),
    ('press a toggle after two non-objects', _set(["buttons", 0, "bindings", "press"], [
        5, "x", {"action": "macro", "macro": "a", "mode": "toggle", "toggle_key": "var.on"}]),
     [
         'buttons[0].bindings.press[0] is not an action, so it does nothing.',
         'buttons[0].bindings.press[1] is not an action, so it does nothing.',
         'buttons[0].bindings.press[2] is the first action in the list, so the key takes its mode from it.',
     ]),
    ('press settings read from the first object', _set(["buttons", 0, "bindings", "press"], [
        "x", {"action": "macro", "macro": "a", "mode": "hold", "hold_repeat_ms": "fast"}]),
     [
         'buttons[0].bindings.press[0] is not an action, so it does nothing.',
         'buttons[0].bindings.press[1] is the first action in the list, so the key takes its mode from it.',
         'buttons[0].bindings.press[1]: mode "hold" is not one a key has (tap, toggle, hold_repeat, tap_hold), so the key acts as a tap.',
         'buttons[0].bindings.press[1].hold_repeat_ms "fast" is not a number, so the key repeats every 200 ms.',
     ]),
    ('press a mode on a later action', _set(["buttons", 0, "bindings", "press"], [
        {"action": "macro", "macro": "a"},
        {"action": "macro", "macro": "b", "mode": "toggle", "toggle_key": "var.on"},
        "x",
        {"action": "macro", "macro": "c", "mode": "tap"}]),
     [
         'buttons[0].bindings.press[2] is not an action, so it does nothing.',
         'buttons[0].bindings.press[1]: mode "toggle" does nothing, since only the first action\'s mode is used.',
         'buttons[0].bindings.press[3]: mode "tap" does nothing, since only the first action\'s mode is used.',
     ]),
    ('press a mode on a later action after a non-object', _set(["buttons", 0, "bindings", "press"], [
        "x", {"action": "macro", "macro": "a"}, {"action": "macro", "macro": "b", "mode": "tap_hold"}]),
     [
         'buttons[0].bindings.press[0] is not an action, so it does nothing.',
         'buttons[0].bindings.press[1] is the first action in the list, so the key takes its mode from it.',
         'buttons[0].bindings.press[2]: mode "tap_hold" does nothing, since only the first action\'s mode is used.',
     ]),
    ('navigate page none', _set(["buttons", 3, "bindings", "press", 0, "page"], None),
     []),
    ('navigate page next', _set(["buttons", 3, "bindings", "press", 0, "page"], "__next_page__"),
     []),
    ('navigate page a float', _set(["buttons", 3, "bindings", "press", 0, "page"], 2.7),
     []),
    ('navigate page a list', _set(["buttons", 3, "bindings", "press", 0, "page"], [2]),
     [
         'buttons[3].bindings.press[0]: page list is not a page number, "__next_page__" or "__prev_page__", so the key does not change page.',
     ]),
    ('state.set to a device', _set(["buttons", 2, "bindings", "press", 0, "key"], "device.proj.power"),
     [
         'buttons[2].bindings.press[0]: "device.proj.power" is not a variable (var.*) or the deck\'s own plugin.streamdeck.* state, the only keys a deck writes, so the action does nothing.',
     ]),
    ('state.set with no key', _set(["buttons", 2, "bindings", "press", 0, "key"], ""),
     []),
    ('state.set with a numeric key', _set(["buttons", 2, "bindings", "press", 0, "key"], 9),
     []),
    ('hold threshold as numeric text', _set(["buttons", 3, "bindings", "press", 0, "hold_threshold_ms"], "500"),
     []),
    ('hold threshold a word', _set(["buttons", 3, "bindings", "press", 0, "hold_threshold_ms"], "long"),
     [
         'buttons[3].bindings.press[0].hold_threshold_ms "long" is not a number, so the key waits 500 ms for a long press.',
     ]),
    ('hold repeat a bool', _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], True),
     [
         'buttons[2].bindings.press[0].hold_repeat_ms true is not a number, so the key repeats every 200 ms.',
     ]),
    ('hold repeat a list', _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], [300]),
     [
         'buttons[2].bindings.press[0].hold_repeat_ms list is not a number, so the key repeats every 200 ms.',
     ]),
    ('hold repeat of 0, as the number box can type', _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], 0),
     []),
    ('hold repeat below 0, as the number box can type', _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], -5),
     []),
    ('hold repeat null', _set(["buttons", 2, "bindings", "press", 0, "hold_repeat_ms"], None),
     []),
    ('mode none is fine', _set(["buttons", 1, "bindings", "press", 0, "mode"], None),
     []),
    ('off_action unknown', _set(["buttons", 1, "bindings", "press", 0, "off_action"], {"action": "x"}),
     [
         'buttons[1].bindings.press[0].off_action: action "x" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
     ]),
    # buttons[1] is a toggle with no toggle_value, which never turns off.
    ('off_action not an object, never sent', _set(["buttons", 1, "bindings", "press", 0, "off_action"], "macro"),
     []),
    ('off_action not an object', _set(["buttons", 1, "bindings", "press", 0], {
        "action": "macro", "macro": "on", "mode": "toggle", "toggle_key": "var.on",
        "toggle_value": True, "off_action": "macro"}),
     [
         "buttons[1].bindings.press[0].off_action is not an action, so turning the toggle off runs the key's press instead.",
     ]),
    ('off_action empty', _set(["buttons", 1, "bindings", "press", 0], {
        "action": "macro", "macro": "on", "mode": "toggle", "toggle_key": "var.on",
        "toggle_value": True, "off_action": {}}),
     [
         "buttons[1].bindings.press[0].off_action is empty, so turning the toggle off runs the key's press instead.",
     ]),
    ('hold_action null', _set(["buttons", 3, "bindings", "press", 0, "hold_action"], None),
     [
         "buttons[3].bindings.press[0].hold_action is empty, so a long press runs the key's press instead.",
     ]),
    ('hold_action navigate word', _set(["buttons", 3, "bindings", "press", 0, "hold_action", "page"], "home"),
     [
         'buttons[3].bindings.press[0].hold_action: page "home" is not a page number, "__next_page__" or "__prev_page__", so the key does not change page.',
     ]),
    ('second press action unknown', _append(["buttons", 0, "bindings", "press"], {"action": "x", "mode": "bogus"}),
     [
         'buttons[0].bindings.press[1]: action "x" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
         'buttons[0].bindings.press[1]: mode "bogus" does nothing, since only the first action\'s mode is used.',
     ]),
    ('feedback not an object', _set(["buttons", 0, "bindings", "feedback"], "var.on"),
     [
         'buttons[0].bindings.feedback is not an object, so the key never changes look.',
     ]),
    ('feedback key not text', _set(["buttons", 0, "bindings", "feedback", "key"], 1),
     [
         'buttons[0].bindings.feedback.key is not a state key, so the deck stops updating its keys.',
     ]),
    ('visible_when all not a list', _set(["buttons", 0, "bindings", "visible_when"], {"all": "var.on"}),
     [
         'buttons[0].bindings.visible_when.all is not a list of conditions, so the key stays hidden.',
     ]),
    ('visible_when all none', _set(["buttons", 0, "bindings", "visible_when"], {"all": None, "key": "var.on"}),
     []),
    ('visible_when nested child bad', _set(["buttons", 0, "bindings", "visible_when"], {"any": [{"key": 3}, "x", {"key": "var.on", "operator": 4}]}),
     [
         'buttons[0].bindings.visible_when.any[0].key is not a state key, so the key stays hidden.',
         'buttons[0].bindings.visible_when.any[1] is not a condition object, so the key stays hidden.',
         'buttons[0].bindings.visible_when.any[2]: operator 4 is not one the deck knows (eq, ne, gt, lt, gte, lte, truthy, falsy), so the key stays hidden.',
     ]),
    # A condition with no key of its own is never compared, so its operator
    # is never read.
    ('visible_when operator with no key', _set(["buttons", 0, "bindings", "visible_when"], {"operator": 4, "any": [{"key": "var.on"}]}),
     []),
    ('visible_when operator alias', _set(["buttons", 0, "bindings", "visible_when"], {"key": "var.on", "operator": ">="}),
     []),
    ('visible_when operator not text', _set(["buttons", 0, "bindings", "visible_when"], {"key": "var.on", "operator": ["eq"]}),
     [
         'buttons[0].bindings.visible_when: operator list is not one the deck knows (eq, ne, gt, lt, gte, lte, truthy, falsy), so the key stays hidden.',
     ]),
    ('visible_when operator null', _set(["buttons", 0, "bindings", "visible_when"], {"key": "var.on", "operator": None}),
     [
         'buttons[0].bindings.visible_when: operator is blank, so the key stays hidden.',
     ]),
    ('visible_when operator blank in a group', _set(["buttons", 0, "bindings", "visible_when"], {"any": [{"key": "var.on", "operator": " "}]}),
     [
         'buttons[0].bindings.visible_when.any[0]: operator is blank, so the key stays hidden.',
     ]),
    ('visible_when operator left out', _set(["buttons", 0, "bindings", "visible_when"], {"key": "var.on", "value": True}),
     []),
    ('visible_when key beside both groups', _set(["buttons", 0, "bindings", "visible_when"], {"key": "var.on", "all": [{"key": "var.a"}], "any": [{"key": "var.b"}]}),
     []),
    ('auto_page when operator blank', _set(["auto_page", 0, "when", "operator"], ""),
     [
         'auto_page[0].when: operator is blank, so it never matches.',
     ]),
    ('several problems on one button', _set(["buttons", 0], {"index": "a", "page": "b", "label_source": 1, "bindings": {"press": [{"action": "x"}], "feedback": [], "visible_when": 3}}),
     [
         'buttons[0]: index "a" is not a key number (0 or more), so it is on no key.',
         'buttons[0]: page "b" is not a page number (0 or more), so the key never shows.',
         'buttons[0].label_source is not a state key, so the deck stops updating its keys.',
         'buttons[0].bindings.press[0]: action "x" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
         'buttons[0].bindings.feedback is not an object, so the key never changes look.',
         'buttons[0].bindings.visible_when is not a condition object, so the key stays hidden.',
     ]),
    ('auto_page rule not an object', _append(["auto_page"], "x"),
     [
         'auto_page[2] is not an object, so it is skipped.',
     ]),
    ('auto_page no when', _set(["auto_page", 0], {"page": 1}),
     [
         'auto_page[0] has no when, so it is skipped.',
     ]),
    ('auto_page when bad operator', _set(["auto_page", 0, "when", "operator"], "has"),
     [
         'auto_page[0].when: operator "has" is not one the deck knows (eq, ne, gt, lt, gte, lte, truthy, falsy), so it never matches.',
     ]),
    ('auto_page page a float', _set(["auto_page", 0, "page"], 1.9),
     []),
    ('auto_page page a list', _set(["auto_page", 0, "page"], [1]),
     [
         'auto_page[0].page list is not a page number, so it is skipped.',
     ]),
    ('auto_page empty rule', _set(["auto_page", 0], {}),
     [
         'auto_page[0] has no when, so it is skipped.',
         'auto_page[0] has no page, so it is skipped.',
     ]),
    ('auto_brightness no level', _set(["auto_brightness", 0], {"when": {"key": "var.night"}}),
     [
         'auto_brightness[0] has no level, so it is skipped.',
     ]),
    ('auto_brightness when not an object', _set(["auto_brightness", 0, "when"], "var.night"),
     [
         'auto_brightness[0].when is not a condition object, so it never matches.',
     ]),
    ('auto_brightness level numeric text', _set(["auto_brightness", 0, "level"], "30"),
     []),
    ('idle_dim not an object', _set(["idle_dim"], 300),
     [
         'idle_dim is not an object, so the deck never dims.',
     ]),
    ('idle_dim level a word', _set(["idle_dim", "level"], "low"),
     [
         'idle_dim.level "low" is not a number, so the deck never dims.',
     ]),
    ('idle_dim delay of 0, as an emptied number box wrote', _set(["idle_dim", "after_seconds"], 0),
     [
         'idle_dim.after_seconds 0 is not above 0, so the deck never dims.',
     ]),
    ('idle_dim delay negative', _set(["idle_dim", "after_seconds"], -5),
     [
         'idle_dim.after_seconds -5 is not above 0, so the deck never dims.',
     ]),
    ('idle_dim delay negative text', _set(["idle_dim", "after_seconds"], "-5"),
     [
         'idle_dim.after_seconds "-5" is not above 0, so the deck never dims.',
     ]),
    ('idle_dim delay nan', _set(["idle_dim", "after_seconds"], "nan"),
     [
         'idle_dim.after_seconds "nan" is not a number, so the deck never dims.',
     ]),
    ('idle_dim delay a fraction as text', _set(["idle_dim", "after_seconds"], "0.5"),
     []),
    ('deck override idle_dim delay of 0', _set(["decks", "ABC123", "idle_dim"], {"after_seconds": 0, "level": 5}),
     [
         'decks.ABC123.idle_dim.after_seconds 0 is not above 0, so the deck never dims.',
     ]),
    ('idle_dim empty', _set(["idle_dim"], {}),
     [
         'idle_dim has no after_seconds, so the deck never dims.',
         'idle_dim has no level, so the deck never dims.',
     ]),
    ('dial not an object', _append(["dials"], "x"),
     [
         'dials[1] is not an object, so it is on no dial.',
     ]),
    ('dial no index', _set(["dials", 0], {"label": "Vol"}),
     [
         'dials[0] has no index, so it is on no dial.',
     ]),
    ('dial negative index', _set(["dials", 0, "index"], -1),
     [
         'dials[0]: index -1 is not a dial number (0 or more), so it is on no dial.',
     ]),
    ('dial press unknown', _set(["dials", 0, "press"], [{"action": "x"}]),
     [
         'dials[0].press[0]: action "x" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
     ]),
    ('dial pressed_cw a word', _set(["dials", 0, "pressed_cw"], "x"),
     [
         'dials[0].pressed_cw is not an action or a list of actions, so it does nothing.',
     ]),
    ('dial long_touch to a device', _set(["dials", 0, "long_touch"], {"action": "state.set", "key": "device.x.y"}),
     [
         'dials[0].long_touch: "device.x.y" is not a variable (var.*) or the deck\'s own plugin.streamdeck.* state, the only keys a deck writes, so the action does nothing.',
     ]),
    ('dial adjust not an object', _set(["dials", 0, "adjust"], "var.volume"),
     [
         'dials[0].adjust is not an object, so turning does not change anything.',
     ]),
    ('dial adjust key not text', _set(["dials", 0, "adjust", "key"], 5),
     [
         'dials[0].adjust.key is not a state key, so turning does not change anything.',
     ]),
    ('dial adjust with no key', _set(["dials", 0, "adjust"], {"step": 5}),
     [
         'dials[0].adjust names no state key, so turning does not change anything.',
     ]),
    ('dial adjust key blank', _set(["dials", 0, "adjust", "key"], ""),
     [
         'dials[0].adjust names no state key, so turning does not change anything.',
     ]),
    ('dial adjust key a list, said once', _set(["dials", 0, "adjust", "key"], []),
     [
         'dials[0].adjust.key is not a state key, so turning does not change anything.',
     ]),
    ('dial pressed_adjust with no key', _set(["dials", 0, "pressed_adjust"], {}),
     [
         'dials[0].pressed_adjust names no state key, so it is ignored.',
     ]),
    ('dial pressed_adjust key null', _set(["dials", 0, "pressed_adjust"], {"key": None, "step": 1}),
     [
         'dials[0].pressed_adjust names no state key, so it is ignored.',
     ]),
    ('dial adjust min and max words', _set(["dials", 0, "adjust"], {"key": "var.v", "min": "lo", "max": "hi", "step": "2"}),
     [
         'dials[0].adjust.min "lo" is not a number, so it is ignored.',
         'dials[0].adjust.max "hi" is not a number, so it is ignored.',
     ]),
    ('dial pressed_adjust to a panel', _set(["dials", 0, "pressed_adjust", "key"], "ui.x.y"),
     [
         'dials[0].pressed_adjust: "ui.x.y" is not a variable (var.*) or the deck\'s own plugin.streamdeck.* state, the only keys a deck writes, so the deck does not change it.',
     ]),
    ('dial hold threshold a word', _set(["dials", 0, "hold_threshold_ms"], "long"),
     [
         'dials[0].hold_threshold_ms "long" is not a number, so the dial waits 500 ms for a long press.',
     ]),
    ('dial hold threshold of 0, as the number box can type', _set(["dials", 0, "hold_threshold_ms"], 0),
     []),
    ('dial hold threshold numeric text', _set(["dials", 0, "hold_threshold_ms"], "600"),
     []),
    ('touchscreen not an object', _set(["touchscreen"], "clock"),
     [
         'touchscreen is not an object, so it is ignored.',
     ]),
    ('touchscreen none is fine', _set(["touchscreen"], None),
     []),
    ('touchscreen idle clock', _set(["touchscreen", "idle"], "clock"),
     []),
    ('touchscreen zones not a list', _set(["touchscreen", "zones"], {"label": "x"}),
     [
         'touchscreen.zones is not a list, so the strip lays out its own zones.',
     ]),
    ('touchscreen zones none', _set(["touchscreen", "zones"], None),
     []),
    ('zone not an object then a zone', _set(["touchscreen", "zones"], ["x", {"x": "0"}]),
     [
         'touchscreen.zones[0] is not an object, so it is skipped.',
         'touchscreen.zones[1].x "0" is not a number, so the zone is placed by an even split instead.',
     ]),
    ('zone not an object', _append(["touchscreen", "zones"], "x"),
     [
         'touchscreen.zones[2] is not an object, so it is skipped.',
     ]),
    ('zone w a bool', _set(["touchscreen", "zones", 0, "w"], True),
     []),
    ('zone x and w text', _set(["touchscreen", "zones", 0], {"x": "0", "w": "10"}),
     [
         'touchscreen.zones[0].x "0" is not a number, so the zone is placed by an even split instead.',
         'touchscreen.zones[0].w "10" is not a number, so the zone is placed by an even split instead.',
     ]),
    ('zone touch unknown', _set(["touchscreen", "zones", 0, "touch"], [{"action": "x"}]),
     [
         'touchscreen.zones[0].touch[0]: action "x" is not one a deck runs (macro, device.command, state.set, navigate), so it does nothing.',
     ]),
    ('zone long_touch a word', _set(["touchscreen", "zones", 0, "long_touch"], "x"),
     [
         'touchscreen.zones[0].long_touch is not an action or a list of actions, so it does nothing.',
     ]),
    ('zone drag_adjust not an object', _set(["touchscreen", "zones", 0, "drag_adjust"], 1),
     [
         'touchscreen.zones[0].drag_adjust is not an object, so turning does not change anything.',
     ]),
    ('zone drag_adjust with no key', _set(["touchscreen", "zones", 0, "drag_adjust"], {"step": 1, "fader": True}),
     [
         'touchscreen.zones[0].drag_adjust names no state key, so swiping the zone does not change anything.',
     ]),
    ('zone value_source not text', _set(["touchscreen", "zones", 0, "value_source"], 1),
     [
         'touchscreen.zones[0].value_source is not a state key, so the deck stops updating the strip.',
     ]),
    ('zone key not text', _set(["touchscreen", "zones", 0, "key"], 1),
     [
         'touchscreen.zones[0].key is not a state key, so the deck stops updating the strip.',
     ]),
    ('zone feedback not an object', _set(["touchscreen", "zones", 1, "feedback"], "var.bass"),
     [
         'touchscreen.zones[1].feedback is not an object, so the zone never changes look.',
     ]),
    ('touchscreen idle and zones bad', _set(["touchscreen"], {"idle": 0, "zones": 1}),
     [
         'touchscreen.idle 0 is not "clock" or "blank", so the strip shows the clock.',
         'touchscreen.zones is not a list, so the strip lays out its own zones.',
     ]),
    ('info_strip not an object', _set(["info_strip"], []),
     [
         'info_strip is not an object, so the screen shows the clock.',
     ]),
    ('info_strip none is fine', _set(["info_strip"], None),
     []),
    ('info_strip label_source not text', _set(["info_strip", "label_source"], 1),
     [
         'info_strip.label_source is not a state key, so the deck stops updating the screen.',
     ]),
    ('info_strip items not a list', _set(["info_strip", "items"], {}),
     [
         'info_strip.items is not a list, so it is ignored.',
     ]),
    ('info_strip items none', _set(["info_strip", "items"], None),
     []),
    ('info item not an object', _set(["info_strip", "items", 0], "x"),
     [
         'info_strip.items[0] is not an object, so it is skipped.',
     ]),
    ('info item value_source not text', _set(["info_strip", "items", 0, "value_source"], 3),
     [
         'info_strip.items[0].value_source is not a state key, so the deck stops updating the screen.',
     ]),
    ('info items three with a junk one', _append(["info_strip", "items"], "x"),
     [
         'info_strip.items[2] is not an object, so it is skipped.',
     ]),
    ('info items four', _set(["info_strip", "items"], [{"label": "Room"}, {"source": "text"}, {"label": "a"}, {"label": "b"}]),
     [
         'info_strip.items holds 4 items, and the screen fits two, so the ones after the second are not drawn.',
     ]),
    ('deck override layout problems', _set(["decks", "ABC123"], {"buttons": "x", "dials": [{"index": "a"}], "idle_dim": 1, "page_names": 2, "touchscreen": 3, "info_strip": 4}),
     [
         'decks.ABC123.buttons is not a list, so it is ignored.',
         'decks.ABC123.dials[0]: index "a" is not a dial number (0 or more), so it is on no dial.',
         'decks.ABC123.touchscreen is not an object, so it is ignored.',
         'decks.ABC123.info_strip is not an object, so the screen shows the clock.',
         'decks.ABC123.idle_dim is not an object, so the deck never dims.',
         'decks.ABC123.page_names is not an object, so it is ignored.',
     ]),
    ('deck override global button page fine', _set(["decks", "ABC123"], {"global_buttons": [{"index": 0, "page": "x"}]}),
     []),
    ('two deck overrides', _set(["decks"], {"A": {"buttons": [{"index": "x"}]}, "B": [], "C": {"auto_page": [{"when": 1, "page": "p"}]}}),
     [
         'decks.A.buttons[0]: index "x" is not a key number (0 or more), so it is on no key.',
         'decks.B is not an object, so that deck uses the main layout.',
         'decks.C.auto_page[0].when is not a condition object, so it never matches.',
         'decks.C.auto_page[0].page "p" is not a page number, so it is skipped.',
     ]),
]


@pytest.mark.parametrize("change,expected", [(c, e) for _, c, e in _EXACT],
                         ids=[label for label, _, _ in _EXACT])
def test_validate_config_says_exactly_this(change, expected):
    config = _configurator_config()
    change(config)
    assert StreamDeckPlugin.validate_config(config) == expected


# ──── The condition operators: the edges ────


@pytest.mark.parametrize("alias,canonical", [
    ("equals", "eq"), ("not_equals", "ne"), ("==", "eq"), ("!=", "ne"),
    (">", "gt"), ("<", "lt"), (">=", "gte"), ("<=", "lte"),
    ("equal", "eq"), ("not_equal", "ne"), ("greater_than", "gt"), ("less_than", "lt"),
    ("greater_or_equal", "gte"), ("less_or_equal", "lte"),
])
def test_every_operator_alias_answers_as_its_operator(alias, canonical):
    for actual, target in ((1, 2), (2, 1), (2, 2), ("on", "on"), ("on", "off"), (True, "yes")):
        assert eval_operator(alias, actual, target) == eval_operator(canonical, actual, target)


def test_eval_operator_orders_two_words_as_text():
    assert eval_operator("gt", "b", "a") is True
    assert eval_operator("lt", "b", "a") is False
    assert eval_operator("lt", "a", "b") is True
    assert eval_operator("gte", "a", "a") is True
    assert eval_operator("gte", "a", "b") is False
    assert eval_operator("lte", "b", "a") is False
    assert eval_operator("lte", "a", "b") is True
    assert eval_operator("lte", "a", "a") is True
    # Values that are neither numbers nor two words are never in order.
    assert eval_operator("gt", "a", [1]) is False
    assert eval_operator("lte", {}, "a") is False
    assert eval_operator("gte", None, None) is False


def test_eval_operator_compares_as_the_platform_does_where_types_differ():
    # A bool against a word that is not a yes or a no.
    assert eval_operator("eq", True, "maybe") is False
    assert eval_operator("ne", True, "maybe") is True
    # A bool against a number: a number other than zero is true.
    assert eval_operator("eq", True, 1) is True
    assert eval_operator("eq", True, 2) is True
    assert eval_operator("ne", False, 0) is False
    # Two different types, neither a number.
    assert eval_operator("eq", "a", ["a"]) is False
    # A reading that has not arrived: a reader that acts makes no decision on
    # it, and one that shows or hides reads it as unequal to every value.
    assert eval_operator("ne", None, "x") is False
    assert eval_operator("ne", None, "x", SURFACE) is True
    assert eval_operator("eq", None, "x", SURFACE) is False
    # An authored null compares with nothing, in either mode.
    assert eval_operator("eq", None, None) is False
    assert eval_operator("ne", "x", None, SURFACE) is False
    # A number written as text against a float.
    assert eval_operator("eq", "1.0", 1) is True
    assert eval_operator("ne", "2", 2.5) is True
    # Bool words, in any case and trimmed, enabled and disabled among them.
    assert eval_operator("eq", True, "YES") is True
    assert eval_operator("eq", False, "Off") is True
    assert eval_operator("eq", True, "0") is False
    assert eval_operator("eq", True, " enabled ") is True
    assert eval_operator("eq", False, "Disabled") is True
    # Two words, apart from case.
    assert eval_operator("eq", "HDMI", "hdmi") is True
    assert eval_operator("ne", "HDMI", "hdmi") is False


# ──── Teardown: stopping the plugin, and a deck that goes away ────


class _Handle:
    """A timer or task handle; records its cancel in the shared call list."""

    def __init__(self, calls, name):
        self.calls, self.name = calls, name

    def cancel(self):
        self.calls.append(("cancel", self.name))


class _ClosingDeck:
    """Records reset() and close() in the shared call list; either can fail."""

    def __init__(self, calls, name, fail=None):
        self.calls, self.name, self.fail = calls, name, fail

    def reset(self):
        self.calls.append(("reset", self.name))
        if self.fail == "reset":
            raise RuntimeError(f"{self.name} reset failed")

    def close(self):
        self.calls.append(("close", self.name))
        if self.fail == "close":
            raise RuntimeError(f"{self.name} close failed")


class _ClosingLink:
    def __init__(self, calls, name):
        self.calls, self.name = calls, name

    def close(self):
        self.calls.append(("link closed", self.name))


def _arm_timers(session, calls, name):
    """One of every timer a deck's teardown cancels."""
    session.mirror_bump_handle = _Handle(calls, f"{name} bump")
    session.overlay_handle = _Handle(calls, f"{name} overlay")
    session.strip_render_task = _Handle(calls, f"{name} strip")
    session.flash_zones = {0: _Handle(calls, f"{name} flash 0"), 2: _Handle(calls, f"{name} flash 2")}
    session.macro_clear_handles = {(0, 1): _Handle(calls, f"{name} macro")}


def _timers_left(session):
    return (
        session.mirror_bump_handle, session.overlay_handle, session.strip_render_task,
        session.flash_zones, session.macro_clear_handles,
    )


@pytest.mark.asyncio
async def test_stop_cancels_every_timer_then_releases_each_deck():
    plugin, _state, _m, _d = _make_plugin_with_recorders({})
    calls = []
    sessions = []
    for name, fail in (("a", None), ("b", "reset"), ("c", "close")):
        session = _session_for(plugin)
        session.deck = _ClosingDeck(calls, name, fail)
        _arm_timers(session, calls, name)
        session.hold_tasks = {1: "kept"}
        sessions.append(session)
    idle = _session_for(plugin)   # a deck with no timer running
    idle.deck = _ClosingDeck(calls, "d")
    plugin._dock_links = {"h1:5343": _ClosingLink(calls, "h1"), "h2:5343": _ClosingLink(calls, "h2")}
    plugin._mirror_blobs = {("A", "key_0"): (b"", "image/png")}

    await plugin.stop()

    deck_calls = []
    for name, released in (("a", ["reset", "close"]), ("b", ["reset"]), ("c", ["reset", "close"])):
        deck_calls += [
            ("cancel", f"{name} bump"), ("cancel", f"{name} overlay"), ("cancel", f"{name} strip"),
            ("cancel", f"{name} flash 0"), ("cancel", f"{name} flash 2"), ("cancel", f"{name} macro"),
        ] + [(step, name) for step in released]
    deck_calls += [("reset", "d"), ("close", "d")]
    assert calls == deck_calls + [("link closed", "h1"), ("link closed", "h2")]
    for session in sessions:
        assert _timers_left(session) == (None, None, None, {}, {})
        assert session.hold_tasks == {1: "kept"}
    assert _timers_left(idle) == (None, None, None, {}, {})
    assert plugin._sessions == {}
    assert plugin._mirror_blobs == {}
    assert plugin._dock_links == {}
    assert plugin._test_logs == [
        {"level": "warning", "message": "Error closing deck: b reset failed"},
        {"level": "warning", "message": "Error closing deck: c close failed"},
        {"level": "info", "message": "Stream Deck plugin stopped"},
    ]


@pytest.mark.asyncio
async def test_a_lost_deck_is_torn_down_and_its_disconnect_published():
    plugin, state, _m, _d = _make_plugin_with_recorders({})
    calls = []
    session = _session_for(plugin)
    session.serial, session.model = "S1", "Stream Deck XL"
    session.deck = _ClosingDeck(calls, "s1", fail="close")
    _arm_timers(session, calls, "s1")
    session.hold_tasks = {3: "task-3", 4: "task-4"}
    session.press_times = {3: 1.0}
    session.dial_press_times = {0: 1.0}
    session.dial_turned = {0}
    session.feedback_subs = ["sub-1", "sub-2"]
    session.strip_image = object()
    session.strip_dirty = "all"
    session.overlay_active = True
    other = _session_for(plugin)
    other.serial = "S2"
    plugin._mirror_blobs = {("S1", "key_0"): (b"", "image/png"), ("S2", "key_0"): (b"", "image/png")}

    plugin.api.cancel_task = lambda task_id: calls.append(("cancel task", task_id))

    async def unsubscribe(sub_id):
        calls.append(("unsubscribe", sub_id))
        if sub_id == "sub-1":
            raise RuntimeError("already gone")

    async def emit(name, payload=None):
        calls.append(("emit", name, payload))

    plugin.api.state_unsubscribe = unsubscribe
    plugin.api.event_emit = emit
    state.subscribe(
        "plugin.streamdeck.S1.connected",
        lambda key, old, new, source: calls.append(("published", key, new)),
    )

    await plugin._handle_deck_lost(session)

    assert calls == [
        ("cancel task", "task-3"), ("cancel task", "task-4"),
        ("unsubscribe", "sub-1"), ("unsubscribe", "sub-2"),
        ("close", "s1"),
        ("published", "plugin.streamdeck.S1.connected", False),
        ("cancel", "s1 bump"), ("cancel", "s1 overlay"), ("cancel", "s1 strip"),
        ("cancel", "s1 flash 0"), ("cancel", "s1 flash 2"), ("cancel", "s1 macro"),
        ("emit", "disconnected", {"serial": "S1"}),
    ]
    assert _timers_left(session) == (None, None, None, {}, {})
    assert session.hold_tasks == {} and session.press_times == {}
    assert session.dial_press_times == {} and session.dial_turned == set()
    assert session.feedback_subs == []
    assert session.strip_image is None and session.strip_dirty is None
    assert session.overlay_active is False
    assert list(plugin._sessions.values()) == [other]
    assert list(plugin._mirror_blobs) == [("S2", "key_0")]
    assert state.get("plugin.streamdeck.deck_count") == 1
    assert plugin._test_logs[0] == {
        "level": "warning", "message": "Stream Deck disconnected (Stream Deck XL S/N: S1)",
    }


# ──── The deck lists the config declares ────


def test_the_virtual_models_offered_are_the_preset_table():
    models = [
        "Stream Deck Neo", "Stream Deck Mini", "Stream Deck MK.2",
        "Stream Deck XL", "Stream Deck +", "Stream Deck Pedal",
    ]
    assert StreamDeckPlugin.SURFACE_LAYOUT["virtual_models"] == models
    assert list(VIRTUAL_MODELS) == models


def test_deck_lists_that_are_not_lists_declare_no_deck():
    plugin, _state = _make_plugin({
        "virtual_decks": {"model": "Stream Deck XL", "serial": "A"},
        "network_decks": "192.0.2.1",
    })
    assert plugin._virtual_deck_entries() == []
    assert plugin._network_deck_entries() == []


def test_a_serial_after_an_unknown_model_is_still_free():
    plugin, _state = _make_plugin({"virtual_decks": [
        {"model": "bogus", "serial": "A"},
        {"model": "Stream Deck XL", "serial": "A"},
    ]})
    assert plugin._virtual_deck_entries() == [{"model": "Stream Deck XL", "serial": "A"}]


def test_network_deck_entries_carry_what_was_recorded():
    plugin, _state = _make_plugin({"network_decks": [
        {"host": " 192.0.2.30 ", "port": "5400", "serial": "DECK1", "mdns_sn": "DOCK1"},
        {"host": "192.0.2.30", "port": 5400, "serial": "OTHER"},   # the same address
        {"host": "192.0.2.31", "port": 0},                        # out of range
        {"host": "192.0.2.32", "serial": None, "mdns_sn": 0},
    ]})
    assert plugin._network_deck_entries() == [
        {"host": "192.0.2.30", "port": 5400, "key": "192.0.2.30:5400",
         "serial": "DECK1", "mdns_sn": "DOCK1"},
        {"host": "192.0.2.32", "port": 5343, "key": "192.0.2.32:5343",
         "serial": "", "mdns_sn": ""},
    ]
