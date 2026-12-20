"""Which config entry a deck key runs, and the actions a binding holds.

A key's entry comes from two lists in the deck's config view: ``buttons``
(each entry on one ``page``, 0 when absent) and ``global_buttons`` (a locked
key, the same on every page). A locked key reserves its index deck-wide: a
``buttons`` entry at that index never renders, fires or is watched while the
lock exists. Everything here is that one rule, so the key lookup, the state a
deck watches and the keys a state change redraws cannot disagree about it. An
entry's ``index`` and ``page`` are read as ``slot_number`` reads them, by
every lookup here and in dials.py, by the macro marks (watch_keys.py), by
the macro references (references.py) and by the config check.

A binding (``press``, a dial's ``cw``, a zone's ``touch``...) is stored as a
list of actions, or as a single action object; ``action_list`` reads either.
Entries and actions that are not objects are skipped, never an error: the
config check (config_check.py) is what reports them. ``ACTION_KINDS`` are the
action types a deck runs: the plugin has one runner for each, and the config
check reports any other type. ``write_door`` is what a state.set action, a dial
adjust or a zone fader may write; the plugin writes through it and the config
check reports a key it refuses. What a key's press runs, its toggle's
``off_action`` and its tap-hold's ``hold_action`` included, which of its
actions is the first (the one that carries the key's mode), and which macros
light the key, is key_press.py's. The page walk (pages.py) reads any object in
an ``off_action`` or a ``hold_action``, an empty one included, on any action
of the press; the config check reads the one a press runs
(``key_press.held_at``).
"""

# The action types a deck runs, in the order the config check lists them.
ACTION_KINDS = ("macro", "device.command", "state.set", "navigate")

# What a user variable's state key starts with; the variable's name follows.
_VARIABLE_PREFIX = "var."


def objects(value):
    """The entries of a config list that are objects; nothing for a value
    that is not a list."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def action_list(value):
    """A binding's actions as a list: a single action object is wrapped,
    anything that is not an object is dropped."""
    if isinstance(value, dict):
        return [value]
    return objects(value)


def press_actions(bindings):
    """A key's ``press`` binding as a list of actions, which a press runs in
    order in every mode (key_press.py). The first one carries the key's mode
    and its toggle and hold settings."""
    if not isinstance(bindings, dict):
        return []
    return action_list(bindings.get("press"))


def slot_number(value):
    """The key, dial or page an entry's ``index`` or ``page`` puts it on: a
    whole number, 0 or more, as the number it is equal to (``true`` is 1,
    ``false`` 0, ``2.0`` is 2); None for anything else, which puts the entry
    on none. Every lookup of a key, a dial and a key's page reads it here, and
    so does the config check."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        return int(value) if value >= 0 else None
    return None


def entry_index(entry):
    """The key or dial an entry is on (``slot_number`` of its ``index``)."""
    return slot_number(entry.get("index"))


def entry_page(entry):
    """The page a ``buttons`` entry is on (``slot_number`` of its ``page``,
    0 when it is left out)."""
    return slot_number(entry.get("page", 0))


def global_buttons(cfg):
    """The locked keys: ``global_buttons`` entries that are objects."""
    return objects(cfg.get("global_buttons", [])) if isinstance(cfg, dict) else []


def locked_indexes(cfg):
    """Key indexes a locked key reserves on every page."""
    return {entry_index(b) for b in global_buttons(cfg)} - {None}


def page_buttons(cfg):
    """``buttons`` entries on any page that a locked key does not shadow."""
    locked = locked_indexes(cfg)
    return [b for b in objects(cfg.get("buttons", [])) if entry_index(b) not in locked]


def entries_on_page(cfg, page):
    """Every entry live on ``page``: the locked keys first, then that page's
    unshadowed ``buttons`` entries, in config order."""
    return global_buttons(cfg) + [
        b for b in page_buttons(cfg) if entry_page(b) == page
    ]


def assignment_for(cfg, page, key_index):
    """The entry a key runs on a page: its locked entry, else the ``buttons``
    entry placed on that page at that index, else None."""
    locked = next((b for b in global_buttons(cfg) if entry_index(b) == key_index), None)
    if locked is not None:
        return locked
    return next(
        (
            b for b in objects(cfg.get("buttons", []))
            if entry_index(b) == key_index and entry_page(b) == page
        ),
        None,
    )


def write_door(key, plugin_id):
    """How a deck writes ``key``: ``"state"`` for its own plugin's
    ``plugin.<plugin_id>.*`` state, ``"variable"`` for a ``var.*`` user
    variable, None for anything else, which the deck refuses (the scope rule
    the panel's plugin bridge keeps too). ``key`` must be text."""
    if key.startswith(f"plugin.{plugin_id}."):
        return "state"
    if is_variable_key(key):
        return "variable"
    return None


def is_variable_key(key):
    """True when ``key`` (text) is a ``var.*`` user variable's key."""
    return key.startswith(_VARIABLE_PREFIX)


def variable_name(key):
    """The user variable a ``"variable"`` key (``write_door``) names: the
    key after ``var.``."""
    return key[len(_VARIABLE_PREFIX):]
