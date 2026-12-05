"""
What a key, a touch-strip zone or an info item shows, from its config and the
values it reads: the value line, the meter's fill and color, and the feedback
style.

Keys and display elements (zones, info items) share these rules; the plugin
reads the state they need and draws what they return. What one shows is a
``Look``; the feedback style restyles its first four fields, passed as the
tuple ``(label, icon, bg_color, text_color)``.

Two feedback forms exist, read as a touch panel reads a look (the platform's
comparison, conditions.py): a ``states`` map styles by the state the watched
value picks (the exact name, then one apart from case, then one it equals as
a boolean or number, so a state ``on`` lights for ``ON`` or ``true``), falling
back to ``default_state`` and then the blank state ``""``. Without a usable
map, the ``condition`` pair applies ``style_active`` while the value equals
``condition.equals`` and ``style_inactive`` otherwise; their label sits
beside the style (``label_active`` / ``label_inactive``), not inside it, and
applies only when the style is an object. In every form an empty field keeps
what the look already has, and while the device behind the watched key is
away (reading_offline.py) the key keeps its own look. A toggle key's on and
off (``toggle_lit``) and a live value's words (``value_line``) are read the
panel's way too.

A touch key has no screen, only a color (``touch_key_color``): a macro run's
mark color (macro_marks.py) in place of its own, else its own background lifted
for "you are here" (a page key whose page is showing); either is lifted again
while the key is held. An LCD key draws its marks over its image instead, "you
are here" under a macro's mark as well; drawing them is the plugin's.
"""

from dataclasses import dataclass

from .conditions import as_number, coerce_numeric, match_key, same_value, value_words
from .decimals import printed_value
from .macro_marks import MARK_COLORS

METER_DEFAULT_COLOR = "#8ab493"


@dataclass
class Look:
    """What a key, a strip zone or an info item shows: its label, icon name
    (None for none), colors, live value line and meter (``meter_fill``'s
    answer, None for none)."""

    label: str
    icon: object
    bg_color: str
    text_color: str
    value_text: str = ""
    meter: object = None


def hex_to_rgb(color):
    """A #rrggbb (or #rgb) hex color as an (r, g, b) tuple; black for
    anything else."""
    value = str(color or "").lstrip("#")
    try:
        if len(value) == 3:
            return tuple(int(c * 2, 16) for c in value)
        if len(value) == 6:
            return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        pass
    return (0, 0, 0)


def lighten_hex(color, amount):
    """A hex color blended toward white by ``amount`` (0..1), as hex."""
    r, g, b = hex_to_rgb(color)
    r = int(r + (255 - r) * amount)
    g = int(g + (255 - g) * amount)
    b = int(b + (255 - b) * amount)
    return f"#{r:02x}{g:02x}{b:02x}"


def touch_key_color(bg_color, macro_mark, nav_active, held):
    """A touch key's color: its macro mark's color in place of its own
    ``bg_color``, the own color lifted for "you are here" (only without a
    mark), and either lifted again while held."""
    color = MARK_COLORS.get(macro_mark, bg_color)
    if nav_active and macro_mark is None:
        color = lighten_hex(color, 0.2)
    if held:
        color = lighten_hex(color, 0.25)
    return color


def plain(color):
    """A key filled with one color and nothing on it (a hidden key, a
    flash)."""
    return Look("", None, color, color)


#: What a live value shows before its device reports, or while it is away.
NO_READING = "--"


def value_line(raw_value, unit, places=None):
    """The text a live value shows: the value as the touch panel's label
    writes it (``value_words``: ``true``, ``1`` for 1.0; a number at
    ``places`` decimals when set, decimals.py), or ``--`` for a reading that
    has not arrived, then the unit after a space, but a percent sign right
    after the number."""
    words = NO_READING if raw_value is None else printed_value(raw_value, places)
    unit = str(unit or "")
    if not unit:
        return words
    return words + (unit if unit == "%" else f" {unit}")


def meter_bounds(meter, bounds_source):
    """A meter's min/max: its own, else the surrounding adjust's, else
    0..100; a pair that is not rising reads as 0..100."""
    meter = meter if isinstance(meter, dict) else {}
    bounds = bounds_source if isinstance(bounds_source, dict) else {}
    minimum = _first_number(meter.get("min"), bounds.get("min"), 0)
    maximum = _first_number(meter.get("max"), bounds.get("max"), 100)
    return (minimum, maximum) if maximum > minimum else (0, 100)


def meter_fill(meter, raw_value, bounds_source=None):
    """A meter as ``(fill_fraction, color)``, or None when it draws nothing.

    A meter draws when enabled (``"meter": {}`` or ``true``), or on its own
    when the surrounding adjust or drag_adjust declares both bounds, so a
    volume dial gets a level bar with no extra config. ``"meter": false``
    never draws, and neither does a reading that is no number to the
    platform (``as_number``: a boolean, "nan", "inf" and "1_000" are none),
    as a touch panel's meter draws none for one. Color: the highest
    ``thresholds`` entry the value reaches, else ``color``, else the accent
    default.
    """
    if not meter_draws(meter, bounds_source):
        return None
    value = as_number(raw_value)
    if value is None:
        return None
    minimum, maximum = meter_bounds(meter, bounds_source)
    frac = max(0.0, min(1.0, (value - minimum) / (maximum - minimum)))
    meter = meter if isinstance(meter, dict) else {}
    color = meter.get("color") or METER_DEFAULT_COLOR
    return frac, _threshold_color(meter.get("thresholds"), value) or color


def styled(feedback, value, look, offline=False):
    """``look`` restyled by a feedback config for the watched ``value``; left
    as it is while the device behind the watched key is away (``offline``),
    so no state is claimed."""
    if offline:
        return look
    states = feedback.get("states")
    if states and isinstance(states, dict):
        appearance = _picked_state(states, feedback.get("default_state"), value)
        if isinstance(appearance, dict):
            return _restyle(look, appearance, appearance.get("label"))
        return look
    condition = feedback.get("condition", {})
    expected = condition.get("equals") if isinstance(condition, dict) else None
    side = "active" if same_value(value, expected) else "inactive"
    style = feedback.get(f"style_{side}", {})
    if not isinstance(style, dict):
        return look
    return _restyle(look, style, feedback.get(f"label_{side}"))


def _picked_state(states, default_state, value):
    """The entry a key's named states show for ``value``: the state the value
    picks (``match_key``), else the default state, else the blank state
    ``""``. A state written empty (``{}``) is the one picked, and keeps the
    key's own look; one with no entry at all draws the default."""
    picked = match_key(states, value)
    entry = states.get(picked) if picked is not None else None
    if isinstance(entry, (dict, list)) or entry:
        return entry
    return states.get(value_words(default_state) if default_state else "")


def toggle_lit(press, value, offline):
    """Whether a toggle key reads as on, for its label and its press alike:
    its device answers and its key's ``value`` equals ``toggle_value``
    (``same_value``, so a value that means on of ``true`` matches a device's
    "on"). Never without a ``toggle_value``, or before the key reports."""
    return not offline and same_value(value, press.get("toggle_value"))


def _restyle(look, style, label):
    """``look`` with the style's colors and icon and ``label`` over it, each
    only where it has one."""
    old_label, icon, bg_color, text_color = look
    return (
        label or old_label,
        style.get("icon") or icon,
        style.get("bg_color") or bg_color,
        style.get("text_color") or text_color,
    )


def _first_number(*values):
    """The first value that reads as a number (the last is the default)."""
    for value in values[:-1]:
        number = coerce_numeric(value)
        if number is not None:
            return number
    return values[-1]


def meter_draws(meter, bounds_source):
    """False for ``"meter": false``; True for an enabled meter (``true`` or an
    object), and for any other value when the surrounding adjust declares
    both bounds (``_both_bounds``)."""
    if meter is False:
        return False
    if meter is True or isinstance(meter, dict):
        return True
    return _both_bounds(bounds_source)


def _both_bounds(bounds_source):
    """True when the surrounding adjust declares a numeric min and max."""
    bounds = bounds_source if isinstance(bounds_source, dict) else {}
    return (
        coerce_numeric(bounds.get("min")) is not None
        and coerce_numeric(bounds.get("max")) is not None
    )


def _threshold_color(thresholds, value):
    """The color of the highest threshold ``value`` reaches (the first of
    equal ones), or None."""
    if not isinstance(thresholds, list):
        return None
    best = None
    for above, color in _thresholds_reached(thresholds, value):
        if best is None or above > best[0]:
            best = (above, color)
    return best[1] if best else None


def _thresholds_reached(thresholds, value):
    """``(above, color)`` for each threshold entry ``value`` reaches, in
    order. Entries with no color or no numeric ``above`` count for nothing."""
    for rule in thresholds:
        if not isinstance(rule, dict) or not rule.get("color"):
            continue
        above = coerce_numeric(rule.get("above"))
        if above is None or value < above:
            continue
        yield above, rule["color"]
