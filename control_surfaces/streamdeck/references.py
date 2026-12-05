"""The macros a deck's config runs, where a person finds each one.

Before a macro is deleted, OpenAVC lists what still runs it. A deck's keys sit
in a layout no settings schema describes, so OpenAVC asks the plugin class's
``config_references(config)``, and this answers it: one entry for each macro
a key, a locked key, a dial or a touch strip zone runs, in the shared layout
and in each deck's own (``decks``, named by ``deck_names``, else its serial),
placed in the Stream Deck view's words ("Page 2, Key 5").

Each place runs what the deck runs there. A key runs what its press, its Off
and its Long Press run, each only when its mode sends it
(``key_press.macros_run``), and a ``buttons`` entry a locked key shadows runs
nothing (``key_entries.page_buttons``). A dial runs each gesture it takes
(``dials.DIAL_ACTIONS``), and a zone each touch (``dials.ZONE_ACTIONS``). A
key, a dial or a page whose number is not a whole number, 0 or more, is on
no key, dial or page, so it runs nothing (as the config check says).
"""

from .dials import DIAL_ACTIONS, ZONE_ACTIONS
from .key_entries import action_list, global_buttons, objects, page_buttons
from .key_press import macro_named, macros_run

#: The field type OpenAVC reads a macro under.
MACRO_REF = "macro_ref"


def config_references(config):
    """Each macro ``config`` runs, as ``{"type", "value", "where"}``: the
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
    """The macros one layout runs: its keys page by page as written, its
    locked keys, its dials, then its touch strip zones."""
    places = [
        (_key_place(cfg, entry), macros_run(entry.get("bindings"))) for entry in page_buttons(cfg)
    ]
    places += [
        (_slot_place("Key", entry, ", on every page"), macros_run(entry.get("bindings")))
        for entry in global_buttons(cfg)
    ]
    places += [
        (_slot_place("Dial", dial), _run_by(dial, DIAL_ACTIONS)) for dial in objects(cfg.get("dials"))
    ]
    places += [
        (f"Touch strip, Zone {i + 1}", _run_by(zone, ZONE_ACTIONS)) for i, zone in enumerate(_zones(cfg))
    ]
    return [
        {"type": MACRO_REF, "value": macro, "where": f"{deck}{place}"}
        for place, macros in places if place is not None
        for macro in dict.fromkeys(macros)
    ]


def _key_place(cfg, entry):
    """A paged key's place: its page (by its name, when it has one) and its
    key, numbered from 1."""
    key = _slot_place("Key", entry)
    page = _slot_number(entry.get("page", 0))
    if key is None or page is None:
        return None
    names = cfg.get("page_names")
    name = names.get(str(page)) if isinstance(names, dict) else None
    return f"{name or f'Page {page + 1}'}, {key}"


def _slot_place(noun, entry, after=""):
    """``Key 3`` or ``Dial 1`` for an entry's index, counted from 1; None
    for an index that is no slot."""
    index = _slot_number(entry.get("index"))
    return None if index is None else f"{noun} {index + 1}{after}"


def _slot_number(value):
    """A key, dial or page number as a whole number, 0 or more; None for
    anything else (true is not 1)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value >= 0 and float(value).is_integer() else None


def _run_by(entry, fields):
    """The macros the actions in ``entry``'s ``fields`` name, in order."""
    return [
        macro
        for field in fields
        for action in action_list(entry.get(field))
        if (macro := macro_named(action)) is not None
    ]


def _zones(cfg):
    touchscreen = cfg.get("touchscreen")
    return objects(touchscreen.get("zones")) if isinstance(touchscreen, dict) else []
