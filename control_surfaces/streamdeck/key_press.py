"""What a press of a deck key sends, and what each thing it sends runs, as on
a touch panel.

The Programmer edits a deck key with the touch panel's own button editor, so
a key's press runs by the panel's rules. On a panel two parts of OpenAVC
decide a press: the panel decides what it sends (its ``press.js``) and the
server runs what arrives (its ``core/ui_events.py``, ``action_slots``). A
deck does both itself, so this module is its copy of both, for a key's
``press`` binding (a list of actions, or one action written alone):

- **The first action** (``press_entry``, found by ``press_entry_at``) is
  the press list's first action object, an entry that is not one skipped.
  It is the one reading of a key's first action: the press, the state keys
  the key watches (watch_keys.py), its toggle label (the plugin's render),
  its page highlight (pages.py) and the config check all ask it, and the
  Programmer's key editor reads a deck key the same way.
- **The mode** (``key_mode``) is the first action's: a tap when none is
  written, a tap for a toggle with no key to watch, and a tap for a mode no
  key has (``KEY_MODES``), which the config check says. A mode written on a
  later action is never read.
- **What a press sends** (``sends``): its press (``PRESS``) in every mode,
  at the press, again at each repeat of a hold-repeat, and at the release of
  a short tap-and-hold; a toggle's Off (``TOGGLE_OFF``) only from a toggle
  with a value that means on, while it reads as on; a long press (``HOLD``)
  only from a tap-and-hold held past its threshold.
- **What each runs** (``runs``): the press runs every action in the list, in
  order, whatever the mode. The Off runs the ``off_action``, and a long
  press the ``hold_action``, of the first action that has one
  (``held_at``); one written as nothing, empty or as no action runs the
  press instead (``runs_itself``; a touch panel runs nothing there), which
  the config check says. An entry with no action of its own (a first entry
  that holds only the press's settings) runs nothing.
- **The actions a press runs** (``actions_run``): those its press, its Off
  and its Long Press run, each only when the key's mode sends it. The macros
  among them (``macros_run``), each named as text, mark the key while one
  runs (watch_keys.macro_keys), as a panel marks a button busy; they and the
  devices the key sends commands to (``device_named``) are what OpenAVC's
  delete check lists the key for (references.py).

The plugin's tests hold all of it to OpenAVC's own rules over a case file
(``tests/test_streamdeck_presses_as_the_panel.py``), the deck's own readings
named there.
"""

from .key_entries import action_list, is_variable_key

#: The modes a key's press has, as a touch panel knows them; the deck reads
#: any other as a tap. The config check names them in this order.
KEY_MODES = ("tap", "toggle", "hold_repeat", "tap_hold")

#: What a press of a key sends: the press itself, a toggle's Off while it is
#: on, and a long press.
PRESS = "press"
TOGGLE_OFF = "toggle_off"
HOLD = "hold"

#: The action a press holds for each of the other two, by the field it is
#: written in, and the one mode that sends it.
_HELD = {TOGGLE_OFF: ("off_action", "toggle"), HOLD: ("hold_action", "tap_hold")}


def _press(bindings):
    """A key's press binding as written, or None."""
    return bindings.get("press") if isinstance(bindings, dict) else None


def _actions(bindings):
    """A key's press binding as a list of action objects."""
    return action_list(_press(bindings))


def _entry_at(press, at):
    """The action at ``at`` of a press binding (``press_entry_at``,
    ``held_at``): its list entry, or the action written alone."""
    return press[at] if isinstance(press, list) else press


def press_entry_at(press):
    """Where a key's first action sits in its press binding (a list of
    actions, or one action written alone): the index of the list's first
    action object, 0 for one action written alone, None when it holds no
    action object."""
    if isinstance(press, dict):
        return 0
    if not isinstance(press, list):
        return None
    return next((i for i, entry in enumerate(press) if isinstance(entry, dict)), None)


def press_entry(bindings):
    """The press action that carries a key's mode and its settings: the first
    action object of its press binding (``press_entry_at``), an empty object
    when it has none."""
    press = _press(bindings)
    at = press_entry_at(press)
    if at is None:
        return {}
    return _entry_at(press, at)


def key_mode(bindings):
    """A key's press mode, one of ``KEY_MODES``: the first action's, and a
    tap when none is written, for a toggle with no key to watch, and for a
    mode no key has."""
    entry = press_entry(bindings)
    mode = entry.get("mode") or "tap"
    if mode not in KEY_MODES:
        return "tap"
    if mode == "toggle" and not entry.get("toggle_key"):
        return "tap"
    return mode


def sends(bindings, interaction):
    """Whether a press of a key ever sends ``interaction`` (``PRESS``,
    ``TOGGLE_OFF`` or ``HOLD``)."""
    if interaction == PRESS:
        return True
    mode = key_mode(bindings)
    if mode != _HELD[interaction][1]:
        return False
    return mode != "toggle" or press_entry(bindings).get("toggle_value") is not None


def held_at(press, field):
    """Where the ``off_action`` or ``hold_action`` (``field``) a key's Off or
    long press reads sits in its press binding: the index of the first action
    object that has ``field``, 0 for one action written alone that has it,
    None when no action has it."""
    if isinstance(press, dict):
        return 0 if field in press else None
    if not isinstance(press, list):
        return None
    return next(
        (i for i, entry in enumerate(press) if isinstance(entry, dict) and field in entry), None,
    )


def runs_itself(held):
    """True for an ``off_action`` or ``hold_action`` as written that runs
    itself: an action object with something in it. Anything else (null,
    empty, not an object) runs the press instead."""
    return isinstance(held, dict) and bool(held)


def runs(bindings, interaction):
    """The actions ``interaction`` runs on a key, in order: every action of
    the press list for ``PRESS``; for ``TOGGLE_OFF`` or ``HOLD``, the
    ``off_action`` or ``hold_action`` ``held_at`` finds, when it runs itself
    (``runs_itself``), else the press."""
    actions = _actions(bindings)
    if interaction == PRESS:
        return actions
    field = _HELD[interaction][0]
    press = _press(bindings)
    at = held_at(press, field)
    if at is None or not runs_itself(_entry_at(press, at)[field]):
        return actions
    return [_entry_at(press, at)[field]]


def _named(action, kind, field):
    """The id an action of ``kind`` names in ``field``, as text (a number
    names none); None for any other action."""
    value = action.get(field)
    return value if action.get("action") == kind and isinstance(value, str) and value else None


def macro_named(action):
    """The macro an action runs: a macro action naming its macro as text (a
    number names none); None for any other action."""
    return _named(action, "macro", "macro")


def device_named(action):
    """The device an action sends a command to: a device.command action
    naming its device as text; None for any other action."""
    return _named(action, "device.command", "device")


def variable_written(action):
    """The user variable's key a state.set action writes (``var.<name>``,
    as text); None for any other action, and for a key the deck writes
    elsewhere or refuses (key_entries.write_door)."""
    key = _named(action, "state.set", "key")
    return key if key is not None and is_variable_key(key) else None


def actions_run(bindings):
    """The actions a press of a key runs, in order: what its press, its Off
    and its Long Press run, each only when the key's mode sends it."""
    return [
        action
        for interaction in (PRESS, TOGGLE_OFF, HOLD)
        if sends(bindings, interaction)
        for action in runs(bindings, interaction)
    ]


def macros_run(bindings):
    """The macros a press of a key runs, in order (``actions_run``), each a
    macro action naming its macro as text (a number names none)."""
    return [macro for action in actions_run(bindings) if (macro := macro_named(action)) is not None]
