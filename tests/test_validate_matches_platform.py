"""validate.py judges a plugin by OpenAVC's own rules, and its two small
copies of platform rules agree with the platform.

The rules for what a plugin declares are the platform's modules, vendored
into scripts/_vendor/. CI's ``scripts/vendor_platform_rules.py --check``
compares them with the platform on GitHub; the first test here compares them
with the platform checkout these tests run beside, so a rule changed in a
paired worktree fails here before either side lands.

validate.py still keeps three copies of a platform rule that lives outside
the vendored modules: which dependency strings the installer takes
(``is_safe_requirement``), which settings field holds a login (``is_login``),
and which types a settings field may declare (``VALID_CONFIG_TYPES``). Each is
compared with the platform's: the first two on the same cases, the third with
the platform's table of field types.

The Stream Deck keeps a copy of the platform's condition rule too
(``control_surfaces/streamdeck/conditions.py``), held here to the platform's
own cases, read from the checkout beside this one, in both of the platform's
modes: a key's visible_when shows or hides, and a page or brightness rule
acts. Its operator spellings, its two modes and its words for true and false
are the platform's. One value compares with another as on the platform, over
the ``cases`` of ``tests/fixtures/condition_parity_cases.json`` and a sweep
of every operator over a pool of values; a value that names a key
(``$var.wanted``) is read as the platform reads one, and a condition reads
the keys the platform says it reads, over
``tests/fixtures/condition_reference_cases.json``; and a block of conditions
(both groups, or a key beside a group) holds when every part present holds,
over the corpus's ``blocks``.

It keeps a copy of the touch panel's press timings as well
(``control_surfaces/streamdeck/press_timing.py``): the defaults are the
schema's, and every timing reads on a deck as the panel's own ``pressTiming``
reads it, run under node, so a key held on a deck repeats and turns into a
long press when the same key on a panel does.

They need an OpenAVC checkout (found the way ``_platform_root.py`` describes)
and skip without one. CI runs them on a fresh clone of the platform, where that
skip fails the run (tests/conftest.py).
"""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _platform_root import add_platform_to_path  # noqa: E402

PLATFORM_ROOT = add_platform_to_path()

REPO_ROOT = Path(__file__).resolve().parents[1]
for path in (REPO_ROOT, REPO_ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

try:
    from openavc.core import condition_eval, plugin_wheels
    from openavc.core.plugin_config import FIELD_TYPES
    from openavc.core.project_loader import UIElement
    from openavc.drivers import truth_words
    from openavc.drivers.spec import is_secret_setting
except ModuleNotFoundError:
    pytest.skip("openavc repo not available as sibling directory", allow_module_level=True)

import validate  # noqa: E402
import vendor_platform_rules  # noqa: E402
from control_surfaces.streamdeck import conditions as deck_conditions  # noqa: E402
from control_surfaces.streamdeck import press_timing as deck_press_timing  # noqa: E402


def test_the_vendored_rules_are_the_platforms():
    expected = vendor_platform_rules.expected_files(
        lambda source_path: (PLATFORM_ROOT / source_path).read_bytes())
    assert vendor_platform_rules.drift(expected) == [], (
        "regenerate with: python scripts/vendor_platform_rules.py --openavc <platform checkout>")


def test_vcs_prefixes():
    assert validate._VCS_PREFIXES == plugin_wheels._VCS_PREFIXES


@pytest.mark.parametrize("req", [
    "pkg", "Pkg", "pkg>=1.0", "pkg[extra]", 'pkg; sys_platform=="win32"', "  pkg  ",
    "", "   ", "-r requirements.txt", "--index-url=https://x", "./local", ".hidden",
    "/abs/path", "\\windows\\path", "http://example.com/pkg.tar.gz", "file:///tmp/pkg",
    "pkg @ https://example.com/pkg.whl", "pkg@1", "git+https://example.com/repo",
    "GIT+https://example.com/repo", "hg+x", "svn+x", "bzr+x", "_private", "~tilde",
])
def test_a_dependency_is_safe_on_both_sides(req):
    assert validate.is_safe_requirement(req) is plugin_wheels._is_safe_requirement(req)


@pytest.mark.parametrize("name, definition", [
    ("password", {"type": "string"}),
    ("password", None),
    ("key", {"type": "string", "secret": True}),
    ("key", {"type": "string", "secret": "true"}),
    ("key", {"type": "string", "secret": 1}),
    ("key", {"type": "string", "secret": False}),
    ("pin", {"type": "password"}),
    ("host", {"type": "string"}),
    ("host", "string"),
    ("Password", {"type": "string"}),
])
def test_a_login_field_is_one_on_both_sides(name, definition):
    assert validate.is_login(name, definition) is is_secret_setting(name, definition)


def test_a_settings_field_type_is_one_the_platform_knows():
    assert validate.VALID_CONFIG_TYPES == set(FIELD_TYPES)


def test_a_deck_takes_every_operator_spelling_the_platform_takes():
    assert deck_conditions.OPERATOR_ALIASES == condition_eval.OPERATOR_ALIASES
    assert deck_conditions.KNOWN_OPERATORS == (
        set(condition_eval.OPERATORS) | set(condition_eval.OPERATOR_ALIASES)
    )


_TIMINGS = ("hold_repeat_ms", "hold_threshold_ms")
_ABSENT = "<absent>"
#: Timings as a config may hold them: numbers, the blanks, text in every
#: form JavaScript's Number() reads (and some it does not), and values that
#: are no number at all.
_TIMING_CASES = [
    _ABSENT, None, 0, -0.0, 150, 150.5, 2500, -5, True, False, [300], [], {"ms": 300},
    "", " ", "300", " 300 ", "+5", "-5", ".5", "5.", "1e3", "1E+3", ".5e1", "00010",
    "0x10", "0X1f", "0o17", "0b11", "-0x10", "0x1g", "1_000", "abc", "nan",
    "Infinity", "-Infinity", "1e999", "0x" + "f" * 300,
]

_PANEL_TIMINGS_SCRIPT = """
const { pressTiming } = await import(process.argv[1]);
const cases = JSON.parse(process.argv[2]);
const out = {};
for (const field of JSON.parse(process.argv[3])) {
    out[field] = cases.map((raw) => pressTiming(raw === '<absent>' ? undefined : raw, field));
}
console.log(JSON.stringify(out));
"""


def _panel_timings():
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    module = PLATFORM_ROOT / "openavc" / "web" / "panel" / "modules" / "project_values.js"
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", _PANEL_TIMINGS_SCRIPT, module.as_uri(),
         json.dumps(_TIMING_CASES), json.dumps(_TIMINGS)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_deck_key_falls_back_to_the_panels_press_timings():
    declared = UIElement.KEY_DEFAULTS["bindings"]
    assert deck_press_timing.PRESS_TIMING_DEFAULTS == {
        field: declared[f"do.press.{field}"] for field in _TIMINGS
    }


def test_a_deck_key_reads_each_timing_the_way_the_panel_does():
    panel = _panel_timings()
    for field in _TIMINGS:
        deck = [
            deck_press_timing.press_ms(None if raw == _ABSENT else raw, field)
            for raw in _TIMING_CASES
        ]
        assert deck == panel[field], f"{field} over {_TIMING_CASES}"


# ──── one value compared with another ────

#: The two ways a reader answers a reading that has not arrived, by the
#: platform's own names: a reader that acts makes no decision on it (a deck's
#: page and brightness rules), one that shows or hides reads it as unequal to
#: every value (a key's visible_when).
_MODES = tuple(condition_eval.MODES)


def _platform_corpus(name):
    corpus = PLATFORM_ROOT / "tests" / "fixtures" / name
    return json.loads(corpus.read_text(encoding="utf-8"))


def _platform_answer(case, mode):
    """The platform's answer for one case in one mode: ``surface`` where the
    case gives one apart, for a reader that shows or hides."""
    if mode == condition_eval.SURFACE:
        return case.get("surface", case["expected"])
    return case["expected"]


def _deck_compares(op, actual, target, mode):
    """The deck's answer, or ``"error"`` for an operator it refuses."""
    try:
        return deck_conditions.eval_operator(op, actual, target, mode)
    except ValueError:
        return "error"


def test_a_deck_has_the_platforms_two_modes():
    assert deck_conditions.MODES == condition_eval.MODES
    assert (deck_conditions.DECIDE, deck_conditions.SURFACE) == (
        condition_eval.DECIDE, condition_eval.SURFACE)


def test_a_deck_reads_the_platforms_words_for_true_and_false():
    assert deck_conditions.TRUE_WORDS == truth_words.TRUE_WORDS
    assert deck_conditions.FALSE_WORDS == truth_words.FALSE_WORDS


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "case", _platform_corpus("condition_parity_cases.json")["cases"], ids=lambda c: c["name"])
def test_a_deck_compares_a_reading_as_the_platform_does(case, mode):
    assert _deck_compares(case["op"], case["actual"], case["target"], mode) == (
        _platform_answer(case, mode))


#: Values a reading or an authored value may be, for the sweep below: every
#: kind the rule reads apart (a boolean, a whole and a fractional number, a
#: number as text in each spelling, the words for true and false in other
#: cases and padded, text that is no number to the platform, a float that is
#: no finite number, a list and a map).
_SWEEP_VALUES = [
    None, True, False, 0, 1, 2, -1, 0.5, 1.0, 1.5, 1e300, float("inf"), float("nan"),
    "", " ", "0", "00", "1", "01", "2", "1.0", "1.50", " 5 ", "5", "+5", ".5", "5.",
    "1e3", "1_000", "0x10", "inf", "nan", "abc", "a", "b", "ON", "on", " on ", "Off",
    "yes", "No", "TRUE", "false", "enabled", "Disabled", "standby", "$var.x", [1], {},
]
_SWEEP_OPERATORS = [*condition_eval.OPERATORS, *condition_eval.OPERATOR_ALIASES, "bogus", "EQ"]


@pytest.mark.parametrize("mode", _MODES)
def test_a_deck_compares_every_pair_of_values_as_the_platform_does(mode):
    """Past the corpus: every operator over every pair of a pool of values,
    the deck's answer (or its refusal) against the platform's."""
    def platform(op, actual, target):
        try:
            return condition_eval.eval_operator(op, actual, target, mode)
        except condition_eval.UnknownOperator:
            return "error"

    apart = [
        (op, actual, target)
        for op in _SWEEP_OPERATORS
        for actual in _SWEEP_VALUES
        for target in _SWEEP_VALUES
        if _deck_compares(op, actual, target, mode) != platform(op, actual, target)
    ]
    assert apart == []


def _reading_condition(op, value):
    return {"key": "device.acme.reading", "operator": op, "value": value}


def _deck_judges(condition, state, mode):
    """The deck's answer for one condition over ``state``, and what it logged."""
    logged = []

    async def state_get(key):
        return state.get(key)

    answer = asyncio.run(deck_conditions.eval_condition(
        condition, state_get, lambda message, **_k: logged.append(message), mode))
    return answer, logged


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "case", _platform_corpus("condition_reference_cases.json")["cases"], ids=lambda c: c["name"])
def test_a_deck_compares_with_the_key_a_value_names_as_the_platform_does(case, mode):
    """A value that names a key (``$var.wanted``) is compared with what that
    key holds; one with no value is a reading that has not arrived."""
    state = {**case["state"], "device.acme.reading": case["actual"]}
    answer, logged = _deck_judges(_reading_condition(case["op"], case["value"]), state, mode)
    expected = _platform_answer(case, mode)
    if expected == "error":
        # An operator nobody knows: the key stays hidden and the rule never
        # matches, and the deck says why at debug.
        assert (answer, len(logged)) == (False, 1)
    else:
        assert (answer, logged) == (expected, [])


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "case",
    [c for c in _platform_corpus("condition_reference_cases.json")["cases"] if c["expected"] == "error"],
    ids=lambda c: c["name"])
def test_a_deck_refuses_an_unknown_operator_against_a_named_key(case, mode):
    async def read(key):
        return case["state"].get(key)

    target = asyncio.run(deck_conditions.read_value(case["value"], read))
    with pytest.raises(ValueError):
        deck_conditions.eval_operator(case["op"], case["actual"], target, mode)


@pytest.mark.parametrize(
    "case", _platform_corpus("condition_reference_cases.json")["reads"], ids=lambda c: c["name"])
def test_a_deck_watches_the_keys_a_condition_reads_as_the_platform_does(case):
    assert deck_conditions.condition_state_keys(case["condition"]) == case["expected"]


# ──── a block of conditions ────


def _deck_reads(case, mode):
    """The deck's answer for one of the platform's blocks."""
    answer, _logged = _deck_judges(case["block"], case["state"], mode)
    return answer


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "case", _platform_corpus("condition_parity_cases.json")["blocks"], ids=lambda c: c["name"])
def test_a_deck_reads_a_block_of_conditions_as_the_platform_does(case, mode):
    """What a key's visible_when shows (the surface mode), and what a page or
    brightness rule acts on (the deciding one)."""
    assert _deck_reads(case, mode) is _platform_answer(case, mode)
