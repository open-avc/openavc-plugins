"""
Stream Deck: OpenAVC's Stream Deck view previews a deck as the deck runs it.

The Programmer's Stream Deck view works out from a deck's settings what the
deck will do, to draw it and to fill its editors: which entry a key runs on
each page, which keys are locked and how many pages there are, whether the
info screen and the touch strip show the clock, the deck's brightness, its idle dim and each
auto-brightness rule's level, whether a meter draws and over what range,
where each touch strip zone sits and the zones a dial gives the strip, the
serial a virtual deck runs under, the address a network deck is known by,
and the action types a key may run. It does that with its own copies of the
plugin's readers, in TypeScript.

``tests/fixtures/streamdeck_preview_cases.json`` holds those settings and
the deck's answer to each. The first test here asks the plugin's readers
every case. Its twin in the openavc repo,
``openavc/web/programmer/src/components/plugins/surface/streamdeckPreview.parity.test.ts``,
asks the view's copies the same cases from the copy at openavc's
``tests/fixtures/streamdeck_preview_cases.json``, and the second test here
holds that copy to this file byte for byte.

When a reader changes an answer, write the new answers with
``python tests/test_streamdeck_preview_cases.py --regen``, copy the file to
the openavc repo, and change the view's copy until its test passes.

The second test needs an OpenAVC checkout (found the way ``_platform_root.py``
describes) and skips without one; the first needs nothing but the plugin.

Run from the openavc-plugins root:
pytest tests/test_streamdeck_preview_cases.py -v
"""

import json
import sys
from pathlib import Path

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _platform_root import platform_root  # noqa: E402
from control_surfaces.streamdeck.brightness import (  # noqa: E402
    base_level, idle_dim_setting, rule_levels,
)
from control_surfaces.streamdeck.conditions import coerce_numeric  # noqa: E402
from control_surfaces.streamdeck.deck_profile import DEFAULT_STRIP_WIDTH  # noqa: E402
from control_surfaces.streamdeck.declared_decks import (  # noqa: E402
    network_deck_entries, virtual_serial,
)
from control_surfaces.streamdeck.dials import dial_entry, dial_zone, lay_out_zones  # noqa: E402
from control_surfaces.streamdeck.key_entries import (  # noqa: E402
    ACTION_KINDS, assignment_for, locked_indexes, slot_number,
)
from control_surfaces.streamdeck.looks import meter_bounds, meter_draws  # noqa: E402
from control_surfaces.streamdeck.pages import page_count, page_number  # noqa: E402
from control_surfaces.streamdeck.screens import info_idle_mode, strip_idle_mode  # noqa: E402

CASES = Path(__file__).resolve().parent / "fixtures" / "streamdeck_preview_cases.json"


def _number(value):
    """A reader's number as the case file writes it: a boolean read as a
    number is the number it stands for."""
    return int(value) if isinstance(value, bool) else value


def _label(entry):
    """Which entry a key runs, by the label each case gives its entries."""
    return None if entry is None else entry.get("label")


def _trimmed(zone):
    """A zone without the fields it leaves empty (None or ""), which the
    deck reads the same as fields left out."""
    return {k: v for k, v in zone.items() if v is not None and v != ""}


def _keys(case):
    view = case["view"]
    pages = page_count(view)
    return {
        "page_count": pages,
        "locked": sorted(locked_indexes(view)),
        "runs": [
            [_label(assignment_for(view, page, key)) for key in range(case["key_count"])]
            for page in range(pages + 1)
        ],
    }


def _idle_dim(case):
    setting = idle_dim_setting(case["idle_dim"])
    return {"setting": None if setting is None else [_number(n) for n in setting]}


def _meter(case):
    meter, bounds = case["meter"], case["bounds"]
    return {
        "draws": meter_draws(meter, bounds),
        "range": [_number(n) for n in meter_bounds(meter, bounds)],
    }


def _zones(case):
    zones = lay_out_zones(case["view"], lambda: case["dial_count"], case["width"])
    return {"zones": [[zone["x"], zone["w"]] for zone in zones]}


def _dial_zones(case):
    view = case["view"]
    return {
        "zones": [
            _trimmed(dial_zone(dial_entry(view, i) or {})) for i in range(case["dial_count"])
        ],
    }


def _network_key(case):
    decks = network_deck_entries([case["entry"]])
    return {"key": decks[0]["key"] if decks else None}


# Each section of the case file: the reader that answers a case, from the
# case's own fields, as the fields it adds.
SECTIONS = {
    "numbers": lambda c: {"number": _number(coerce_numeric(c["value"]))},
    "slots": lambda c: {"slot": slot_number(c["value"])},
    "pages": lambda c: {"page": page_number(c["value"])},
    "keys": _keys,
    "info_screens": lambda c: {"idle": info_idle_mode(c["info"])},
    "strip_screens": lambda c: {"idle": strip_idle_mode(c["view"])},
    "base_levels": lambda c: {"level": base_level(c["config"], c["serial"])},
    "idle_dims": _idle_dim,
    "auto_brightness": lambda c: {
        "levels": [_number(level) for _, level in rule_levels(c["rules"])],
    },
    "meters": _meter,
    "zones": _zones,
    "dial_zones": _dial_zones,
    "virtual_serials": lambda c: {"serial": virtual_serial(c["entry"])},
    "network_keys": _network_key,
}


def _settings(case, answer):
    """A case without the fields its answer fills."""
    return {k: v for k, v in case.items() if k not in answer}


def _answered(corpus):
    """The corpus with every answer written by the plugin's readers."""
    out = dict(corpus)
    out["action_kinds"] = list(ACTION_KINDS)
    out["strip_width"] = DEFAULT_STRIP_WIDTH
    for section, read in SECTIONS.items():
        cases = []
        for case in corpus[section]:
            answer = read(case)
            cases.append({**_settings(case, answer), **answer})
        out[section] = cases
    return out


def _dump(corpus):
    """The case file's text: one case to a line, so a changed answer is a
    changed line."""
    lines = []
    for key, value in corpus.items():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            rows = ",\n".join(f"    {json.dumps(case, ensure_ascii=False)}" for case in value)
            lines.append(f"  {json.dumps(key)}: [\n{rows}\n  ]")
        else:
            lines.append(f"  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def _corpus():
    return json.loads(CASES.read_text(encoding="utf-8"))


def _cases():
    corpus = _corpus()
    for section in SECTIONS:
        for case in corpus[section]:
            name = case.get("name", json.dumps(case.get("value", case.get("entry"))))
            yield pytest.param(section, case, id=f"{section}: {name}")


@pytest.mark.parametrize("section, case", list(_cases()))
def test_each_case_is_the_decks_answer(section, case):
    answer = SECTIONS[section](case)
    assert {k: case.get(k) for k in answer} == answer, (
        "The plugin's readers answer this case differently. Write the new "
        "answers with `python tests/test_streamdeck_preview_cases.py --regen`, "
        "copy the file to openavc's tests/fixtures/, and change the Stream Deck "
        "view's copy of the reader until its test passes."
    )


def test_the_lists_are_the_decks():
    corpus = _corpus()
    assert corpus["action_kinds"] == list(ACTION_KINDS)
    assert corpus["strip_width"] == DEFAULT_STRIP_WIDTH


def test_openavc_holds_the_same_cases():
    root = platform_root()
    if root is None:
        pytest.skip("no OpenAVC checkout beside this one")
    twin = root / "tests" / "fixtures" / CASES.name
    assert twin.exists() and twin.read_bytes() == CASES.read_bytes(), (
        f"Copy {CASES} to {twin}: the Stream Deck view's test reads the cases "
        "there, so it is not checking the deck's answers until the two match."
    )


if __name__ == "__main__":
    if sys.argv[1:] != ["--regen"]:
        sys.exit("usage: python tests/test_streamdeck_preview_cases.py --regen")
    CASES.write_text(_dump(_answered(_corpus())), encoding="utf-8", newline="\n")
    print(f"wrote {CASES}")
