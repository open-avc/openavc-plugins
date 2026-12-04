"""A deck key reads a value the way the same key on a touch panel does.

The Programmer edits a deck key with the touch panel's own binding editor, so
a key's look, its toggle and its live value are written in the panel's words
and have to be read by the panel's rules: the platform's comparison (the
deck's copy in ``control_surfaces/streamdeck/conditions.py``) and the panel's
rule for a device that is away (the deck's copy in
``control_surfaces/streamdeck/reading_offline.py``). Each reader is run here
over the platform's own cases (``tests/fixtures/condition_parity_cases.json``
in the platform checkout beside this one) and over pools of values against the
platform's own functions:

- the state a key's named states pick: the platform's ``match_key`` (the
  exact name, then one apart from case, then one the reading equals as a
  boolean or number); a reading that has not arrived picks none and draws the
  default state, and a state written empty keeps the key's own look;
- the two-state form: active when the reading equals ``condition.equals``
  (the rule's ``eq``), never without one;
- a toggle: on when its key reads its ``toggle_value``, as the server's own
  account of a panel's toggle press decides (``press_rule.resolve_press``),
  and never while the device behind the key is away;
- a live value: spelled as the platform spells one for the panel
  (``value_words``: ``true``, ``1``), and ``--`` before the device reports;
- a device that is away: the platform's ``reading_offline`` with no press
  that wakes it, over every presence word and every shape of key;
- a meter: drawn only for a reading the platform's number rule reads as a
  number (``monitors.as_number``, finite);
- a live value's shown decimals: the count read as the panel's
  ``boundedNumber`` reads ``display_decimals`` and the value written as its
  label's ``printedValue`` writes it, both run under node.

They need an OpenAVC checkout (found the way ``_platform_root.py`` describes)
and skip without one; CI runs them on a fresh clone of the platform.
"""

import asyncio
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402

PLATFORM_ROOT = add_platform_to_path()

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from openavc.core import condition_eval
    from openavc.core.monitors import as_number
    from openavc.core.press_rule import resolve_press
    from openavc.drivers.spec import CHILD_RESERVED_PROPS, PLATFORM_DEVICE_KEYS
    from openavc.ui import reading_offline as platform_offline
except ModuleNotFoundError:
    pytest.skip("openavc repo not available as sibling directory", allow_module_level=True)

from control_surfaces.streamdeck import conditions as deck_conditions  # noqa: E402
from control_surfaces.streamdeck import decimals  # noqa: E402
from control_surfaces.streamdeck import looks  # noqa: E402
from control_surfaces.streamdeck import reading_offline as deck_offline  # noqa: E402
from control_surfaces.streamdeck import watch_keys  # noqa: E402


def _platform_corpus(name):
    corpus = PLATFORM_ROOT / "tests" / "fixtures" / name
    return json.loads(corpus.read_text(encoding="utf-8"))


_CORPUS = _platform_corpus("condition_parity_cases.json")


def _equality_pairs():
    """Each (reading, authored value) the corpus's equality cases hold, once."""
    seen = {}
    for case in _CORPUS["cases"]:
        if condition_eval.canonical_operator(case["op"]) in ("eq", "ne"):
            seen.setdefault(json.dumps([case["actual"], case["target"]]),
                            (case["name"], case["actual"], case["target"]))
    return list(seen.values())


_PAIRS = _equality_pairs()

#: Readings a key can draw from, past the corpus: a whole number written with
#: a point (which JSON cannot carry to the panel, and Python spells "1.0"),
#: the words for true and false in other cases, numbers as text in every
#: spelling, a blank and a nothing.
_READINGS = [
    None, True, False, 0, 1, 2, -1, 0.5, 1.0, 1.5, 2.0, 1e16, -0.0, 0.00001, 1e-7, 2.5e-8,
    1e21, 1.23e22, float("nan"), float("inf"),
    "", " ", "0", "1", "2", "1.0", "1.50", " 5 ", "5", "on", "ON", "On", " on ",
    "off", "Off", "yes", "No", "true", "True", "FALSE", "enabled", "Disabled",
    "standby", "abc", "null", "None",
]

#: The names an author gives a key's states (an object's keys: always text).
_STATE_NAMES = [
    "on", "ON", "On", "off", "true", "True", "false", "1", "1.0", "0", "2", "",
    "yes", "enabled", "standby", "null", "None", "5",
]

_OWN = ("Own", "mic", "#101010", "#e0e0e0")


def _state_color(name):
    """A color that says which state drew: one per state name."""
    return "#" + format(_STATE_NAMES.index(name) + 1, "06x") if name in _STATE_NAMES else "#fedcba"


def _states_feedback(names, **extra):
    return {"key": "var.k", "states": {name: {"bg_color": _state_color(name)} for name in names},
            **extra}


def _picked(feedback, reading):
    """The state a key's look picks for ``reading``, by the color it drew, or
    None when it drew its own."""
    drawn = looks.styled(feedback, reading, _OWN)[2]
    if drawn == _OWN[2]:
        return None
    return next(name for name in feedback["states"] if _state_color(name) == drawn)


# ──── the state a key's named states pick ────


@pytest.mark.parametrize("case", _CORPUS["keys"], ids=lambda c: c["name"])
def test_a_deck_picks_the_key_the_platform_picks(case):
    assert deck_conditions.match_key(case["keys"], case["reading"]) == case["expected"]


@pytest.mark.parametrize("case", _CORPUS["keys"], ids=lambda c: c["name"])
def test_a_key_s_look_picks_the_state_the_platform_picks(case):
    """The state the platform picks; where it picks none, the blank state
    when there is one (no default is written here)."""
    blank = "" if "" in case["keys"] else None
    expected = blank if case["expected"] is None else case["expected"]
    assert _picked(_states_feedback(case["keys"]), case["reading"]) == expected


def test_a_deck_picks_every_key_the_platform_picks():
    """Past the corpus: each pair of state names against every reading."""
    apart = [
        (first, second, reading)
        for first in _STATE_NAMES
        for second in _STATE_NAMES
        for reading in _READINGS
        if deck_conditions.match_key([first, second], reading)
        != condition_eval.match_key([first, second], reading)
    ]
    assert apart == []


def test_a_deck_spells_a_value_as_the_platform_does():
    apart = [
        value for value in _READINGS
        if value is not None and deck_conditions.value_words(value) != condition_eval.value_words(value)
    ]
    assert apart == []


@pytest.mark.parametrize("name, actual, target", _PAIRS, ids=[p[0] for p in _PAIRS])
def test_a_state_named_for_a_value_lights_as_the_platform_matches(name, actual, target):
    state = condition_eval.value_words(target) if target is not None else "null"
    expected = condition_eval.match_key([state], actual) is not None
    assert (_picked(_states_feedback([state]), actual) is not None) is expected


def test_a_boolean_reading_picks_the_state_its_words_name():
    feedback = _states_feedback(["on", "off"])
    assert [_picked(feedback, value) for value in (True, False)] == ["on", "off"]
    assert _picked(_states_feedback(["True", "true"]), True) == "true"


def test_a_whole_number_with_a_point_picks_the_state_spelled_without_one():
    assert _picked(_states_feedback(["1", "1.0"]), 1.0) == "1"


def test_a_state_named_in_another_case_lights():
    assert _picked(_states_feedback(["on", "off"]), "ON") == "on"


def test_a_reading_that_has_not_arrived_draws_the_default_state_not_the_blank_one():
    feedback = _states_feedback(["", "on", "off"], default_state="off")
    assert _picked(feedback, None) == "off"


def test_a_reading_that_has_not_arrived_draws_the_blank_state_with_no_default():
    assert _picked(_states_feedback(["", "on"]), None) == ""


def test_a_state_written_empty_keeps_the_key_s_own_look():
    feedback = {"key": "var.k", "states": {"on": {}, "off": {"bg_color": "#ff0000"}},
                "default_state": "off"}
    assert looks.styled(feedback, "on", _OWN) == _OWN


def test_a_state_with_no_entry_draws_the_default():
    feedback = {"key": "var.k", "states": {"on": None, "off": {"bg_color": "#ff0000"}},
                "default_state": "off"}
    assert looks.styled(feedback, "on", _OWN)[2] == "#ff0000"


# ──── the two-state form ────


def _two_state(equals=None, **extra):
    feedback = {"key": "var.k", "style_active": {"bg_color": "#00aa00"},
                "style_inactive": {"bg_color": "#aa0000"}, **extra}
    if equals is not None:
        feedback["condition"] = {"equals": equals}
    return feedback


def _active(feedback, reading):
    return looks.styled(feedback, reading, _OWN)[2] == "#00aa00"


@pytest.mark.parametrize("name, actual, target", _PAIRS, ids=[p[0] for p in _PAIRS])
def test_the_two_state_form_is_active_as_the_platform_matches(name, actual, target):
    feedback = _two_state(condition={"equals": target})
    assert _active(feedback, actual) is condition_eval.same_value(actual, target)


def test_the_two_state_form_matches_every_reading_as_the_platform_does():
    apart = [
        (reading, equals)
        for reading in _READINGS
        for equals in [*_READINGS[1:], *_STATE_NAMES]
        if _active(_two_state(equals), reading) is not condition_eval.same_value(reading, equals)
    ]
    assert apart == []


def test_the_on_off_preset_lights_for_a_device_that_reports_on():
    """The Programmer's On / Off preset writes ``equals: true``."""
    assert [_active(_two_state(True), value) for value in ("on", "ON", 1, "off", None)] == [
        True, True, True, False, False]


def test_the_two_state_form_is_never_active_without_a_value_to_match():
    assert [_active(_two_state(), value) for value in (True, 1, "on", "x")] == [False] * 4


def test_the_two_state_form_s_words_follow_its_side():
    feedback = _two_state(True, label_active="ON", label_inactive="OFF")
    assert [looks.styled(feedback, value, _OWN)[0] for value in ("on", "off")] == ["ON", "OFF"]


# ──── a toggle ────

_MISSING = object()

#: What a toggle is written to mean on, and what its key can read.
_TOGGLE_VALUES = ["on", "ON", True, False, 1, 0, "1", "true", "", None, "null", 1.0, _MISSING]
_TOGGLE_READINGS = ["on", "On", "off", True, False, 1, 0, 1.0, "1", "1.0", "true", "True", "",
                    None, "null", _MISSING]


def _toggle(value):
    press = {"action": "macro", "macro": "m1", "mode": "toggle", "toggle_key": "var.t"}
    if value is not _MISSING:
        press["toggle_value"] = value
    return press


class _State:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def _server_says_on(press, state):
    """The server's account of a panel toggle's press: ``toggle_off`` while it reads on."""
    element = SimpleNamespace(type="button", bindings={"do": {"press": [press]}})
    event, _why = resolve_press(element, _State(state))
    return event == "toggle_off"


def test_a_toggle_reads_on_as_a_panel_toggle_does():
    apart = []
    for value in _TOGGLE_VALUES:
        for reading in _TOGGLE_READINGS:
            press = _toggle(value)
            state = {} if reading is _MISSING else {"var.t": reading}
            mine = looks.toggle_lit(press, state.get("var.t"), offline=False)
            if mine is not _server_says_on(press, state):
                apart.append((value, reading))
    assert apart == []


def test_a_toggle_corpus_reaches_both_verdicts():
    lit = [looks.toggle_lit(_toggle(v), r, offline=False)
           for v in _TOGGLE_VALUES for r in _TOGGLE_READINGS if r is not _MISSING]
    assert lit.count(True) >= 10 and lit.count(False) >= 10


def test_a_toggle_whose_device_is_away_is_off():
    assert looks.toggle_lit(_toggle(True), True, offline=True) is False
    assert looks.toggle_lit(_toggle(True), True, offline=False) is True


def test_a_toggle_with_no_value_that_means_on_is_never_on():
    assert [looks.toggle_lit(_toggle(_MISSING), r, offline=False) for r in (True, 1, "on")] == [
        False] * 3


# ──── a live value ────


def test_a_live_value_is_spelled_as_the_platform_spells_it():
    apart = [
        value for value in _READINGS
        if value is not None and looks.value_line(value, "") != condition_eval.value_words(value)
    ]
    assert apart == []


def test_a_reading_that_has_not_arrived_draws_a_placeholder_with_its_unit():
    assert [looks.value_line(None, unit) for unit in ("", None, "dB", "%")] == [
        "--", "--", "-- dB", "--%"]


def test_a_boolean_and_a_whole_number_read_as_the_panel_prints_them():
    assert [looks.value_line(v, "") for v in (True, False, 1.0, 1.5)] == ["true", "false", "1", "1.5"]


# ──── a device that is away ────

#: The keys a reading can come from: one no device reports, a device's
#: reading, a child's reading, a platform key of each (which reports on the
#: device rather than from it), and keys of other shapes.
_AWAY_KEYS = [
    "var.t", "device.amp.mute", "device.amp.zone.1.mute", "device.amp.connected",
    "device.amp.presence", "device.amp.zone.1.online", "device.amp.zone.1.label",
    "device.amp", "device..mute", "device.amp.a.b.c.d", "plugin.x.device", "system.uptime",
    "", None, 5,
]
#: What the device's presence word can read: no word yet, each word, and a
#: value that is no word.
_PRESENCE = [_MISSING, "online", "offline", "asleep", "paused", "restarting", "connecting",
             "disabled", "waiting_for_driver", "in_trouble", 1, None, ""]


def _deck_away(key, state):
    async def state_get(name):
        return state.get(name)

    return asyncio.run(deck_offline.reading_offline(key, state_get))


def _presence_state(key, word):
    state = {}
    device = platform_offline.reporting_device(key)
    if word is not _MISSING:
        state[f"device.{device or 'amp'}.presence"] = word
    return state


def test_a_deck_reads_a_device_as_away_as_the_panel_does():
    apart = [
        (key, word)
        for key in _AWAY_KEYS
        for word in _PRESENCE
        if _deck_away(key, _presence_state(key, word))
        is not platform_offline.reading_offline(key, _State(_presence_state(key, word)), ())
    ]
    assert apart == []


def test_a_deck_reads_away_and_not_away_both():
    verdicts = {_deck_away("device.amp.mute", _presence_state("device.amp.mute", w)) for w in _PRESENCE}
    assert verdicts == {True, False}


def test_a_deck_knows_the_platform_s_own_device_keys():
    assert deck_offline.PLATFORM_DEVICE_KEYS == PLATFORM_DEVICE_KEYS
    assert set(deck_offline.CHILD_RESERVED_PROPS) == set(CHILD_RESERVED_PROPS)


def test_a_deck_reads_the_device_a_key_reports_from_as_the_panel_does():
    assert [deck_offline.reporting_device(k) for k in _AWAY_KEYS] == [
        platform_offline.reporting_device(k) for k in _AWAY_KEYS]


def test_a_key_redraws_when_the_device_behind_what_it_draws_comes_and_goes():
    button = {"index": 0, "value_source": "device.amp.level", "label_source": "var.name",
              "bindings": {"feedback": {"key": "device.tv.power"},
                           "press": [{"mode": "toggle", "toggle_key": "device.proj.power"}]}}
    keys = watch_keys.button_keys(button)
    for presence in ("device.amp.presence", "device.tv.presence", "device.proj.presence"):
        assert presence in keys
    assert "device.var.presence" not in keys and not any(k.startswith("var.") and k != "var.name"
                                                         for k in keys)


def test_a_zone_and_an_info_item_redraw_when_their_device_comes_and_goes():
    zone = {"index": 0, "value_source": "device.amp.level", "feedback": {"key": "device.tv.power"}}
    assert watch_keys.zone_watches_key(zone, "device.amp.presence")
    assert watch_keys.zone_watches_key(zone, "device.tv.presence")
    assert not watch_keys.zone_watches_key(zone, "device.proj.presence")
    watch = watch_keys.deck_watch({"touchscreen": {"zones": [zone]},
                                   "info_strip": {"mode": "value", "value_source": "device.dsp.temp"}})
    assert {"device.amp.presence", "device.tv.presence"} <= watch.touch_strip
    assert "device.dsp.presence" in watch.info_strip


def test_a_key_away_from_its_device_draws_its_own_look():
    feedback = _states_feedback(["on", "off"], default_state="off")
    assert looks.styled(feedback, "on", _OWN, offline=True) == _OWN
    assert looks.styled(_two_state(True), "on", _OWN, offline=True) == _OWN


# ──── a meter ────

#: Every kind of value a reading can arrive as, spelled every way the
#: platform's number rule has to decide (its monitors and a panel's meter).
_METER_READINGS = [
    0, 1, -1, 40, 0.5, -0.04, 1e21, -1e-9, 1.0, float("inf"), float("nan"),
    "55", " 7 ", "\t7\n", ".5", "5.", "1e3", "1E-3", "-20", "+3", "-.5", "007",
    "", " ", "abc", "0x10", "inf", "Infinity", "-Infinity", "nan", "NaN", "1,000", "1_000",
    "5 dB", "1e", "e3", ".", "+", "--5", "1.2.3",
    True, False, None, [], {}, [5], {"v": 5},
]


def _panel_reads_a_number(value):
    """What a panel's meter takes for a number: the platform's monitors'
    rule, and a finite one."""
    number = as_number(value)
    return number is not None and math.isfinite(number)


def test_a_key_meter_draws_only_for_a_reading_the_platform_reads_as_a_number():
    apart = [
        value for value in _METER_READINGS
        if (looks.meter_fill({}, value) is not None) is not _panel_reads_a_number(value)
    ]
    assert apart == []


def test_a_meter_draws_nothing_for_a_boolean_or_a_number_that_is_not_finite():
    assert [looks.meter_fill({}, value) for value in (True, "nan", "inf", "1_000")] == [None] * 4


# ──── a live value's shown decimals ────

_ABSENT = "<absent>"
#: Decimal counts as a config may hold them: none, the schema's range and past
#: it at both ends, a fraction (rounded as JavaScript rounds), text in every
#: form JavaScript's Number() reads (a blank is 0) and some it does not, and a
#: boolean (Number() reads true as 1).
_DECIMALS = [
    _ABSENT, None, 0, 1, 2, 3, 6, 20, 21, 25, -1, -3, 0.4, 0.5, 1.5, 2.5, -0.5, 19.5, 20.4,
    "", " ", "2", " 3 ", "+1", "1.", ".5", "2e0", "0x2", "0o3", "0b1", "-0x2", "abc", "1_0",
    "Infinity", "-Infinity", "nan", "1e999", True, False,
]
#: Values a live value can hold: numbers that round on a tie either way,
#: float32 readings, negatives that round to zero, large and tiny ones, and
#: values that are no number (printed as their words).
_PRINTED = [
    0, 1, -1, 0.5, 1.5, 2.5, -0.5, -2.5, 0.125, 0.375, 1.005, 2.675, 0.06000000238418579,
    -0.001, -0.0, 123.456, 1e20, 1e-7, 5e-324, 99.995, -99.995, 1e15 + 0.5, 42,
    "0.123", "abc", "", True, False,
]
_DECIMAL_COUNTS = [None, 0, 1, 2, 3, 6, 20]

_PANEL_DECIMALS_SCRIPT = """
const { boundedNumber } = await import(process.argv[1]);
const { printedValue } = await import(process.argv[2]);
const { readFileSync } = await import('node:fs');
const corpus = JSON.parse(readFileSync(0, 'utf8'));
const bounded = corpus.decimals.map((raw) =>
    boundedNumber('UIElement', 'display_decimals', raw === '<absent>' ? undefined : raw));
const printed = corpus.values.map((value) => corpus.counts.map((count) => printedValue(value, count)));
console.log(JSON.stringify({ bounded, printed }));
"""


@pytest.fixture(scope="module")
def panel_decimals():
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    modules = PLATFORM_ROOT / "openavc" / "web" / "panel" / "modules"
    corpus = json.dumps({"decimals": _DECIMALS, "values": _PRINTED, "counts": _DECIMAL_COUNTS})
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", _PANEL_DECIMALS_SCRIPT,
         (modules / "project_values.js").as_uri(), (modules / "label.js").as_uri()],
        input=corpus, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_deck_reads_shown_decimals_as_the_panel_does(panel_decimals):
    deck = [decimals.display_decimals(None if raw == _ABSENT else raw) for raw in _DECIMALS]
    assert deck == panel_decimals["bounded"], list(zip(_DECIMALS, deck, panel_decimals["bounded"]))


def test_a_deck_prints_a_value_with_its_decimals_as_the_panel_does(panel_decimals):
    apart = [
        (value, count, mine, theirs)
        for value, row in zip(_PRINTED, panel_decimals["printed"], strict=True)
        for count, theirs in zip(_DECIMAL_COUNTS, row, strict=True)
        if (mine := decimals.printed_value(value, count)) != theirs
    ]
    assert apart == []


def test_a_float32_reading_is_rounded_to_its_shown_decimals():
    assert looks.value_line(0.06000000238418579, "A", 2) == "0.06 A"
    assert looks.value_line(1.5, "", 0) == "2"
    assert looks.value_line("2.10", "", 1) == "2.10"
    assert looks.value_line(None, "dB", 1) == "-- dB"
