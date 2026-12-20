"""The macros a deck's config runs, the devices it sends commands to and the
state keys it reads, where a person finds each one.

Before a macro, a device or a variable is deleted, OpenAVC lists what still
uses it. A deck's keys sit in a layout no settings schema describes, so
OpenAVC asks the plugin class's ``config_references(config)``, and this
answers it: one entry for each macro a key, a locked key, a dial or a touch
strip zone runs, each device it sends a command to, each variable it sets
(``key_press.variable_written``: only a ``var.*`` key, the one kind of key a
Set Variable action writes outside the deck's own state), and each state key
a part of the deck reads, in the shared layout and in each deck's own (``decks``,
named by ``deck_names``, else its serial), placed in the Stream Deck view's
words: "Page 2, Key 5", "Dial 1", "Touch strip, Zone 2", "Info screen, Left
item", "Page automation, Rule 1".

Each place runs what the deck runs there. A key runs what its press, its Off
and its Long Press run, each only when its mode sends it
(``key_press.actions_run``), and a ``buttons`` entry a locked key shadows runs
nothing (``key_entries.page_buttons``). A dial runs each gesture it takes
(``dials.DIAL_ACTIONS``), and a zone each touch (``dials.ZONE_ACTIONS``). A
key, a dial or a page is numbered as the deck numbers it
(``key_entries.slot_number``), and one on no key, dial or page runs nothing
(as the config check says).

Each place reads the state keys the deck reads there, asked of the same
readers the deck subscribes from (watch_keys.py): a key what it draws from
(``button_keys``), a dial the keys its adjusts change (``dial_keys``), a zone
what it shows and the key its drag changes (``zone_keys``), each item the
info screen shows (``screens.info_items``), and each paging and brightness
rule what its condition reads (``rule_keys``). A rule is numbered as the view
numbers it, by its place in its list. A place names each macro, device and
variable it sets once, in the order its actions run, then each state key it
reads once.
"""

from .dials import DIAL_ACTIONS, ZONE_ACTIONS
from .key_entries import action_list, entry_index, entry_page, global_buttons, objects, page_buttons
from .key_press import actions_run, device_named, macro_named, variable_written
from .screens import info_items, info_shows_items
from .watch_keys import button_keys, dial_keys, display_keys, rule_keys, zone_keys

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
    """What one layout runs and reads, in the order the view shows it: its
    keys page by page as written, its locked keys, its dials, its touch
    strip zones, its info screen, then its paging and brightness rules."""
    places = [(_key_place(cfg, entry), *_key_uses(entry)) for entry in page_buttons(cfg)]
    places += [
        (_slot_place("Key", entry, ", on every page"), *_key_uses(entry)) for entry in global_buttons(cfg)
    ]
    places += [
        (_slot_place("Dial", dial), _run_by(dial, DIAL_ACTIONS), dial_keys(dial))
        for dial in objects(cfg.get("dials"))
    ]
    places += [
        (f"Touch strip, Zone {i + 1}", _run_by(zone, ZONE_ACTIONS), zone_keys(zone))
        for i, zone in enumerate(_zones(cfg))
    ]
    places += _info_places(cfg.get("info_strip"))
    places += _rule_places(cfg, "auto_page", "Page automation")
    places += _rule_places(cfg, "auto_brightness", "Brightness automation")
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
_ACTION_NAMES = ((MACRO_REF, macro_named), (DEVICE_REF, device_named), (STATE_KEY, variable_written))


def _names(actions, keys):
    """What each action names, in order (a macro it runs, a device it sends
    a command to, a variable it sets), then each state key read; each an id
    written as text."""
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


#: The info screen's items, as the view names them when it shows two.
_INFO_ITEM_NAMES = ("Left item", "Right item")


def _info_places(info):
    """The info screen's places and the keys each reads: the screen itself,
    or each item it shows side by side (``screens.info_items``)."""
    elements = info_items(info, 0)
    names = [f"Info screen, {name}" for name in _INFO_ITEM_NAMES] if info_shows_items(info) else ["Info screen"]
    return [(name, [], display_keys(element)) for name, element in zip(names, elements)]


def _rule_places(cfg, field, title):
    """Each rule in the ``field`` list and the keys its condition reads,
    numbered by its place in the list as the view numbers it."""
    rules = cfg.get(field)
    if not isinstance(rules, list):
        return []
    return [
        (f"{title}, Rule {i + 1}", [], rule_keys(rule)) for i, rule in enumerate(rules) if isinstance(rule, dict)
    ]


def _zones(cfg):
    touchscreen = cfg.get("touchscreen")
    return objects(touchscreen.get("zones")) if isinstance(touchscreen, dict) else []
