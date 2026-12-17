"""
MQTT Bridge keeps one connection to the broker, through restarts and drops.

A broker allows one live connection per client id: when a second connects
with the same id, it closes the first. So if the bridge ever leaves two
clients trying to stay connected under its one id, they throw each other off
several times a second for as long as the server runs, and every message
rides a connection that lives for a fraction of a second.

These tests run the bridge on the real gmqtt library against a small broker
that does what a real one does with a duplicate id, and count what the broker
sees: after the bridge is stopped, after a settings save (the bridge stopped
and started again), and after the broker drops the connection.

Run from the openavc-plugins root: pytest tests/test_mqtt_bridge_reconnect.py -v
"""

import asyncio
import sys
from pathlib import Path

import pytest
import pytest_asyncio

gmqtt = pytest.importorskip("gmqtt")
from gmqtt.mqtt import constants as gmqtt_constants  # noqa: E402

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

from integrations.mqtt import mqtt_bridge_plugin as mqtt_mod  # noqa: E402

_CONNECT = 0x10
_PINGREQ = 0xC0
_DISCONNECT = 0xE0
_CONNACK_ACCEPTED = bytes([0x20, 0x03, 0x00, 0x00, 0x00])
_CONNACK_NOT_AUTHORIZED = bytes([0x20, 0x03, 0x00, 0x87, 0x00])
_PINGRESP = bytes([0xD0, 0x00])


async def _read_packet(reader):
    """One MQTT packet: its type byte and its body."""
    header = (await reader.readexactly(1))[0]
    length, shift = 0, 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
    return header & 0xF0, await reader.readexactly(length)


def _skip_varint(body, at):
    while body[at] & 0x80:
        at += 1
    return at + 1


def _connect_client_id(body):
    """The client id in an MQTT 5 CONNECT body."""
    at = 2 + int.from_bytes(body[0:2], "big")  # protocol name
    at += 4  # level, flags, keep-alive
    properties_length = 0
    start = at
    at = _skip_varint(body, at)
    for offset, byte in enumerate(body[start:at]):
        properties_length |= (byte & 0x7F) << (7 * offset)
    at += properties_length
    id_length = int.from_bytes(body[at:at + 2], "big")
    return body[at + 2:at + 2 + id_length].decode()


class _Broker:
    """Accepts connections and, like a real broker, allows one per client id.

    ``answers`` lists how the next connections are met, one each: "refuse"
    (a CONNACK that says not authorised), "late" (accepted half a second
    later, as a slow broker does) or "silent" (no CONNACK at all). Once it is
    empty, each connection is accepted.
    """

    def __init__(self):
        self.answers = []
        self.connects = []
        self.closed_for_duplicate = 0
        self.live = {}
        self._open = set()
        self._server = None

    async def start(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self._server.sockets[0].getsockname()[1]

    async def close(self):
        self._server.close()
        for writer in list(self._open):
            writer.close()
        await asyncio.wait_for(self._server.wait_closed(), timeout=5)

    def drop_all(self):
        for writer in list(self.live.values()):
            writer.close()
        self.live.clear()

    async def _serve(self, reader, writer):
        client_id = None
        self._open.add(writer)
        try:
            while True:
                kind, body = await _read_packet(reader)
                if kind == _CONNECT:
                    client_id = _connect_client_id(body)
                    self._accept(client_id, writer)
                elif kind == _PINGREQ:
                    writer.write(_PINGRESP)
                elif kind == _DISCONNECT:
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._open.discard(writer)
            if client_id is not None and self.live.get(client_id) is writer:
                del self.live[client_id]
            writer.close()

    def _accept(self, client_id, writer):
        self.connects.append(client_id)
        answer = self.answers.pop(0) if self.answers else "accept"
        if answer == "refuse":
            writer.write(_CONNACK_NOT_AUTHORIZED)
            return
        if answer == "late":
            asyncio.get_running_loop().call_later(0.5, self._admit, client_id, writer)
        elif answer != "silent":
            self._admit(client_id, writer)

    def _admit(self, client_id, writer):
        if writer.is_closing():
            return
        previous = self.live.get(client_id)
        if previous is not None:
            self.closed_for_duplicate += 1
            previous.close()
        self.live[client_id] = writer
        writer.write(_CONNACK_ACCEPTED)


class _Api:
    def __init__(self, config):
        self.config = dict(config)
        self.state = {}
        self.tasks = []

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_get(self, key):
        return None

    async def state_subscribe(self, pattern, handler):
        pass

    async def event_emit(self, name, payload=None):
        pass

    def log(self, message, level="info"):
        pass

    def create_task(self, coro, name=None):
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        return task


async def _until(condition, timeout=3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        assert loop.time() < deadline, "timed out"
        await asyncio.sleep(0.01)


@pytest_asyncio.fixture
async def broker(monkeypatch):
    # The bridge's own retry delay, and gmqtt's, cut to a fraction of a
    # second so a reconnect the bridge should not make shows up in the test.
    monkeypatch.setattr(mqtt_mod, "_RECONNECT_DELAY", 0.1)
    monkeypatch.setitem(gmqtt_constants.DEFAULT_CONFIG, "reconnect_delay", 0.2)
    server = _Broker()
    port = await server.start()
    server.config = {"broker_host": "127.0.0.1", "broker_port": port}
    yield server
    await server.close()


async def _started_bridge(broker):
    plugin = mqtt_mod.MQTTBridgePlugin()
    api = _Api(broker.config)
    await plugin.start(api)
    await _until(lambda: api.state.get("connected") is True)
    return plugin, api


@pytest.mark.asyncio
async def test_a_stopped_bridge_does_not_connect_again(broker):
    plugin, api = await _started_bridge(broker)

    await plugin.stop()
    await asyncio.sleep(1.0)

    assert broker.connects == ["openavc-mqtt"]
    assert broker.live == {}
    assert all(task.done() for task in api.tasks)


@pytest.mark.asyncio
async def test_a_settings_save_leaves_one_connection(broker):
    old, _ = await _started_bridge(broker)
    await old.stop()
    new, _ = await _started_bridge(broker)

    await asyncio.sleep(1.0)

    assert broker.closed_for_duplicate == 0
    assert broker.connects == ["openavc-mqtt", "openavc-mqtt"]
    assert list(broker.live) == ["openavc-mqtt"]
    await new.stop()


@pytest.mark.asyncio
async def test_a_dropped_connection_comes_back_as_one(broker):
    plugin, api = await _started_bridge(broker)

    broker.drop_all()
    await _until(lambda: len(broker.connects) == 2)
    await asyncio.sleep(1.0)

    assert broker.closed_for_duplicate == 0
    assert len(broker.connects) == 2
    assert list(broker.live) == ["openavc-mqtt"]
    assert api.state["connected"] is True
    await plugin.stop()


@pytest.mark.asyncio
async def test_a_refused_connection_is_retried_by_one_client(broker):
    broker.answers = ["refuse", "refuse"]
    plugin = mqtt_mod.MQTTBridgePlugin()
    api = _Api(broker.config)
    await plugin.start(api)

    await _until(lambda: api.state.get("connected") is True)
    await asyncio.sleep(1.0)

    assert broker.closed_for_duplicate == 0
    assert len(broker.connects) == 3
    assert list(broker.live) == ["openavc-mqtt"]
    await plugin.stop()


@pytest.mark.asyncio
async def test_a_broker_that_answers_too_late_is_retried_by_one_client(broker, monkeypatch):
    monkeypatch.setattr(mqtt_mod, "_CONNECT_TIMEOUT", 0.2)
    broker.answers = ["late"]
    plugin = mqtt_mod.MQTTBridgePlugin()
    api = _Api(broker.config)
    await plugin.start(api)

    await _until(lambda: api.state.get("connected") is True)
    await asyncio.sleep(1.0)

    assert broker.closed_for_duplicate == 0
    assert len(broker.connects) == 2
    assert list(broker.live) == ["openavc-mqtt"]
    await plugin.stop()


@pytest.mark.asyncio
async def test_stopping_while_it_connects_leaves_nothing_behind(broker):
    broker.answers = ["silent"]
    plugin = mqtt_mod.MQTTBridgePlugin()
    api = _Api(broker.config)
    await plugin.start(api)
    await _until(lambda: len(broker.connects) == 1)

    await plugin.stop()
    await asyncio.sleep(1.0)

    assert broker.connects == ["openavc-mqtt"]
    assert broker.live == {}
    assert broker._open == set()
    assert all(task.done() for task in api.tasks)
