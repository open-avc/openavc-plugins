"""A deck key's press runs what the same button's press runs on a touch panel.

The Programmer edits a deck key with the touch panel's own button editor, so a
key's press list, its mode, its Off action and its Long Press action are
written in the panel's words and have to run by the panel's rules. On a panel
two parts of OpenAVC decide a press: the panel decides what it sends
(``core/press_rule.py`` is the server's copy: ``press_mode``,
``resolve_press``, ``panel_sends``) and the server runs what arrives
(``core/ui_events.py``: ``action_slots``, through ``slot_run_by``). The deck
does both itself (``control_surfaces/streamdeck/key_press.py``).

Each key in ``tests/fixtures/deck_press_cases.json`` is pressed every way a
person can (a press, a press while its toggle is on, a long press, a press
held through one repeat), through the plugin's own key handler, and what it
runs is held to what OpenAVC runs for the same button. The macros that light
the key while they run (``watch_keys.macro_keys``) are held to the panel's
busy mark: the macros its press, its Off action and its Long Press action
run, each only when its mode sends it, each named as text.

Where a deck reads a key its own way, the button handed to OpenAVC is the key
as the deck reads it, and each such reading is named once here
(``_as_the_deck_reads_it``, ``_DECK_RUNS_THE_PRESS_INSTEAD``): the mode is the
first action object's, so an entry before it that is not one is not read; a
mode no key has is a tap, as the deck's config check says; and an Off or Long
Press action that is not an action with something in it runs the press.

They need an OpenAVC checkout (found the way ``_platform_root.py`` describes)
and skip without one; CI runs them on a fresh clone of the platform.
"""

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402

add_platform_to_path()

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from openavc.core.event_bus import EventBus
    from openavc.core.plugin_api import PluginAPI
    from openavc.core.plugin_registry import PluginRegistry
    from openavc.core.plugin_test_harness import MockDeviceManager, MockMacroEngine
    from openavc.core.press_rule import panel_sends, press_mode, resolve_press
    from openavc.core.state_store import StateStore
    from openavc.core.ui_events import action_slots, slot_run_by
except ModuleNotFoundError:
    pytest.skip("openavc repo not available as sibling directory", allow_module_level=True)

import control_surfaces.streamdeck.streamdeck_plugin as sd_module  # noqa: E402
from control_surfaces.streamdeck import key_press  # noqa: E402
from control_surfaces.streamdeck.streamdeck_plugin import StreamDeckPlugin  # noqa: E402
from control_surfaces.streamdeck.watch_keys import macro_keys  # noqa: E402

_CASES = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "deck_press_cases.json").read_text(encoding="utf-8")
)["cases"]
_NAMES = [case["name"] for case in _CASES]

PRESS, WHILE_ON, LONG, REPEATED = "a press", "a press while on", "a long press", "a press held through one repeat"
GESTURES = (PRESS, WHILE_ON, LONG, REPEATED)

#: What a press of a button sends, its release apart. The panel's busy mark
#: is drawn for the macros these run.
PRESS_RUNS = ("press", "toggle_off", "hold")


def _as_the_deck_reads_it(press):
    """A key's press binding as the deck reads it, written for a touch panel:
    its action objects alone, the first one's mode a tap when no key has it."""
    actions = [action for action in (press if isinstance(press, list) else [press]) if isinstance(action, dict)]
    if actions and (actions[0].get("mode") or "tap") not in key_press.KEY_MODES:
        actions[0] = {**actions[0], "mode": "tap"}
    return actions


def _button(case):
    """The case's key as the same button on a touch panel."""
    press = _as_the_deck_reads_it(copy.deepcopy(case["press"]))
    return {"id": "key", "type": "button", "label": "Key", "bindings": {"do": {"press": press}}}


#: A toggle's Off or a long press whose action is not an action object with
#: something in it runs the press on a deck; a touch panel runs nothing there.
_DECK_RUNS_THE_PRESS_INSTEAD = True


def _run_by(button, frame):
    """The actions ``frame`` runs on ``button``, as OpenAVC runs them, the
    deck's own reading of an unusable Off or Long Press action applied."""
    slot = slot_run_by(button, frame)
    actions = slot.actions if slot else []
    if frame != "press" and _DECK_RUNS_THE_PRESS_INSTEAD and not (actions and actions[0]):
        return _run_by(button, "press")
    return actions


def _toggle_reading(gesture):
    return "on" if gesture == WHILE_ON else "off"


def _marks(actions):
    """The macro each macro action runs, as written, in order."""
    return [action["macro"] for action in actions if action.get("action") == "macro"]


# ──── What OpenAVC runs for the same button ────


def _frames(button, gesture):
    """What a touch panel sends for ``gesture`` on ``button``, its release apart."""
    if not panel_sends(button, "press"):
        return []
    mode, _ = press_mode(button)
    if mode == "toggle":
        return [resolve_press(button, {"var.on": _toggle_reading(gesture)})[0]]
    if mode == "tap_hold":
        return ["hold" if gesture == LONG else "press"]
    if mode == "hold_repeat" and gesture == REPEATED:
        return ["press", "press"]
    return ["press"]


def _panel_runs(case, gesture):
    button = _button(case)
    return [mark for frame in _frames(button, gesture) for mark in _marks(_run_by(button, frame))]


def _panel_busy(case):
    """The macros whose run marks the button busy on a panel (``macro_runs.js``
    ``pressRuns``): each in a place its press, its Off or its Long Press runs
    that its mode sends, named as text."""
    button = _button(case)
    return {
        mark
        for slot in action_slots(button)
        if slot.interaction in PRESS_RUNS and panel_sends(button, slot.interaction)
        for mark in _marks(slot.actions)
        if isinstance(mark, str) and mark
    }


# ──── What the deck runs, through its own key handler ────


class _Deck:
    def is_visual(self):
        return True

    def key_count(self):
        return 4

    def touch_key_count(self):
        return 0

    def dial_count(self):
        return 0


def _plugin(config):
    state = StateStore()
    events = EventBus()
    state.set_event_bus(events)
    plugin = StreamDeckPlugin()
    plugin.api = PluginAPI(
        plugin_id="streamdeck",
        capabilities=StreamDeckPlugin.PLUGIN_INFO["capabilities"],
        config=config,
        registry=PluginRegistry("streamdeck"),
        state_store=state,
        event_bus=events,
        macro_engine=MockMacroEngine(),
        device_manager=MockDeviceManager(),
        platform_id="test",
        log_fn=lambda pid, msg, level="info": None,
    )
    return plugin, state


async def _no_sleep(_seconds):
    return None


async def _deck_runs(case, gesture, monkeypatch):
    """The macro actions the deck runs for ``gesture`` on the case's key."""
    plugin, state = _plugin({"buttons": [{"index": 0, "page": 0, "bindings": {"press": copy.deepcopy(case["press"])}}]})
    session = sd_module._DeckSession(_Deck())
    session.serial = "SN1"
    session.device_id = "dev-SN1"
    plugin._sessions[session.device_id] = session
    ran, repeats = [], []

    async def execute(_session, action, _source):
        ran.append(action)

    async def render(*_args):
        return None

    plugin._execute_action = execute
    plugin._render_button = render
    # A periodic task runs its function at once and then at each interval.
    plugin.api.create_periodic_task = lambda fn, interval_seconds, name=None: repeats.append(fn) or "repeat"
    plugin.api.cancel_task = lambda task_id: None
    monkeypatch.setattr(sd_module.asyncio, "sleep", _no_sleep)
    state.set("var.on", _toggle_reading(gesture), source="test")

    await plugin._on_key_change(session, session.deck, 0, True)
    for repeat in list(repeats):
        await repeat()
        if gesture == REPEATED:
            await repeat()
    if gesture == LONG and 0 in session.press_times:
        session.press_times[0] -= 60
    await plugin._on_key_change(session, session.deck, 0, False)
    return _marks(ran)


# ──── The deck held to the panel ────


@pytest.mark.asyncio
@pytest.mark.parametrize("gesture", GESTURES)
@pytest.mark.parametrize("case", _CASES, ids=_NAMES)
async def test_a_deck_key_runs_what_the_same_button_runs_on_a_panel(case, gesture, monkeypatch):
    assert await _deck_runs(case, gesture, monkeypatch) == _panel_runs(case, gesture)


@pytest.mark.parametrize("case", _CASES, ids=_NAMES)
def test_a_deck_key_sends_what_the_same_button_sends(case):
    button = _button(case)
    bindings = {"press": copy.deepcopy(case["press"])}
    for interaction in PRESS_RUNS:
        assert key_press.sends(bindings, interaction) == panel_sends(button, interaction), interaction


@pytest.mark.parametrize("case", _CASES, ids=_NAMES)
def test_a_running_macro_marks_the_keys_a_panel_marks_busy(case):
    config = {"buttons": [{"index": 0, "page": 0, "bindings": {"press": copy.deepcopy(case["press"])}}]}
    assert set(macro_keys(config)) == _panel_busy(case)


# ──── The cases reach every side ────


def _all_frames():
    return [(frame, case) for case in _CASES for gesture in GESTURES for frame in _frames(_button(case), gesture)]


@pytest.mark.parametrize("frame", PRESS_RUNS)
def test_the_cases_send_each_frame_with_something_of_its_own_to_run_and_with_nothing(frame):
    runs = [bool(_marks(slot.actions)) if (slot := slot_run_by(_button(case), sent)) else False
            for sent, case in _all_frames() if sent == frame]
    assert True in runs, frame
    assert frame == "press" or False in runs, frame


def test_the_cases_hold_each_reading_of_the_deck_s_own():
    written = [case["press"] for case in _CASES]
    firsts = [press[0] if isinstance(press, list) and press else press for press in written]
    assert any(not isinstance(first, dict) for first in firsts)
    assert any(isinstance(first, dict) and (first.get("mode") or "tap") not in key_press.KEY_MODES
               for first in firsts)


def test_the_cases_hold_actions_a_key_never_runs():
    """Some case writes an Off or Long Press action its mode never sends, so the
    mark's mode filter is exercised."""
    def walked(case):
        return {mark for slot in action_slots(_button(case)) for mark in _marks(slot.actions)}

    assert any(walked(case) - _panel_busy(case) - {5} for case in _CASES)
