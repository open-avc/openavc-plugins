"""
The condition rule a deck's ``visible_when``, ``auto_page`` and
``auto_brightness`` entries are judged by. A condition is one
``{key, operator, value}`` test, or a block with an ``all`` group, an
``any`` group or both, with or without a key of its own beside them. A block
holds when every part present holds: its own key's comparison, each
condition in ``all`` and at least one in ``any``. A group counts when it is
a list holding a condition; anything else in it is passed over, and a group
with none asks nothing, so ``{all: []}`` alone is a condition with no key,
which is false. That is the platform's ``block_holds``. A condition inside a
group may itself be a block, read the same way at any depth, which the
platform's readers do not take.

A copy of the platform's rule (openavc/core/condition_eval.py), kept here so
the plugin does not reach into platform internals, and held to the
platform's own cases (its ``tests/fixtures/condition_parity_cases.json`` and
``condition_reference_cases.json``) in both modes by
tests/test_validate_matches_platform.py. One value compares with another
in this order:

- a reading that has not arrived (None) is never equal; what it does to not
  equal is the reader's mode (``MODES``): a key's ``visible_when`` shows or
  hides, so a key shown while the power is not on shows before the device
  reports, and a page or brightness rule acts, so it waits for the device;
- an authored None compares with nothing (``falsy`` is the operator for an
  unset value);
- a boolean on either side compares both as booleans (``read_truth``: the
  words in ``TRUE_WORDS`` and ``FALSE_WORDS``, trimmed and in any case, and a
  number by value, non-zero true);
- values of different types compare as numbers when both read as one
  (``as_number``: trimmed digits, a sign, a point, an exponent; never
  "1_000", "inf" or "nan", which compare as text);
- two words compare apart from case;
- a key's named states are read in one order (``match_key``): the exact
  name, then one apart from case, then one the reading equals as a boolean
  or number.

The same rule reads what a key draws, as on a touch panel, held to the
platform's cases by tests/test_streamdeck_reads_as_the_panel.py: the state a
key's named states pick, whether its two-state look is active and whether
its toggle is on (``same_value``), and a value spelled as the panel spells it
(``value_words``).

A condition's value that names a key (``$var.wanted``) is compared with what
that key holds (``read_value``), one with no value being a reading that has
not arrived (``NOT_ARRIVED``), and that key is one the condition reads
(``condition_state_keys``), so a change to it redraws a key and re-judges a
rule.

Also here: ``coerce_numeric``, the reading of a number a deck's settings
hold (a level, a dial's step, a fader's bounds), which a reading is not read
by.
"""

import math
import operator
import re
from decimal import Decimal

#: A reader that acts (a deck's ``auto_page`` and ``auto_brightness``) makes
#: no decision on a reading that has not arrived: never equal, never not
#: equal. The default.
DECIDE = "decide"
#: A reader that shows or hides (a key's ``visible_when``) reads one as
#: unequal to every value.
SURFACE = "surface"
#: Whether a reading that has not arrived holds ``ne``, by mode.
MODES = {DECIDE: False, SURFACE: True}

#: The operators a condition may name, by their own names.
OPERATORS = ("eq", "ne", "gt", "lt", "gte", "lte", "truthy", "falsy")

#: The operators that read no value: whether the reading holds one at all.
VALUELESS_OPERATORS = ("truthy", "falsy")

OPERATOR_ALIASES = {
    "equals": "eq", "not_equals": "ne", "==": "eq", "!=": "ne",
    ">": "gt", "<": "lt", ">=": "gte", "<=": "lte",
    "equal": "eq", "not_equal": "ne", "greater_than": "gt", "less_than": "lt",
    "greater_or_equal": "gte", "less_or_equal": "lte",
}

# Every operator name a condition may use, the aliases included.
KNOWN_OPERATORS = frozenset(OPERATORS) | frozenset(OPERATOR_ALIASES)

#: The words that mean true, trimmed and in any case.
TRUE_WORDS = ("on", "true", "yes", "enabled")
#: The words that mean false, trimmed and in any case.
FALSE_WORDS = ("off", "false", "no", "disabled")

#: A number written as text: digits with a sign, a point and an exponent, each
#: optional, read trimmed.
_NUMBER_TEXT = re.compile(r"^[+-]?(\d+(?:\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def coerce_numeric(value):
    """A number, or text that reads as one, as a finite number; anything
    else None, "nan" and "inf" included. How a deck's settings read a number,
    and the config check with them; a condition reads one as ``as_number``
    does."""
    if isinstance(value, (int, float)):
        number = value
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
    else:
        return None
    if isinstance(number, float) and not math.isfinite(number):
        return None
    return number


def as_number(value):
    """A reading or an authored value as a finite number to compare, or None:
    a number, or text written as one; never a boolean."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and _NUMBER_TEXT.match(value.strip()):
        number = float(value.strip())
    else:
        return None
    return number if math.isfinite(number) else None


def read_truth(value):
    """A value read as true or false, or None when it is neither: a boolean
    is itself, a word on ``TRUE_WORDS`` or ``FALSE_WORDS`` says what it says,
    and a number is true when it is not zero."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        word = value.strip().lower()
        if word in TRUE_WORDS:
            return True
        if word in FALSE_WORDS:
            return False
    number = as_number(value)
    return None if number is None else number != 0


def canonical_operator(op):
    """``op``'s own name (``OPERATORS``): itself, or the one its alias names.
    None for anything else, a name in another case and one that is not text
    included."""
    if not isinstance(op, str):
        return None
    canonical = OPERATOR_ALIASES.get(op, op)
    return canonical if canonical in OPERATORS else None


class _NotArrived:
    """The type of ``NOT_ARRIVED``: one value, which prints as its name."""

    __slots__ = ()

    def __repr__(self):
        return "NOT_ARRIVED"


#: What a condition's value reads as when the key it names holds nothing
#: (``read_value``): a reading that has not arrived, on the authored side.
#: Never equal, never ordered, and not equal only in the surface mode.
NOT_ARRIVED = _NotArrived()


def _booleans_equal(actual, target):
    """Equal as booleans, when one side is a boolean and both read as one."""
    if not (isinstance(actual, bool) or isinstance(target, bool)):
        return None
    a_bool, t_bool = read_truth(actual), read_truth(target)
    return None if a_bool is None or t_bool is None else a_bool == t_bool


def _numbers_equal(actual, target):
    """Equal as numbers, when their types differ and both read as one."""
    if type(actual) is type(target):
        return None
    a_num, t_num = as_number(actual), as_number(target)
    return None if a_num is None or t_num is None else a_num == t_num


def _words_equal(actual, target):
    """Two words apart from case; anything else as given."""
    if isinstance(actual, str) and isinstance(target, str):
        return actual.casefold() == target.casefold()
    return bool(actual == target)


def _same(actual, target):
    """Whether two values, neither of them None, are equal: as booleans, else
    as numbers, else as words."""
    for reading in (_booleans_equal, _numbers_equal):
        answer = reading(actual, target)
        if answer is not None:
            return answer
    return _words_equal(actual, target)


def _equality(op, actual, target, mode):
    """eq / ne. An authored None compares with nothing; a reading that has
    not arrived is never equal, and not equal only to a reader that shows or
    hides."""
    if target is None:
        return False
    if actual is None:
        return op == "ne" and MODES[mode]
    return _same(actual, target) == (op == "eq")


def _order_number(value):
    """A value as a number to put in order: ``as_number``'s reading, and a
    boolean as 1 or 0."""
    return int(value) if isinstance(value, bool) else as_number(value)


def _ordering(compare, actual, target):
    """gt / lt / gte / lte: never a match against None; as numbers when both
    read as one, else two words as text, else no match."""
    if actual is None or target is None:
        return False
    a_num, t_num = _order_number(actual), _order_number(target)
    if a_num is not None and t_num is not None:
        return compare(a_num, t_num)
    return isinstance(actual, str) and isinstance(target, str) and compare(actual, target)


_ORDERINGS = {"gt": operator.gt, "lt": operator.lt, "gte": operator.ge, "lte": operator.le}


def eval_operator(op, actual, target, mode=DECIDE):
    """Whether ``actual op target`` holds, for a reader in ``mode``
    (``MODES``). A ``target`` of ``NOT_ARRIVED`` is a reading that has not
    arrived.

    Raises ValueError on an operator nobody knows, or one that is not text
    (callers treat that as no match).
    """
    canonical = canonical_operator(op)
    if canonical is None:
        raise ValueError(f"Unknown condition operator: {op!r}")
    if canonical in VALUELESS_OPERATORS:
        return bool(actual) == (canonical == "truthy")
    if target is NOT_ARRIVED:
        return canonical == "ne" and MODES[mode]
    if canonical in _ORDERINGS:
        return _ordering(_ORDERINGS[canonical], actual, target)
    return _equality(canonical, actual, target, mode)


def same_value(actual, target):
    """Whether a reading equals an authored value: ``eq`` under the rule,
    the same in both modes. How a key's two-state look and its toggle are
    read."""
    return eval_operator("eq", actual, target)


def value_words(value):
    """A value as the touch panel spells it, so a state name and a live value
    read the same on a deck: a boolean is "true", and a float is written as
    JavaScript's ``String()`` writes a number (``_number_words``: 1.0 is "1",
    0.00001 is "0.00001", 1e21 is "1e+21")."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _number_words(value)
    return str(value)


def _number_words(number):
    """``String(number)`` in JavaScript: the shortest digits that read back
    as the number (``repr`` finds the same ones), written with a point from
    1e-7 up to 1e21 and with an exponent outside that. A float that is no
    finite number keeps Python's "inf", "-inf" and "nan": no JSON carries one
    to the panel, and a driver's value map names one that way."""
    if not math.isfinite(number):
        return str(number)
    if number == 0:
        return "0"
    _sign, digit_tuple, exponent = Decimal(repr(abs(number))).as_tuple()
    whole = "".join(map(str, digit_tuple))
    digits = whole.rstrip("0")
    point = len(whole) + int(exponent)  # the number is 0.<digits> x 10**point
    sign = "-" if number < 0 else ""
    if len(digits) <= point <= 21:
        return sign + digits + "0" * (point - len(digits))
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * -point + digits
    power = point - 1
    mantissa = digits if len(digits) == 1 else digits[0] + "." + digits[1:]
    return f"{sign}{mantissa}e{'+' if power >= 0 else '-'}{abs(power)}"


def match_key(keys, reading):
    """The key of an authored map (a key's named states) that ``reading``
    picks, or None: the exact key first (the reading's ``value_words``), then
    one apart from case, then one the reading equals as a boolean or number
    (``same_value``). Where several keys in one tier match, the first in code
    point order. A reading that has not arrived picks none."""
    if reading is None:
        return None
    candidates = [key for key in keys if key is not None]
    words = value_words(reading)
    tiers = (
        lambda key: value_words(key) == words,
        lambda key: value_words(key).casefold() == words.casefold(),
        lambda key: same_value(reading, key),
    )
    for matches in tiers:
        found = sorted((key for key in candidates if matches(key)), key=value_words)
        if found:
            return found[0]
    return None


def referenced_key(value):
    """The key a condition's value names (``$var.wanted`` names
    ``var.wanted``), or None for a value compared as written: anything but
    text that starts with ``$``. A ``$`` alone names the empty key, which
    never has a value."""
    return value[1:] if isinstance(value, str) and value.startswith("$") else None


async def read_value(value, state_get):
    """A condition's value as ``eval_operator`` compares it: as written, or
    for one that names a key, what that key holds through ``state_get``, and
    ``NOT_ARRIVED`` when it holds nothing. A value is read once: text the key
    holds that starts with ``$`` is compared as that text."""
    named = referenced_key(value)
    if named is None:
        return value
    target = await state_get(named)
    return NOT_ARRIVED if target is None else target


def condition_state_keys(cond):
    """Every state key a condition reads, through ``all`` and ``any`` at any
    depth, in the order they appear: each condition's key, then the key its
    value names."""
    keys = []
    if not isinstance(cond, dict):
        return keys
    for group in ("all", "any"):
        sub = cond.get(group)
        if isinstance(sub, list):
            for child in sub:
                keys.extend(condition_state_keys(child))
    key = cond.get("key")
    if key:
        keys.append(key)
    named = referenced_key(cond.get("value"))
    if named and named not in keys:
        keys.append(named)
    return keys


async def _all_true(children, state_get, log, mode):
    for child in children:
        if not await eval_condition(child, state_get, log, mode):
            return False
    return True


async def _any_true(children, state_get, log, mode):
    for child in children:
        if await eval_condition(child, state_get, log, mode):
            return True
    return False


#: A block's groups, in the order they are read: ``all`` holds when every
#: condition in it does, ``any`` when at least one does.
_GROUPS = (("all", _all_true), ("any", _any_true))


def _group_conditions(group):
    """The conditions in one group: the objects in it, when it is a list."""
    if not isinstance(group, list):
        return []
    return [child for child in group if isinstance(child, dict)]


def reads_operator(cond):
    """True when judging a condition object compares its own key, the only
    time its ``operator`` is read: it names one (anything but nothing,
    empty, 0 or false). The config check asks this too."""
    return bool(cond.get("key"))


async def _key_holds(cond, state_get, log, mode):
    """Whether a condition's own key compares as it says. No key is false; an
    operator nobody knows is false and goes to ``log`` at debug."""
    if not reads_operator(cond):
        return False
    key = cond.get("key")
    actual = await state_get(key)
    target = await read_value(cond.get("value"), state_get)
    try:
        return eval_operator(cond.get("operator", "eq"), actual, target, mode)
    except ValueError:
        log(f"Ignoring unknown condition operator {cond.get('operator')!r}", level="debug")
        return False


async def eval_condition(cond, state_get, log, mode=DECIDE):
    """Whether a condition holds for a reader in ``mode`` (``MODES``),
    reading state through ``state_get``: every part present (the module
    docstring). Not a condition at all is false."""
    if not isinstance(cond, dict):
        return False
    groups = [
        (combine, children)
        for name, combine in _GROUPS
        if (children := _group_conditions(cond.get(name)))
    ]
    if not groups:
        return await _key_holds(cond, state_get, log, mode)
    if cond.get("key") not in (None, "") and not await _key_holds(cond, state_get, log, mode):
        return False
    for combine, children in groups:
        if not await combine(children, state_get, log, mode):
            return False
    return True
