"""The macros a deck's config runs, the devices it sends commands to and the
state keys its keys draw from, where a person finds each one.

Before a macro or a device is deleted, OpenAVC lists what still uses it. A
deck's keys sit in a layout no settings schema describes, so OpenAVC asks the
plugin class's ``config_references(config)``, and this answers it: one entry
for each macro a key, a locked key, a dial or a touch strip zone runs, each
device it sends a command to, and each state key a key draws from
(``watch_keys.button_keys``: its live sources, its feedback and toggle keys,
the presence key of each device those report from, and what its
``visible_when`` reads), in the shared layout and in each deck's own
(``decks``, named by ``deck_names``, else its serial), placed in the Stream
Deck view's words ("Page 2, Key 5").

Each place runs what the deck runs there. A key runs what its press, its Off
and its Long Press run, each only when its mode sends it
(``key_press.actions_run``), and a ``buttons`` entry a locked key shadows runs
nothing (``key_entries.page_buttons``). A dial runs each gesture it takes
(``dials.DIAL_ACTIONS``), and a zone each touch (``dials.ZONE_ACTIONS``). A
key, a dial or a page is numbered as the deck numbers it
(``key_entries.slot_number``), and one on no key, dial or page runs nothing
(as the config check says). A place names each macro and each device once,
in the order its actions run, then each state key once.
"""

from .dials import DIAL_ACTIONS, ZONE_ACTIONS
from .key_entries import action_list, entry_index, entry_page, global_buttons, objects, page_buttons
from .key_press import actions_run, device_named, macro_named
from .watch_keys import button_keys

#: The field types OpenAVC reads a macro, a device and a state key under.
MACRO_REF = "macro_ref"
DEVICE_REF = "device_ref"
STATE_KEY = "state_key"


def config_references(config):
    """Each macro ``config`` runs, each device it sends commands to and each
    state key its keys draw from, as ``{"type", "value", "where"}``: the
    shared layout's places, then each deck's own layout's."""
    if not isinstance(config, dict):
        return []
    refs = _layout_references(config, "")
    decks = config.get("decks")
    names = config.get("deck_names")
    names = names if isinstance(names, dict) else {}
    for serial, layout in (decks.items() if isinstance(decks, dict) else ()):
        if isinstance(layout, dict):
            refs += _layout_references(layout, f"{names.get(serial) or serial}: ")
    return refs


def _layout_references(cfg, deck):
    """What one layout runs: its keys page by page as written, its locked
    keys, its dials, then its touch strip zones."""
    places = [(_key_place(cfg, entry), *_key_uses(entry)) for entry in page_buttons(cfg)]
    places += [
        (_slot_place("Key", entry, ", on every page"), *_key_uses(entry)) for entry in global_buttons(cfg)
    ]
    places += [
        (_slot_place("Dial", dial), _run_by(dial, DIAL_ACTIONS), []) for dial in objects(cfg.get("dials"))
    ]
    places += [
        (f"Touch strip, Zone {i + 1}", _run_by(zone, ZONE_ACTIONS), []) for i, zone in enumerate(_zones(cfg))
    ]
    return [
        {"type": kind, "value": value, "where": f"{deck}{place}"}
        for place, actions, keys in places if place is not None
        for kind, value in dict.fromkeys(_names(actions, keys))
    ]


def _key_uses(entry):
    """A key entry's actions, as a press runs them, and the state keys it
    draws from."""
    return actions_run(entry.get("bindings")), button_keys(entry)


#: What an action names, by the field type OpenAVC reads it under.
_ACTION_NAMES = ((MACRO_REF, macro_named), (DEVICE_REF, device_named))


def _names(actions, keys):
    """What each action names, in order (a macro it runs, a device it sends
    a command to), then each state key read; each an id written as text."""
    named = [(kind, name(action)) for action in actions for kind, name in _ACTION_NAMES]
    named += [(STATE_KEY, key) for key in keys]
    return [(kind, value) for kind, value in named if isinstance(value, str) and value]


def _key_place(cfg, entry):
    """A paged key's place: its page (by its name, when it has one) and its
    key, numbered from 1."""
    key = _slot_place("Key", entry)
    page = entry_page(entry)
    if key is None or page is None:
        return None
    names = cfg.get("page_names")
    name = names.get(str(page)) if isinstance(names, dict) else None
    return f"{name or f'Page {page + 1}'}, {key}"


def _slot_place(noun, entry, after=""):
    """``Key 3`` or ``Dial 1`` for an entry's index, counted from 1; None
    for an index that is no slot."""
    index = entry_index(entry)
    return None if index is None else f"{noun} {index + 1}{after}"


def _run_by(entry, fields):
    """The actions in ``entry``'s ``fields``, in order."""
    return [action for field in fields for action in action_list(entry.get(field))]


def _zones(cfg):
    touchscreen = cfg.get("touchscreen")
    return objects(touchscreen.get("zones")) if isinstance(touchscreen, dict) else []
