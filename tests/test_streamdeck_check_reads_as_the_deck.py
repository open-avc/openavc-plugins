"""
Stream Deck: the settings check reads each setting as the deck does.

OpenAVC runs the plugin's settings check (``validate_config``) on every save
and refuses a save that adds a sentence. Each case below goes through the
check and through the code the deck runs on that setting: the watchdog's
network deck list, a key's and a dial's lookup, a press timing, what turning
a toggle off and a long press run, the touch strip's layout, a condition's
judgement, a dial's turn and a fader's touch, a deck's brightness and a page
a rule or a key goes to. The check
speaks exactly when the deck does not use the setting as written, and
neither side raises.

Two kinds of value are left to the deck on purpose, and each case here says
so: a number in a press timing, and a strip zone's position or width, which
the Stream Deck view writes from its number boxes.

No platform needed: these are the plugin's own readers.

Run from the openavc-plugins root:
pytest tests/test_streamdeck_check_reads_as_the_deck.py -v
"""

import math
import sys
from pathlib import Path

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from control_surfaces.streamdeck import context_actions  # noqa: E402
from control_surfaces.streamdeck.brightness import (  # noqa: E402
    DEFAULT_LEVEL, base_level, clamp_level, idle_dim_setting, rule_levels,
)
from control_surfaces.streamdeck.conditions import eval_condition  # noqa: E402
from control_surfaces.streamdeck.config_check import config_problems  # noqa: E402
from control_surfaces.streamdeck.declared_decks import network_deck_entries  # noqa: E402
from control_surfaces.streamdeck.dials import (  # noqa: E402
    dial_entry, fader_value, lay_out_zones, turned_value,
)
from control_surfaces.streamdeck.key_entries import (  # noqa: E402
    assignment_for, entries_on_page, press_actions,
)
from control_surfaces.streamdeck.key_press import HOLD, TOGGLE_OFF, runs, sends  # noqa: E402
from control_surfaces.streamdeck.pages import page_count, page_number  # noqa: E402
from control_surfaces.streamdeck.press_timing import written_ms  # noqa: E402
from control_surfaces.streamdeck.references import config_references  # noqa: E402
from control_surfaces.streamdeck.screens import strip_idle_mode  # noqa: E402
from control_surfaces.streamdeck.watch_keys import macro_keys  # noqa: E402

_INF = float("inf")
_NAN = float("nan")

# A field left out of an entry, rather than written as null.
_ABSENT = object()

# Every key and page number a lookup is asked for, past any deck's.
_KEYS = range(40)
_PAGES = range(10)


def _with(entry, field, value):
    """``entry`` with ``field`` set to ``value``, or left out for _ABSENT."""
    entry = dict(entry)
    if value is not _ABSENT:
        entry[field] = value
    return entry


def _starting(problems, *prefixes):
    return [p for p in problems if p.startswith(prefixes)]


def _ids(values):
    return [("absent" if v is _ABSENT else repr(v)) for v in values]


# ──── A network deck's port ────

_PORTS = [
    _ABSENT, 5343, "5343", " 5343 ", 1, 65535, 5343.7, True,
    0, -1, 65536, 70000, 10 ** 30, False,
    "x", "", "5343.0", "1e999", "nan", None, [5343], {}, _INF, -_INF, _NAN,
]


@pytest.mark.parametrize("port", _PORTS, ids=_ids(_PORTS))
def test_a_network_deck_is_reported_exactly_when_the_watchdog_skips_it(port):
    entry = _with({"host": "192.0.2.20"}, "port", port)
    added = network_deck_entries([entry])
    problems = config_problems({"network_decks": [entry]})
    assert (problems == []) == bool(added), problems


# ──── A key's and a dial's number, and a key's page ────

_SLOTS = [
    _ABSENT, 0, 3, 2.0, True, False,
    -1, 1.5, "1", "", None, [1], {}, _INF, -_INF, _NAN,
]


def _keys_showing(cfg, page=0):
    return [k for k in _KEYS if assignment_for(cfg, page, k) is not None]


@pytest.mark.parametrize("index", _SLOTS, ids=_ids(_SLOTS))
@pytest.mark.parametrize("listed", ["buttons", "global_buttons"])
def test_a_key_number_is_reported_exactly_when_no_key_shows_the_entry(listed, index):
    cfg = {listed: [_with({"page": 0}, "index", index)]}
    shown = _keys_showing(cfg)
    problems = _starting(config_problems(cfg), f"{listed}[0]: index", f"{listed}[0] has no index")
    assert (problems == []) == bool(shown), problems


@pytest.mark.parametrize("index", _SLOTS, ids=_ids(_SLOTS))
def test_a_dial_number_is_reported_exactly_when_no_dial_runs_the_entry(index):
    cfg = {"dials": [_with({}, "index", index)]}
    found = [i for i in _KEYS if dial_entry(cfg, i) is not None]
    problems = _starting(config_problems(cfg), "dials[0]: index", "dials[0] has no index")
    assert (problems == []) == bool(found), problems


@pytest.mark.parametrize("page", _SLOTS, ids=_ids(_SLOTS))
def test_a_key_page_is_reported_exactly_when_no_page_shows_the_key(page):
    cfg = {"buttons": [_with({"index": 0}, "page", page)]}
    pages = [p for p in _PAGES if _keys_showing(cfg, p)]
    assert pages == [p for p in _PAGES if entries_on_page(cfg, p)]
    assert page_count(cfg) == (pages[0] + 1 if pages else 1)
    problems = _starting(config_problems(cfg), "buttons[0]: page")
    assert (problems == []) == bool(pages), problems


@pytest.mark.parametrize("index", _SLOTS, ids=_ids(_SLOTS))
def test_a_macro_is_placed_on_a_key_exactly_when_a_key_shows_the_entry(index):
    """Before a macro is deleted OpenAVC lists where it runs, and while it
    runs the deck marks the key: a key the deck shows, and no other."""
    press = {"action": "macro", "macro": "Lights"}
    cfg = {"buttons": [_with({"page": 0, "bindings": {"press": press}}, "index", index)]}
    shown = _keys_showing(cfg)
    assert bool(config_references(cfg)) == bool(shown)
    assert macro_keys(cfg) == ({"Lights": {(0, shown[0])}} if shown else {})


@pytest.mark.parametrize("page", _SLOTS, ids=_ids(_SLOTS))
def test_a_macro_marks_a_key_on_the_page_that_shows_it(page):
    press = {"action": "macro", "macro": "Lights"}
    cfg = {"buttons": [_with({"index": 0, "bindings": {"press": press}}, "page", page)]}
    pages = [p for p in _PAGES if _keys_showing(cfg, p)]
    assert macro_keys(cfg) == ({"Lights": {(pages[0], 0)}} if pages else {})


# ──── A press timing ────

_TIMINGS = [
    _ABSENT, None, 200, 2.5, 10 ** 30, "300", " 300 ", "0x10", "1e3",
    0, -5, _INF, _NAN,
    "0", "-5", "abc", "", "nan", "inf", True, [1], {},
]


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@pytest.mark.parametrize("value", _TIMINGS, ids=_ids(_TIMINGS))
@pytest.mark.parametrize("field", ["hold_repeat_ms", "hold_threshold_ms"])
def test_a_press_timing_is_reported_exactly_when_the_deck_takes_the_default_for_text(field, value):
    """A number the deck cannot use is left to it: the view's number box
    writes one on every keystroke."""
    press = _with({"action": "macro", "macro": "Up"}, field, value)
    cfg = {"buttons": [{"index": 0, "bindings": {"press": [press]}}]}
    used = value is _ABSENT or value is None or written_ms(value) is not None
    problems = _starting(config_problems(cfg), f"buttons[0].bindings.press[0].{field}")
    assert (problems == []) == (used or _is_number(value)), problems


@pytest.mark.parametrize("value", _TIMINGS, ids=_ids(_TIMINGS))
def test_a_dial_push_threshold_is_reported_exactly_when_the_deck_takes_the_default_for_text(value):
    cfg = {"dials": [_with({"index": 0}, "hold_threshold_ms", value)]}
    used = value is _ABSENT or value is None or written_ms(value) is not None
    problems = _starting(config_problems(cfg), "dials[0].hold_threshold_ms")
    assert (problems == []) == (used or _is_number(value)), problems


# ──── What turning a toggle off and a long press run ────

_HELD_VALUES = [
    _ABSENT, {"action": "macro", "macro": "Off"}, {"action": ""}, {"note": "x"},
    {}, None, "macro", [], [{"action": "macro", "macro": "Off"}], 0, True,
]

# Each key style that runs one, the field it is written in and what sends it.
_HELD_STYLES = {
    "toggle": ("off_action", TOGGLE_OFF, {"toggle_key": "var.on", "toggle_value": True}),
    "tap_hold": ("hold_action", HOLD, {}),
}


def _held_key(mode, field, value, at):
    """A key whose press has two actions, ``field`` written on the one at
    ``at``."""
    extra = _HELD_STYLES[mode][2]
    first = {"action": "macro", "macro": "On", "mode": mode, **extra}
    second = {"action": "macro", "macro": "Also"}
    actions = [first, second]
    actions[at] = _with(actions[at], field, value)
    return {"press": actions}


def _falls_back(bindings, interaction):
    """True when the deck sends ``interaction`` and runs the press for it,
    from a written action it does not run."""
    return sends(bindings, interaction) and runs(bindings, interaction) == press_actions(bindings)


@pytest.mark.parametrize("value", _HELD_VALUES, ids=_ids(_HELD_VALUES))
@pytest.mark.parametrize("at", [0, 1])
@pytest.mark.parametrize("mode", sorted(_HELD_STYLES))
def test_an_off_or_long_press_action_is_reported_exactly_when_the_deck_runs_the_press_for_it(
    mode, at, value,
):
    field, interaction, _extra = _HELD_STYLES[mode]
    bindings = _held_key(mode, field, value, at)
    written = value is not _ABSENT
    cfg = {"buttons": [{"index": 0, "bindings": bindings}]}
    path = f"buttons[0].bindings.press[{at}].{field}"
    fallback = [p for p in _starting(config_problems(cfg), path) if p.endswith("press instead.")]
    assert bool(fallback) == (written and _falls_back(bindings, interaction)), fallback


def test_an_off_action_the_deck_never_sends_gets_no_sentence_about_what_it_runs():
    bindings = {"press": [{"action": "macro", "macro": "On", "off_action": {}}]}
    assert not sends(bindings, TOGGLE_OFF)
    assert config_problems({"buttons": [{"index": 0, "bindings": bindings}]}) == []


def test_an_off_action_written_after_the_first_action_is_checked_where_the_deck_reads_it():
    bindings = _held_key("toggle", "off_action", {"action": "x"}, 1)
    assert runs(bindings, TOGGLE_OFF) == [{"action": "x"}]
    assert config_problems({"buttons": [{"index": 0, "bindings": bindings}]}) == [
        'buttons[0].bindings.press[1].off_action: action "x" is not one a deck runs '
        "(macro, device.command, state.set, navigate), so it does nothing.",
    ]


# ──── The touch strip ────

_STRIP_VALUES = [_ABSENT, None, {}, {"idle": "blank"}, "clock", [], 5, True]


def _strip(cfg):
    return lay_out_zones(cfg, lambda: 4, 800), strip_idle_mode(cfg)


@pytest.mark.parametrize("value", _STRIP_VALUES, ids=_ids(_STRIP_VALUES))
@pytest.mark.parametrize("dials", [[], [{"index": 0, "label": "Volume"}]], ids=["no dials", "a dial"])
def test_a_touchscreen_that_is_not_an_object_is_reported_and_the_strip_ignores_it(dials, value):
    cfg = _with({"dials": dials}, "touchscreen", value)
    ignored = value is not _ABSENT and value is not None and not isinstance(value, dict)
    if ignored:
        assert _strip(cfg) == _strip({"dials": dials})
    problems = _starting(config_problems(cfg), "touchscreen is not")
    assert problems == (["touchscreen is not an object, so it is ignored."] if ignored else [])


# ──── A condition's operator ────

_OPERATORS = [
    _ABSENT, "eq", "==", "gte", "truthy", "not_equals",
    "EQ", "bogus", ["eq"], None, "", "  ", 5, {},
]

# Each place an operator can sit: a condition with its own key, one with no
# key, and a block of conditions with no key of its own and with one.
_CONDITION_SHAPES = {
    "its own key": {"key": "var.x", "value": 1},
    "no key": {"value": 1},
    "a group and no key": {"all": [{"key": "var.y", "value": 1}]},
    "a group and a key": {"key": "var.x", "value": 1, "any": [{"key": "var.y", "value": 1}]},
}


async def _deck_ignores_its_operator(cond):
    """True when judging ``cond`` reads an operator the deck does not know."""
    logs = []

    async def state_get(key):
        return 1

    await eval_condition(cond, state_get, lambda message, level="info": logs.append(message))
    return any("unknown condition operator" in message for message in logs)


@pytest.mark.asyncio
@pytest.mark.parametrize("operator", _OPERATORS, ids=_ids(_OPERATORS))
@pytest.mark.parametrize("shape", sorted(_CONDITION_SHAPES))
async def test_an_operator_is_reported_exactly_when_the_deck_reads_one_it_does_not_know(
    shape, operator,
):
    cond = _with(_CONDITION_SHAPES[shape], "operator", operator)
    ignored = await _deck_ignores_its_operator(cond)
    problems = _starting(
        config_problems({"auto_page": [{"when": cond, "page": 1}]}), "auto_page[0].when: operator",
    )
    assert bool(problems) == ignored, problems


# ──── An adjust's step and bounds ────

_ADJUST_NUMBERS = [
    _ABSENT, 2, "2", 0.5, -5, 7, 10 ** 30,
    "nan", "inf", "-inf", "1e999", _NAN, _INF, -_INF, "x", "", None, [5], {},
]

# Where a turn of 3 detents starts, by the field: far enough out that the
# bound being read is the one the turn stops at.
_TURN_FROM = {"step": 5, "min": -10 ** 40, "max": 10 ** 40}


@pytest.mark.parametrize("value", _ADJUST_NUMBERS, ids=_ids(_ADJUST_NUMBERS))
@pytest.mark.parametrize("field", ["step", "min", "max"])
def test_an_adjust_number_is_reported_exactly_when_a_turn_ignores_it(field, value):
    adjust = _with({"key": "var.level"}, field, value)
    turned = turned_value(adjust, _TURN_FROM[field], 3)
    ignored = turned == turned_value({"key": "var.level"}, _TURN_FROM[field], 3)
    cfg = {"dials": [{"index": 0, "adjust": adjust}]}
    problems = _starting(config_problems(cfg), f"dials[0].adjust.{field}")
    assert bool(problems) == (ignored and value is not _ABSENT and value is not None), problems


@pytest.mark.parametrize("value", _ADJUST_NUMBERS, ids=_ids(_ADJUST_NUMBERS))
@pytest.mark.parametrize("field", ["step", "min", "max"])
def test_a_fader_touch_never_raises_on_its_numbers(field, value):
    drag = _with({"key": "var.level", "fader": True, "min": 0, "max": 100}, field, value)
    written = fader_value(drag, {"x": 0, "w": 100}, 50)
    assert written is None or math.isfinite(written)


# ──── Brightness levels ────

_LEVELS = [
    _ABSENT, 50, "50", " 50 ", 0, 150, -5, 2.5, True, 10 ** 30,
    "nan", "inf", "-inf", "1e999", _NAN, _INF, -_INF, "x", "", None, [5], {},
]


def _clamps(level):
    """A level the deck sets, clamped; never raises for one a reader gives."""
    return clamp_level(level)


@pytest.mark.parametrize("level", _LEVELS, ids=_ids(_LEVELS))
def test_a_brightness_rule_is_reported_exactly_when_the_deck_skips_it(level):
    rule = _with({"when": {"key": "var.x"}}, "level", level)
    used = list(rule_levels([rule]))
    for _when, value in used:
        _clamps(value)
    problems = _starting(config_problems({"auto_brightness": [rule]}), "auto_brightness[0]")
    assert (problems == []) == bool(used), problems


@pytest.mark.parametrize("level", _LEVELS, ids=_ids(_LEVELS))
def test_an_idle_dim_level_is_reported_exactly_when_the_deck_never_dims(level):
    idle_dim = _with({"after_seconds": 10}, "level", level)
    setting = idle_dim_setting(idle_dim)
    if setting is not None:
        _clamps(setting[1])
    problems = config_problems({"idle_dim": idle_dim})
    named = _starting(problems, "idle_dim.level", "idle_dim has no level")
    assert problems == named, problems
    assert (problems == []) == (setting is not None), problems


@pytest.mark.parametrize("level", _LEVELS, ids=_ids(_LEVELS))
def test_a_plugin_wide_level_is_reported_exactly_when_the_deck_uses_70(level):
    cfg = _with({}, "brightness", level)
    base = base_level(cfg, "SN1")
    unset = level is _ABSENT or level is None
    problems = config_problems(cfg)
    assert (problems == []) == (unset or base != DEFAULT_LEVEL), problems


@pytest.mark.parametrize("level", _LEVELS, ids=_ids(_LEVELS))
def test_a_decks_own_level_is_reported_exactly_when_the_deck_uses_the_plugin_wide_one(level):
    cfg = {"brightness": 30, "deck_settings": {"SN1": _with({}, "brightness", level)}}
    base = base_level(cfg, "SN1")
    unset = level is _ABSENT or level is None
    problems = config_problems(cfg)
    assert (problems == []) == (unset or base != 30), problems


@pytest.mark.parametrize("level", _LEVELS, ids=_ids(_LEVELS))
def test_a_set_brightness_request_never_raises(level):
    args = context_actions._brightness_args(_with({}, "level", level))
    assert args is None or 0 <= args[0] <= 100


# ──── A page a rule or a key goes to ────

_PAGE_TARGETS = [
    0, 2, 2.7, True, "2", " 2 ", "__next_page__", "__prev_page__",
    "home", "", None, [1], _INF, -_INF, _NAN, "1e999",
]


@pytest.mark.parametrize("page", _PAGE_TARGETS, ids=_ids(_PAGE_TARGETS))
def test_an_auto_page_rule_is_reported_exactly_when_it_names_no_page(page):
    rule = {"when": {"key": "var.x"}, "page": page}
    goes = page is not None and page_number(page) is not None
    problems = config_problems({"auto_page": [rule]})
    assert (problems == []) == goes, problems


@pytest.mark.parametrize("page", _PAGE_TARGETS, ids=_ids(_PAGE_TARGETS))
def test_a_navigate_key_is_reported_exactly_when_it_goes_nowhere(page):
    """A navigate with no page yet is left to the deck: the view writes one
    as soon as the action is picked."""
    press = {"action": "navigate", "page": page}
    goes = page in ("__next_page__", "__prev_page__") or page_number(page) is not None
    unfinished = page in (None, "")
    problems = config_problems({"buttons": [{"index": 0, "bindings": {"press": press}}]})
    assert (problems == []) == (goes or unfinished), problems
