"""
How many decimal places a live value shows, and the value written with them:
the touch panel's Shown decimals (``display_decimals``), on a key, a touch
strip zone, an info screen item and a dial readout.

A device float arrives at full width, so a float32 reading of 0.06 comes
across as 0.06000000238418579; ``display_decimals`` rounds it, as it does on
a panel label. Only a number is rounded: text (a firmware version "2.10", a
source name) is written as it is, and so is a value with no decimals set.

Read as the panel reads it (``boundedNumber`` in its
``modules/project_values.js``, ``printedValue`` in ``modules/label.js``),
held to both by tests/test_streamdeck_reads_as_the_panel.py, which runs them
under node beside this:

- a count is what JavaScript's ``Number()`` reads (a boolean as 1 or 0, text
  trimmed, a blank as 0), rounded to a whole one as ``Math.round`` rounds
  (a half up), then held to the schema's range, 0 to 20; none written, and
  one that reads as no finite number, is none;
- a number is written as ``toFixed`` writes it: rounded on its exact value,
  a half away from zero.
"""

import math
from decimal import ROUND_HALF_UP, Context, Decimal

from .conditions import value_words
from .press_timing import text_number

#: The range a count is held to: the project schema's for a panel element.
DECIMALS_MIN = 0
DECIMALS_MAX = 20

# toFixed writes a number this large or larger as its words instead.
_FIXED_LIMIT = 1e21
# Enough digits for the largest number toFixed writes at the most places.
_FIXED_CONTEXT = Context(prec=60)


def _js_number(raw):
    """What JavaScript's ``Number()`` reads a value as, or None where it
    reads none: a boolean as 1 or 0, a number as itself, text trimmed (a
    blank is 0, ``Infinity`` is infinite). A list or a map reads as none."""
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, (int, float)):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return 0
    if text.lstrip("+-") == "Infinity":
        return -math.inf if text.startswith("-") else math.inf
    return text_number(text)


def _js_round(number):
    """``Math.round``: to the nearest whole number, a half up."""
    whole = math.floor(number)
    return whole + 1 if number - whole >= 0.5 else whole


def display_decimals(raw):
    """A live value's decimal count from its ``display_decimals``, or None to
    write the value as it is reported."""
    if raw is None:
        return None
    number = _js_number(raw)
    try:
        number = None if number is None else float(number)
    except OverflowError:  # a whole number too large to be a float
        return None
    if number is None or not math.isfinite(number):
        return None
    return int(max(DECIMALS_MIN, min(DECIMALS_MAX, _js_round(number))))


def _fixed(number, places):
    """``number.toFixed(places)``."""
    if abs(number) >= _FIXED_LIMIT:
        return value_words(number)
    step = Decimal(1).scaleb(-places)
    text = format(Decimal(abs(number)).quantize(step, ROUND_HALF_UP, _FIXED_CONTEXT), "f")
    return "-" + text if number < 0 else text


def printed_value(value, places):
    """A live value as a panel label writes it: a finite number at ``places``
    decimals when that is set, anything else in its words (``value_words``)."""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if places is None or not is_number or not math.isfinite(value):
        return value_words(value)
    return _fixed(value, places)
