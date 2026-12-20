"""Which state keys a deck's config reads, and which part of the deck each one
redraws.

A deck subscribes to every key here (``DeckWatch.keys``) and, when one
changes, asks the same readers which parts read it: a key entry through
``button_watches_key``, a strip zone through ``zone_watches_key``, and the
four named sets for the parts that redraw as a whole (automatic paging, the
touch strip, the info strip, automatic brightness). A new field a key draws
from is added to ``button_keys`` alone, and the subscription and the redraw
follow it. The deck session holds its ``DeckWatch`` as it is (``watch``), so a
new part of a deck that redraws on its own keys is one set here and its
reaction in the plugin's ``_on_state_change``.

What each part of a deck reads is answered once, part by part
(``button_keys``, ``dial_keys``, ``zone_keys``, ``display_keys`` for an info
screen element, ``rule_keys``), and the delete check (references.py) names a
part from the same readers. It names more than a deck subscribes to: a dial's
``pressed_adjust`` key and a zone's ``drag_adjust`` key are read when the
dial turns or the zone is dragged, never redrawn on.

Three rules worth knowing before changing this:

- A reading a part draws (a live source, a feedback key, a toggle key)
  brings the presence key of the device it reports from
  (reading_offline.with_presence), so the part redraws when its device goes
  away or comes back. A ``visible_when`` key does not: a key's visibility is
  judged on the reading alone, as on a touch panel.
- A zone is redrawn when its ``drag_adjust`` key changes, but only the dials'
  ``adjust`` keys are subscribed for the strip, not an explicit zone's
  ``drag_adjust``. The default zones (one per dial) take their value from that
  same adjust key, and a zone draws its value from ``value_source``; the drag
  key only sets a meter's bounds.
- A macro's run lights only keys: ``macro_keys`` maps each macro a key's press
  runs (key_press.macros_run: what its press, and the Off action or Long Press
  action its mode sends, run) to the ``(page, index)`` keys that show it, page
  None for a locked key (lit on whatever page is showing).
"""

from dataclasses import dataclass, field

from .conditions import condition_state_keys
from .dials import declared_zones, live_adjust
from .key_entries import (
    entries_on_page,
    entry_index,
    entry_page,
    global_buttons,
    objects,
    page_buttons,
)
from .key_press import macros_run, press_entry
from .reading_offline import with_presence
from .screens import info_items

# The live sources every display element reads: keys, strip zones and info
# items alike. A field only keys read goes into ``button_keys``, not here.
_SOURCE_FIELDS = ("label_source", "value_source")


@dataclass
class DeckWatch:
    """What one deck's config view reads. ``keys`` is everything to subscribe;
    the named sets are the keys that redraw that part of the deck, and
    ``macro_keys`` the keys each macro's run marks. Empty until a deck's
    config has been read."""

    keys: set = field(default_factory=set)
    auto_page: set = field(default_factory=set)
    touch_strip: set = field(default_factory=set)
    info_strip: set = field(default_factory=set)
    brightness: set = field(default_factory=set)
    macro_keys: dict = field(default_factory=dict)


def _feedback_key(element):
    feedback = element.get("feedback", {})
    if isinstance(feedback, dict) and feedback.get("key"):
        return [feedback["key"]]
    return []


def display_keys(element):
    """A display element's live sources and its feedback key, with the
    presence key of each device they report from."""
    sources = [element[field] for field in _SOURCE_FIELDS if element.get(field)]
    return with_presence(sources + _feedback_key(element))


def button_keys(btn):
    """The state keys a key entry draws from, in the order they are read:
    its live sources, its feedback key, its press toggle key, the presence
    key of each device those report from, and the keys its ``visible_when``
    reads."""
    keys = [btn[field] for field in _SOURCE_FIELDS if btn.get(field)]
    bindings = btn.get("bindings", {})
    if not isinstance(bindings, dict):
        return with_presence(keys)
    keys += _feedback_key(bindings)
    press = press_entry(bindings)
    if press.get("toggle_key"):
        keys.append(press["toggle_key"])
    return with_presence(keys) + condition_state_keys(bindings.get("visible_when"))


def button_watches_key(btn, key):
    """True when a key entry's drawing depends on a state key."""
    return key in button_keys(btn)


def dial_keys(dial):
    """The state keys a dial's entry changes, each read before it is written:
    its ``adjust`` key, then its ``pressed_adjust`` key, each only when it
    names one (dials.live_adjust)."""
    adjusts = (live_adjust(dial.get(field)) for field in ("adjust", "pressed_adjust"))
    return [adjust["key"] for adjust in adjusts if adjust is not None]


def zone_keys(zone):
    """The state keys a strip zone reads: what it shows (display_keys), then
    the key its ``drag_adjust`` changes, when it names one."""
    drag = live_adjust(zone.get("drag_adjust"))
    return display_keys(zone) + ([drag["key"]] if drag is not None else [])


def zone_watches_key(zone, key):
    """True when a strip zone's drawing depends on a state key (its sources,
    its feedback key, the presence of the devices those report from, or its
    ``drag_adjust`` key)."""
    return key in zone_keys(zone)


def keys_watching(cfg, page, key):
    """The key indexes live on ``page`` whose drawing reads ``key``, locked
    keys first. Yields one at a time, so each entry is judged just before the
    caller redraws the one ahead of it."""
    for btn in entries_on_page(cfg, page):
        if button_watches_key(btn, key):
            key_index = entry_index(btn)
            if key_index is not None:
                yield key_index


def rule_keys(rule):
    """The state keys one rule's ``when`` reads (auto_page,
    auto_brightness)."""
    return condition_state_keys(rule.get("when"))


def _rule_keys(rules):
    """Every key the ``when`` of a list of rules reads."""
    keys = set()
    for rule in objects(rules):
        keys.update(rule_keys(rule))
    return keys


def _strip_keys(cfg):
    """The touch strip's keys: each declared zone's display keys, and every
    dial's live adjust key (the zones under the dials show those values)."""
    keys = set()
    for zone in declared_zones(cfg):
        keys.update(display_keys(zone))
    for dial in objects(cfg.get("dials", [])):
        adjust = live_adjust(dial.get("adjust"))
        if adjust is not None:
            keys.add(adjust["key"])
    return keys


def _info_keys(info_items):
    keys = set()
    for element in info_items:
        keys.update(display_keys(element))
    return keys


def _placed_keys(cfg):
    """Each key entry that is on a key, as ``(entry, page, index)``: a
    ``buttons`` entry on its page, a locked one on page None (every page).
    An entry on no key or no page (key_entries.slot_number) is left out."""
    placed = [(btn, entry_page(btn), entry_index(btn)) for btn in page_buttons(cfg)]
    placed = [(btn, page, index) for btn, page, index in placed if page is not None]
    placed += [(btn, None, entry_index(btn)) for btn in global_buttons(cfg)]
    return [(btn, page, index) for btn, page, index in placed if index is not None]


def macro_keys(cfg):
    """Each macro a key's press runs, mapped to the ``(page, index)`` keys
    that show its run."""
    marks = {}
    for btn, page, index in _placed_keys(cfg):
        for macro in macros_run(btn.get("bindings", {})):
            marks.setdefault(macro, set()).add((page, index))
    return marks


def deck_watch(cfg):
    """Everything a deck's config view reads; the info screen's keys are
    those its elements read (screens.info_items)."""
    keys = set()
    for btn in page_buttons(cfg) + global_buttons(cfg):
        keys.update(button_keys(btn))
    auto_page = _rule_keys(cfg.get("auto_page", []))
    touch_strip = _strip_keys(cfg)
    info_strip = _info_keys(info_items(cfg.get("info_strip"), 0))
    brightness = _rule_keys(cfg.get("auto_brightness", []))
    for part in (auto_page, touch_strip, info_strip, brightness):
        keys |= part
    return DeckWatch(
        keys=keys, auto_page=auto_page, touch_strip=touch_strip,
        info_strip=info_strip, brightness=brightness, macro_keys=macro_keys(cfg),
    )
