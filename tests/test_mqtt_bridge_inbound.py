"""
MQTT Bridge's inbound Set Variable row writes the variable the row names.

The row's Variable column is a state key picker, which saves a variable as its
full key (var.room_mode). The bridge handed that to variable_set, which writes
var.<id>, so a message set var.var.room_mode and the variable never changed.
A row saved as the variable's name alone (room_mode) is written the same way.

Run from the openavc-plugins root: pytest tests/test_mqtt_bridge_inbound.py -v
"""

import sys
from pathlib import Path

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from integrations.mqtt import mqtt_bridge_plugin as mqtt_mod  # noqa: E402


class _FakeApi:
    def __init__(self):
        self.variables = {}

    async def variable_set(self, variable_id, value):
        self.variables[variable_id] = value

    def log(self, message, level="info"):
        pass

    async def event_emit(self, name, payload=None):
        pass


@pytest.mark.parametrize("saved", ["var.room_mode", "room_mode", " var.room_mode "])
@pytest.mark.asyncio
async def test_a_set_variable_row_writes_the_variable_it_names(saved):
    plugin = mqtt_mod.MQTTBridgePlugin()
    plugin.api = _FakeApi()
    plugin._inbound_mappings["room/mode"] = {"action": "set_variable", "variable_id": saved}
    await plugin._handle_message("room/mode", b"presenting")
    assert plugin.api.variables == {"room_mode": "presenting"}
