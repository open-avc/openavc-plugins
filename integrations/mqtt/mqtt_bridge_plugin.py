"""
MQTT Bridge Plugin for OpenAVC

Bridges OpenAVC to an MQTT broker. Outbound: publish state changes to MQTT.
Inbound: set variables, send device commands, or execute macros from MQTT messages.

Requires: gmqtt (MIT license, pure Python, native asyncio)
"""

import asyncio
import json
import ssl
import logging

logger = logging.getLogger(__name__)

# How long one attempt to reach the broker may take. A broker address that
# drops packets (a wrong address, the broker's host switched off) would
# otherwise wait out the operating system's own connect timeout, a minute or
# more, before the card could say anything.
_CONNECT_TIMEOUT = 10.0

# How long the bridge waits before trying the broker again, doubling after
# each failed try up to the cap.
_RECONNECT_DELAY = 5.0
_RECONNECT_DELAY_MAX = 60.0

PLUGIN_INFO = {
    "id": "mqtt",
    "name": "MQTT Bridge",
    "version": "1.4.4",
    "author": "OpenAVC",
    "description": "Bridge OpenAVC state to and from an MQTT broker for BMS, IoT, and Home Assistant integration.",
    "category": "integration",
    "license": "MIT",
    "platforms": ["all"],
    "min_openavc_version": "0.9.0",
    "capabilities": [
        "state_read",
        "state_write",
        "variable_write",
        "event_emit",
        "event_subscribe",
        "device_command",
        "macro_execute",
    ],
    "dependencies": ["gmqtt>=0.6.0"],
}

CONFIG_SCHEMA = {
    "broker_host": {
        "type": "string",
        "label": "Broker host",
        "description": "MQTT broker hostname or IP address.",
        "default": "localhost",
        "required": True,
        "placeholder": "mqtt.example.com",
    },
    "broker_port": {
        "type": "integer",
        "label": "Broker port",
        "description": "Default: 1883 (plain) or 8883 (TLS).",
        "default": 1883,
        "min": 1,
        "max": 65535,
    },
    "username": {
        "type": "string",
        "label": "Username",
        "description": "Leave blank for anonymous connections.",
        "default": "",
        "placeholder": "optional",
    },
    "password": {
        "type": "string",
        "label": "Password",
        "description": "Broker password.",
        "default": "",
        "placeholder": "optional",
        "secret": True,
    },
    "use_tls": {
        "type": "boolean",
        "label": "Use TLS",
        "description": "Connect to the broker over TLS/SSL.",
        "default": False,
    },
    "client_id": {
        "type": "string",
        "label": "Client ID",
        "description": "MQTT client identifier. Leave blank for auto-generated.",
        "default": "",
        "placeholder": "openavc",
    },
    "topic_prefix": {
        "type": "string",
        "label": "Topic prefix",
        "description": "Prefix prepended to auto-generated MQTT topics.",
        "default": "openavc",
        "placeholder": "openavc",
    },
    "default_qos": {
        "type": "select",
        "label": "Default QoS",
        "description": "Quality of Service level for published messages.",
        "default": "0",
        "options": [
            {"value": "0", "label": "0 - At most once"},
            {"value": "1", "label": "1 - At least once"},
            {"value": "2", "label": "2 - Exactly once"},
        ],
    },
    "default_retain": {
        "type": "boolean",
        "label": "Retain messages",
        "description": "Published messages are retained by the broker.",
        "default": True,
    },
    "outbound_mappings": {
        "type": "mapping_list",
        "label": "Outbound (OpenAVC \u2192 MQTT)",
        "description": "Publish OpenAVC state changes to MQTT topics.",
        "item_schema": {
            "state_key": {
                "type": "state_key",
                "label": "State Key",
                "required": True,
                "placeholder": "device.projector.power",
            },
            "topic": {
                "type": "string",
                "label": "Topic Override",
                "placeholder": "auto from state key",
            },
        },
    },
    "inbound_mappings": {
        "type": "mapping_list",
        "label": "Inbound (MQTT \u2192 OpenAVC)",
        "description": "Control OpenAVC from incoming MQTT messages.",
        "item_schema": {
            "topic": {
                "type": "string",
                "label": "MQTT Topic",
                "required": True,
                "placeholder": "sensors/room/temp",
            },
            "action": {
                "type": "select",
                "label": "Action",
                "options": [
                    {"value": "set_variable", "label": "Set Variable"},
                    {"value": "device_command", "label": "Device Command"},
                    {"value": "run_macro", "label": "Run Macro"},
                ],
                "default": "set_variable",
            },
            "variable_id": {
                "type": "state_key",
                "label": "Variable",
                "placeholder": "Select variable...",
                "visible_when": {"action": "set_variable"},
            },
            "device_id": {
                "type": "device_ref",
                "label": "Device",
                "visible_when": {"action": "device_command"},
            },
            "command": {
                "type": "command_ref",
                "label": "Command",
                "device_field": "device_id",
                "visible_when": {"action": "device_command"},
            },
            "param_name": {
                "type": "string",
                "label": "Parameter",
                "placeholder": "optional",
                "visible_when": {"action": "device_command"},
            },
            "macro_id": {
                "type": "macro_ref",
                "label": "Macro",
                "visible_when": {"action": "run_macro"},
            },
        },
    },
}

EXTENSIONS = {
    "status_cards": [
        {
            "id": "mqtt_status",
            "label": "MQTT Bridge",
            "icon": "radio",
            "metrics": [
                {
                    "key": "plugin.mqtt.connected",
                    "label": "Connected",
                    "format": "boolean",
                },
                {
                    "key": "plugin.mqtt.broker",
                    "label": "Broker",
                    "format": "string",
                },
                {
                    "key": "plugin.mqtt.mapping_count",
                    "label": "Mappings",
                    "format": "number",
                },
                {
                    "key": "plugin.mqtt.last_error",
                    "label": "Last error",
                    "format": "string",
                },
            ],
        }
    ],
}

AI_GUIDE = """
The MQTT Bridge plugin connects OpenAVC to an MQTT broker.

## Configuration

Connection settings (broker_host, broker_port, username, password, use_tls) are set
in the plugin config. The topic_prefix is prepended to auto-generated outbound topics.

## Outbound Mappings (OpenAVC -> MQTT)

Publishes OpenAVC state changes to MQTT topics. Each row has:
- State Key: pick the state key to publish (e.g. device.projector.power)
- Topic Override: optional custom MQTT topic (leave blank to auto-generate from state key)

Auto-generated topics replace dots with slashes and prepend the prefix:
  device.projector.power -> openavc/device/projector/power

## Inbound Mappings (MQTT -> OpenAVC)

Controls OpenAVC from incoming MQTT messages. Each row has an MQTT topic and an
action type:

- **Set Variable**: writes the MQTT payload value to a user variable (var.<id>)
- **Device Command**: sends a command to a device, optionally passing the MQTT
  payload as a parameter
- **Run Macro**: executes a macro when any message arrives on the topic

## MQTT Value Parsing

Inbound message payloads are parsed automatically:
- "true"/"false"/"on"/"off" -> boolean
- Numeric strings -> int or float
- JSON primitives -> parsed value
- Everything else -> string

## State Keys

- plugin.mqtt.connected — Connected to broker (boolean)
- plugin.mqtt.broker — Broker address (string)
- plugin.mqtt.mapping_count — Total mapping count (integer)

## Events

- plugin.mqtt.connected — Broker connection established
- plugin.mqtt.disconnected — Broker connection lost
- plugin.mqtt.message.received — Inbound message processed
"""


def _variable_id(saved: str) -> str:
    """The variable a Set Variable row names. The Variable column's picker
    saves the variable's full key (``var.room_mode``); a row saved as the
    name alone (``room_mode``) names the same variable."""
    saved = (saved or "").strip()
    return saved[len("var."):] if saved.startswith("var.") else saved


def _state_key_to_topic(prefix: str, state_key: str) -> str:
    """Convert a state key to an MQTT topic. Dots become slashes."""
    topic = state_key.replace(".", "/")
    if prefix:
        return f"{prefix}/{topic}"
    return topic


def _parse_mqtt_value(payload: str):
    """Parse an MQTT payload string into a Python primitive."""
    if not payload:
        return None
    low = payload.lower()
    if low in ("true", "on", "1"):
        return True
    if low in ("false", "off", "0"):
        return False
    # Try numeric
    try:
        if "." in payload:
            return float(payload)
        return int(payload)
    except ValueError:
        pass
    # Try JSON
    try:
        val = json.loads(payload)
        if isinstance(val, (str, int, float, bool, type(None))):
            return val
    except (json.JSONDecodeError, ValueError):
        pass
    return payload


class MQTTBridgePlugin:
    PLUGIN_INFO = PLUGIN_INFO
    CONFIG_SCHEMA = CONFIG_SCHEMA
    EXTENSIONS = EXTENSIONS
    AI_GUIDE = AI_GUIDE

    def __init__(self):
        self.api = None
        self._client = None
        # Outbound: state_key -> topic
        self._outbound_keys: dict[str, str] = {}
        # Inbound: topic -> mapping dict (action, variable_id, device_id, etc.)
        self._inbound_mappings: dict[str, dict] = {}
        self._suppress_echo: set[str] = set()
        self._connect_task = None
        self._reconnect_task = None
        self._last_error = ""
        self._stopping = False

    async def start(self, api):
        self.api = api
        cfg = api.config
        prefix = cfg.get("topic_prefix", "openavc")

        # Parse outbound mappings
        for m in cfg.get("outbound_mappings", []):
            key = m.get("state_key", "").strip()
            if not key:
                continue
            override = (m.get("topic") or "").strip()
            topic = override if override else _state_key_to_topic(prefix, key)
            self._outbound_keys[key] = topic

        # Parse inbound mappings
        for m in cfg.get("inbound_mappings", []):
            topic = m.get("topic", "").strip()
            action = m.get("action", "")
            if not topic or not action:
                continue
            self._inbound_mappings[topic] = m

        total = len(self._outbound_keys) + len(self._inbound_mappings)

        # Set initial state
        await api.state_set("connected", False)
        await api.state_set("broker", f"{cfg.get('broker_host', 'localhost')}:{cfg.get('broker_port', 1883)}")
        await api.state_set("mapping_count", total)
        await self._set_last_error("")

        # Connect to the broker in the background. start() returns at once, so
        # a broker that does not answer never holds up a settings save or the
        # system's start; the card says why it is not connected.
        self._connect_task = api.create_task(self._connect(cfg), name="mqtt_connect")

        # Subscribe to outbound state changes
        if self._outbound_keys:
            await api.state_subscribe("*", self._on_state_change)

        api.log(f"MQTT Bridge started ({len(self._outbound_keys)} outbound, {len(self._inbound_mappings)} inbound)")

    async def stop(self):
        # First, so a connect attempt that fails while the bridge stops does
        # not schedule another one.
        self._stopping = True
        for task in (self._connect_task, self._reconnect_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        await self._retire_client()

        self._outbound_keys.clear()
        self._inbound_mappings.clear()
        self._suppress_echo.clear()

        if self.api:
            self.api.log("MQTT Bridge stopped")

    async def health_check(self):
        if self._client and self._client.is_connected:
            return {"status": "ok", "message": "Connected to broker"}
        if self._last_error:
            return {"status": "error", "message": self._last_error}
        return {"status": "error", "message": "Disconnected from broker"}

    async def _set_last_error(self, message: str):
        """Why the bridge is not connected, for the card and the health check."""
        self._last_error = message
        await self.api.state_set("last_error", message)

    async def _retire_client(self):
        """Disconnect the current client and forget it.

        disconnect() is what stops gmqtt reconnecting a client by itself, so
        every client the bridge stops using goes through here.
        """
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:
            pass

    async def _connect(self, cfg: dict) -> bool:
        """Try the broker once, with a new client.

        One client at a time tries to stay connected: a broker keeps one
        connection per client id and closes the older one when another
        arrives, so two clients reconnecting under the bridge's id throw each
        other off several times a second. A client that reached the broker,
        accepted or refused, is gmqtt's to keep connected from then on: it
        reconnects that client after a drop or a refusal until disconnect()
        is called on it. A client that never got there (no route, nothing
        listening, no answer) is disconnected, and the bridge's own loop tries
        again with a new one.

        Returns False when the bridge's loop should try again.
        """
        try:
            from gmqtt import Client as MQTTClient, MQTTConnectError
        except ImportError:
            self.api.log("gmqtt not installed. Install it with: pip install gmqtt", level="error")
            await self._set_last_error("The gmqtt library is not installed.")
            return True

        await self._retire_client()
        client = self._new_client(MQTTClient, cfg)
        self._client = client
        ssl_ctx = ssl.create_default_context() if cfg.get("use_tls", False) else None
        host = cfg.get("broker_host", "localhost")
        port = cfg.get("broker_port", 1883)

        try:
            await asyncio.wait_for(
                client.connect(host, port, ssl=ssl_ctx), timeout=_CONNECT_TIMEOUT
            )
        except MQTTConnectError as e:
            # The broker answered and refused; gmqtt tries this client again.
            self.api.log(f"Failed to connect to {host}:{port}: {e}", level="error")
            await self.api.state_set("connected", False)
            await self._set_last_error(f"Could not connect to {host}:{port}: {e}")
        except asyncio.TimeoutError:
            self.api.log(
                f"No answer from {host}:{port} within {_CONNECT_TIMEOUT:g}s", level="error"
            )
            await self._connect_failed(
                cfg,
                f"No answer from the broker at {host}:{port}. Check the address and that the broker is on.",
            )
            return False
        except Exception as e:
            self.api.log(f"Failed to connect to {host}:{port}: {e}", level="error")
            await self._connect_failed(cfg, f"Could not connect to {host}:{port}: {e}")
            return False
        return True

    def _new_client(self, client_class, cfg: dict):
        """A client under the bridge's id and login, its callbacks set."""
        client = client_class(cfg.get("client_id", "") or f"openavc-{PLUGIN_INFO['id']}")
        username = cfg.get("username", "")
        if username:
            client.set_auth_credentials(username, cfg.get("password", "") or None)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        return client

    async def _connect_failed(self, cfg: dict, message: str):
        """Give up on this attempt's client and try again later."""
        await self._retire_client()
        await self.api.state_set("connected", False)
        await self._set_last_error(message)
        self._schedule_reconnect(cfg)

    def _on_connect(self, client, flags, rc, properties):
        """Called when connected to the broker."""
        if client is not self._client:
            # A client the bridge already gave up on reached the broker after
            # all: it would hold the bridge's client id, so let it go.
            asyncio.ensure_future(client.disconnect())
            return
        asyncio.ensure_future(self._handle_connect(client, rc))

    async def _handle_connect(self, client, rc):
        if client is not self._client:
            return
        if rc != 0:
            self.api.log(f"Broker rejected connection (code {rc})", level="error")
            await self.api.state_set("connected", False)
            await self._set_last_error(
                f"The broker refused the connection (code {rc})."
            )
            return

        await self.api.state_set("connected", True)
        await self._set_last_error("")
        await self.api.event_emit("connected")
        self.api.log("Connected to MQTT broker")

        # Subscribe to inbound topics
        qos = int(self.api.config.get("default_qos", "0"))
        for topic in self._inbound_mappings:
            client.subscribe(topic, qos=qos)
            self.api.log(f"Subscribed to {topic}", level="debug")

        # Publish current state for all outbound mappings
        for key, topic in self._outbound_keys.items():
            value = await self.api.state_get(key)
            if value is not None:
                self._publish(topic, value)

    def _on_message(self, client, topic, payload, qos, properties):
        """Called when a message is received from the broker."""
        asyncio.ensure_future(self._handle_message(topic, payload))
        return 0  # gmqtt requires returning 0

    async def _handle_message(self, topic: str, payload: bytes):
        text = payload.decode("utf-8", errors="replace") if payload else ""
        mapping = self._inbound_mappings.get(topic)
        if not mapping:
            return

        value = _parse_mqtt_value(text)
        action = mapping.get("action", "")

        try:
            if action == "set_variable":
                var_id = _variable_id(mapping.get("variable_id", ""))
                if var_id:
                    await self.api.variable_set(var_id, value)
                    self.api.log(f"Set var.{var_id} = {value}", level="debug")

            elif action == "device_command":
                device_id = mapping.get("device_id", "").strip()
                command = mapping.get("command", "").strip()
                if device_id and command:
                    param_name = mapping.get("param_name", "").strip()
                    params = {param_name: value} if param_name and value is not None else None
                    await self.api.device_command(device_id, command, params)
                    self.api.log(
                        f"Sent {device_id}.{command}({params or ''})",
                        level="debug",
                    )

            elif action == "run_macro":
                macro_id = mapping.get("macro_id", "").strip()
                if macro_id:
                    await self.api.macro_execute(macro_id)
                    self.api.log(f"Executed macro {macro_id}", level="debug")

        except Exception as e:
            self.api.log(
                f"Inbound action failed (topic={topic}, action={action}): {e}",
                level="error",
            )

        await self.api.event_emit("message.received", {
            "topic": topic,
            "action": action,
            "value": value,
        })

    def _on_disconnect(self, client, packet, exc=None):
        """Called when disconnected from the broker."""
        if client is self._client:
            asyncio.ensure_future(self._handle_disconnect(client, exc))

    async def _handle_disconnect(self, client, exc):
        # A client already given up on (the bridge stopped, or another attempt
        # replaced it) reports its own disconnect: nothing to do. The current
        # one had reached the broker, so gmqtt reconnects it by itself.
        if client is not self._client:
            return
        await self.api.state_set("connected", False)
        await self.api.event_emit("disconnected")
        if exc:
            self.api.log(f"Disconnected from broker: {exc}", level="warning")
        else:
            self.api.log("Disconnected from broker")

    async def _on_state_change(self, key: str, value, old_value):
        """Called when any OpenAVC state changes. Publish outbound mappings."""
        if key not in self._outbound_keys:
            return
        if key in self._suppress_echo:
            return
        if not self._client or not self._client.is_connected:
            return

        topic = self._outbound_keys.get(key)
        if topic:
            self._publish(topic, value)

    def _publish(self, topic: str, value):
        """Publish a value to an MQTT topic."""
        if not self._client or not self._client.is_connected:
            return
        cfg = self.api.config
        qos = int(cfg.get("default_qos", "0"))
        retain = cfg.get("default_retain", True)
        payload = str(value) if value is not None else ""
        self._client.publish(topic, payload, qos=qos, retain=retain)

    def _schedule_reconnect(self, cfg: dict):
        """Schedule a reconnection attempt after a delay."""
        if self._stopping:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return

        async def _reconnect():
            delay = _RECONNECT_DELAY
            while True:
                await asyncio.sleep(delay)
                self.api.log("Reconnecting to broker...", level="debug")
                try:
                    if await self._connect(cfg):
                        return
                except Exception as e:
                    self.api.log(f"Reconnect failed: {e}", level="warning")
                delay = min(delay * 2, _RECONNECT_DELAY_MAX)

        self._reconnect_task = self.api.create_task(_reconnect(), name="mqtt_reconnect")
