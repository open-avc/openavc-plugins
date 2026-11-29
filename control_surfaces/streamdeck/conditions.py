"""
The condition rule a deck's ``visible_when``, ``auto_page`` and
``auto_brightness`` entries are judged by. A condition is one
``{key, operator, value}`` test, or a block with an ``all`` group, an
``any`` group or both, with or without a key of its own beside them. A block
holds when every part present holds: its own key's comparison, each
condition in ``all`` and at least one in ``any``. A group counts when it is
a list holding a condition; anything else in it is passed over, and a group
with none asks nothing, so ``{all: []}`` alone is a condition with no key,
which is false. That is the platform's ``block_holds``, held to the
platform's own cases by tests/test_validate_matches_platform.py. A condition
inside a group may itself be a block, read the same way at any depth, which
the platform's readers do not take.

A copy of the platform's rule (openavc/core/condition_eval.py), kept here so
the plugin does not reach into platform internals. The two differ: the
platform answers false for ``eq`` and ``ne`` when either side is None and
compares two strings ignoring case, where this copy compares None like any
other value and strings exactly. Changing either side changes what a deck
shows.

A condition's value that names a key (``$var.wanted``) is compared with what
that key holds (``referenced_key``), as the platform reads one, and that key
is one the condition reads (``condition_state_keys``), so a change to it
redraws a key and re-judges a rule.

Also here: ``reads_as_on``, the simpler match a toggle key and a feedback
key are read by.
"""

import functools
import operator

OPERATOR_ALIASES = {
    "equals": "eq", "not_equals": "ne", "==": "eq", "!=": "ne",
    ">": "gt", "<": "lt", ">=": "gte", "<=": "lte",
    "equal": "eq", "not_equal": "ne", "greater_than": "gt", "less_than": "lt",
    "greater_or_equal": "gte", "less_or_equal": "lte",
}

# Every operator name a condition may use, the aliases included.
KNOWN_OPERATORS = frozenset(
    {"eq", "ne", "gt", "lt", "gte", "lte", "truthy", "falsy"} | set(OPERATOR_ALIASES)
)

_BOOL_WORDS = {
    "true": True, "1": True, "yes": True, "on": True,
    "false": False, "0": False, "no": False, "off": False,
}


def coerce_numeric(value):
    """A number, or text that reads as one, as a number; anything else None."""
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value)
        except (ValueError, TypeError):
            return None
    return None


def coerce_bool(value):
    """A bool, or a yes/no word in any case, as a bool; anything else None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _BOOL_WORDS.get(value.lower())
    return None


def _both(a, b):
    """The pair, when neither side is None; else None."""
    if a is None or b is None:
        return None
    return a, b


def _as_bools(actual, target):
    """Both sides as bools, when one is a bool and the other reads as one."""
    if isinstance(actual, bool) or isinstance(target, bool):
        return _both(coerce_bool(actual), coerce_bool(target))
    return None


def _as_numbers(actual, target):
    """Both sides as numbers, when their types differ and both read as one."""
    if type(actual) is not type(target):
        return _both(coerce_numeric(actual), coerce_numeric(target))
    return None


def _equality(compare, actual, target):
    """eq / ne: as bools, else as numbers, else as written."""
    pair = _as_bools(actual, target) or _as_numbers(actual, target) or (actual, target)
    return compare(*pair)


def _ordering(compare, actual, target):
    """gt / lt / gte / lte: never a match against None; numbers (or text that
    reads as one) as numbers; anything else as Python orders it, and two
    values it cannot order are no match."""
    if actual is None or target is None:
        return False
    numbers = _both(coerce_numeric(actual), coerce_numeric(target))
    if numbers is not None:
        return compare(*numbers)
    try:
        return compare(actual, target)
    except TypeError:
        return False


_COMPARISONS = {
    "eq": functools.partial(_equality, operator.eq),
    "ne": functools.partial(_equality, operator.ne),
    "gt": functools.partial(_ordering, operator.gt),
    "lt": functools.partial(_ordering, operator.lt),
    "gte": functools.partial(_ordering, operator.ge),
    "lte": functools.partial(_ordering, operator.le),
    "truthy": lambda actual, _target: bool(actual),
    "falsy": lambda actual, _target: not bool(actual),
}


def eval_operator(op, actual, target):
    """Compare a state value with a condition's value.

    Raises ValueError on an unknown operator (callers treat that as no match).
    """
    op = OPERATOR_ALIASES.get(op, op)
    compare = _COMPARISONS.get(op)
    if compare is None:
        raise ValueError(f"Unknown condition operator: {op!r}")
    return compare(actual, target)


def referenced_key(value):
    """The key a condition's value names (``$var.wanted`` names
    ``var.wanted``), or None for a value compared as written: anything but
    text that starts with ``$``. A ``$`` alone names the empty key, which
    never has a value."""
    return value[1:] if isinstance(value, str) and value.startswith("$") else None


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


async def _all_true(children, state_get, log):
    for child in children:
        if not await eval_condition(child, state_get, log):
            return False
    return True


async def _any_true(children, state_get, log):
    for child in children:
        if await eval_condition(child, state_get, log):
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


async def _key_holds(cond, state_get, log):
    """Whether a condition's own key compares as it says. No key is false; an
    unknown operator is false and goes to ``log`` at debug."""
    key = cond.get("key")
    if not key:
        return False
    actual = await state_get(key)
    value = cond.get("value")
    named = referenced_key(value)
    target = value if named is None else await state_get(named)
    try:
        return eval_operator(cond.get("operator", "eq"), actual, target)
    except ValueError:
        log(f"Ignoring unknown condition operator {cond.get('operator')!r}", level="debug")
        return False


async def eval_condition(cond, state_get, log):
    """Whether a condition holds, reading state through ``state_get``: every
    part present (the module docstring). Not a condition at all is false."""
    if not isinstance(cond, dict):
        return False
    groups = [
        (combine, children)
        for name, combine in _GROUPS
        if (children := _group_conditions(cond.get(name)))
    ]
    if not groups:
        return await _key_holds(cond, state_get, log)
    if cond.get("key") not in (None, "") and not await _key_holds(cond, state_get, log):
        return False
    for combine, children in groups:
        if not await combine(children, state_get, log):
            return False
    return True


def reads_as_on(value, expected=None):
    """Whether a toggle key or a feedback key reads as on: its value equals
    ``expected`` as text, ignoring case, or is truthy when nothing is
    expected. A key's ``toggle_value`` and a feedback ``condition.equals``
    are read this way, not by the ``eq`` operator (no numbers, no yes/no)."""
    if expected is None:
        return bool(value)
    return str(value).lower() == str(expected).lower()
