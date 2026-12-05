"""AGENTS.md's Capabilities table says what OpenAVC's capability table says.

The platform's table (``scripts/_vendor/plugin_capabilities.py``, vendored
from OpenAVC) is what every gate reads: which PluginAPI methods each
capability unlocks and which ``PLUGIN_INFO`` fields it permits. The guide's
table keeps its own words and notes, and is held here to the facts: one row
per capability, in the platform's order, each naming exactly the methods and
fields that capability gates.
"""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from _vendor.plugin_capabilities import CAPABILITIES  # noqa: E402

AGENTS = REPO_ROOT / "AGENTS.md"
ROW = re.compile(r"^\| `(\w+)` \| (.*) \|$")
GATED = {m for c in CAPABILITIES for m in c.methods}
FIELDS = {f for c in CAPABILITIES for f in c.fields}


def _rows() -> dict[str, str]:
    """The Capabilities section's table: each capability's row text, in order."""
    text = AGENTS.read_text(encoding="utf-8")
    section = text.split("\n### Capabilities\n", 1)[1].split("\n### ", 1)[0]
    return {m[1]: m[2] for line in section.splitlines() if (m := ROW.match(line))}


def test_one_row_per_capability_in_the_platforms_order():
    assert list(_rows()) == [c.name for c in CAPABILITIES]


def test_each_row_names_the_methods_its_capability_gates():
    rows = _rows()
    for c in CAPABILITIES:
        named = set(re.findall(r"`(\w+)\(", rows[c.name])) & GATED
        assert named == set(c.methods), c.name


def test_each_row_names_the_fields_its_capability_permits():
    rows = _rows()
    for c in CAPABILITIES:
        named = {f for f in FIELDS if re.search(rf"\b{f}\b", rows[c.name])}
        assert named == set(c.fields), c.name
