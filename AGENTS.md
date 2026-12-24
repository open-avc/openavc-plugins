# OpenAVC Plugin Development Guide for AI Agents

This file is a self-contained reference for LLM-based coding agents helping users create plugins for OpenAVC. It contains the complete Plugin API, manifest format, configuration schema, extension types, lifecycle rules, and examples needed to produce working plugins without reading the full platform source code.

**What is OpenAVC?** An open-source (MIT) AV room control platform that replaces Crestron, Extron, and AMX. Plugins extend the platform with system-wide integrations, control surfaces, sensors, and utility services.

**Repository:** `github.com/open-avc/openavc-plugins`
**Platform source:** `github.com/open-avc/openavc`

---

## Table of Contents

1. [Plugins vs Drivers](#1-plugins-vs-drivers)
2. [Plugin Structure](#2-plugin-structure)
3. [PLUGIN_INFO Manifest](#3-plugin_info-manifest)
4. [CONFIG_SCHEMA](#4-config_schema)
5. [Plugin API Reference](#5-plugin-api-reference)
6. [Plugin Lifecycle](#6-plugin-lifecycle)
7. [Extensions (UI Integration)](#7-extensions-ui-integration)
8. [Macro Actions](#8-macro-actions)
9. [Script API](#9-script-api)
10. [Panel Elements (Custom UI)](#10-panel-elements-custom-ui)
11. [Surface Layout (Control Surfaces)](#11-surface-layout-control-surfaces)
12. [Native Dependencies](#12-native-dependencies)
13. [Testing](#13-testing)
14. [Repository Structure and Naming](#14-repository-structure-and-naming)
15. [index.json Catalog Entry](#15-indexjson-catalog-entry)
16. [Validation](#16-validation)
17. [Complete Examples](#17-complete-examples)
18. [Common Mistakes](#18-common-mistakes)

---

## 1. Plugins vs Drivers

| | Drivers | Plugins |
|---|---------|---------|
| **Scope** | One device, one protocol | System-wide |
| **Purpose** | Translate commands/state for a specific piece of hardware | Add capabilities that span devices, connect external systems, or add physical interfaces |
| **Examples** | PJLink projector, Extron switcher, Samsung display | MQTT bridge, Elgato Stream Deck, Dante DDM, occupancy analytics |

**Rule of thumb:** If it talks to one device over TCP/serial/HTTP, it's a driver. If it bridges systems, adds a control surface, or provides a service, it's a plugin.

For driver creation, see `AGENTS.md` in the `openavc-drivers` repository.

---

## 2. Plugin Structure

Each plugin is a directory containing at minimum a Python file with a class that has `PLUGIN_INFO`:

```
category/
└── my_plugin/
    ├── my_plugin_plugin.py    # Plugin class (naming: <id>_plugin.py)
    ├── plugin.json            # Manifest (mirrors PLUGIN_INFO for the catalog)
    ├── README.md              # Usage documentation
    ├── drivers/               # Optional: drivers installed with the plugin
    │   └── my_plugin_gateway.avcdriver
    └── panel/                 # Optional: custom UI files for panel elements
        ├── index.html
        ├── style.css
        └── app.js
```

**File naming:** Name the main Python file `<id>_plugin.py` (e.g., `mqtt_bridge_plugin.py`); this repository finds plugin folders by it. OpenAVC takes the plugin's class from the first file that holds one, in this order: `__init__.py`, `<folder>_plugin.py`, then the folder's other `.py` files by name (not those starting with `_`). `validate.py` checks that same file.

**Splitting across files:** Each plugin is loaded inside its own package namespace, so import sibling modules with a **relative import** — `from . import helpers` or `from .helpers import Thing`. A bare `import helpers` will not resolve: the plugin's directory is not added to `sys.path` (that's what isolates your helper modules from another plugin shipping a file with the same name). Relative imports work both at module top level and lazily inside methods.

**Drivers in the plugin:** A plugin whose controls belong on a device (so panels, macro steps and scripts reach them as they reach any equipment) includes the driver for it. Every `.avcdriver` file and Python driver in the plugin's `drivers` folder is installed with the plugin, whether or not the plugin is enabled. Write each one as any driver is written (see `AGENTS.md` in the `openavc-drivers` repository) and check it with `python -m openavc.drivers.check <path>` from an openavc checkout.

- Add Device and Devices > Drivers > Installed name the plugin on the driver. It is updated and uninstalled with the plugin, never on its own.
- The plugin can't be uninstalled while a device in the project uses one of its drivers.
- Give each driver an ID no other driver has, prefixed with the plugin's ID (`my_plugin_gateway`). A driver whose ID is already on the system is not loaded, and the Log says so. A Python driver file also needs a file name no other loaded driver file has.
- A project with a device on one of them lists the plugin among what it depends on, so an export bundles the plugin.
- A driver file can't import the plugin's modules. It reaches the plugin as it would reach equipment, for example a TCP port the plugin listens on at `127.0.0.1`.

The plugin adds a device of one of its drivers with `api.add_device()` (section 5.3). The `drivers` folder is read by platform 0.42.0 and later; an earlier one ignores it.

---

## 3. PLUGIN_INFO Manifest

Every plugin class must define `PLUGIN_INFO` as a class-level dict.

### Required Fields

```python
PLUGIN_INFO = {
    "id": "my_plugin",            # Lowercase letters, digits, underscores; a letter first. Immutable after publication.
    "name": "My Plugin",          # Human-readable name
    "version": "0.1.0",           # SemVer format
    "author": "Your Name",        # Author name
    "description": "What it does.", # One-line description
    "category": "utility",        # control_surface | integration | sensor | utility
    "license": "MIT",             # Must be MIT-compatible (see below)
}
```

### Optional Fields

```python
PLUGIN_INFO = {
    # ... required fields ...
    "platforms": ["all"],           # win_x64 | linux_x64 | linux_arm64 | mac_arm64 | mac_x64 | all
    "min_openavc_version": "0.3.0", # Minimum compatible OpenAVC version
    "dependencies": [],             # pip packages (must be MIT-compatible)
    "native_dependencies": [],      # Platform-level SDKs (see section 11)
    "capabilities": [],             # What the plugin declares it does (see below)
    "guest_alias": "myshare",       # Top-level short route for the guest router
                                    # (requires guest_endpoints; see HTTP Endpoints)
    "usage": "...",                 # Markdown shown on the plugin's IDE page
}
```

A plugin whose `platforms` leave out the system it would be installed on is not installed there, however it arrives: Browse says which platforms it runs on and greys **Install**, and the installer refuses it for the AI assistant and for a project's bundle (platform 0.42.0 and later; an earlier one installs it and lists it as incompatible). Its updates are offered only where the new version's `platforms` include the system, so list a platform once the plugin works there.

### `usage` (Markdown)

The `usage` field renders below the description on the plugin's detail page in the Programmer IDE as a **How to Use** section. Use it to tell users where to actually use the plugin — most won't read the README.

Plain markdown works (headings, links, fenced code blocks, lists, tables via GFM). Keep it focused on *how to use the plugin from the IDE*, not what the plugin does internally:

```python
PLUGIN_INFO = {
    "id": "audio_player",
    # ...
    "usage": (
        "**From a macro:** Add a step → **Plugin Actions** → **Audio Player** → **Play Sound**.\n\n"
        "**From a script:**\n\n"
        "```python\n"
        "await plugins.audio_player.play(\"chime_soft\")\n"
        "```\n\n"
        "Audio plays on every connected panel."
    ),
}
```

### Capabilities

A capability is a declaration for the integrator to review before installing your plugin, not a sandbox: the plugin runs as code on the server, with the server's access. A capability gates PluginAPI methods, permits a `PLUGIN_INFO` field, or says what the plugin does itself. The Programmer lists each one your plugin declares, in words, on its card in Browse before Install and in its details after. Declare every capability your plugin uses, and only those.

| Capability | What It Unlocks |
|------------|----------------|
| `state_read` | `state_get()`, `state_get_pattern()`, `state_subscribe()` |
| `state_write` | `state_set()` (own `plugin.<id>.*` namespace only) |
| `variable_write` | `variable_set()` (writes to `var.*` user variables) |
| `event_emit` | `event_emit()` |
| `event_subscribe` | `event_subscribe()` |
| `macro_execute` | `macro_execute()` |
| `device_command` | `device_command()` |
| `network_listen` | Declares that the plugin listens on network ports; gates `mdns_browse(service_types, duration=5.0)` (LAN service discovery via the platform's mDNS listener; feature-detect with `getattr` — added in platform 0.16.0) and `PLUGIN_INFO["network_ports"]` (below) |
| `usb_access` | Declares that the plugin opens USB devices itself (nothing checks it: the plugin uses its own library) |
| `http_endpoints` | `register_router()` — mount HTTP routes under `/api/plugins/<id>/ext/*`; also gates `proxy_to()` (outbound requests) and `viewer_access()` (where a caller is, and what may be sent to them — added in platform 0.31.0; feature-detect with `getattr`) |
| `guest_endpoints` | `register_guest_router()` — mount **unauthenticated** HTTP routes under `/api/plugins/<id>/guest/*`; also gates `mint_guest_token()`/`verify_guest_token()`, `guest_path()` (where guests reach the plugin; platform 0.42.0 and later, feature-detect with `getattr`) and the PLUGIN_INFO `guest_alias` short route (added in platform 0.23.0; see HTTP Endpoints below) |

`state_write` and `variable_write` are independent. `state_write` lets a plugin write its own namespaced state (e.g., `plugin.my_plugin.connected`). `variable_write` lets a plugin write user variables (`var.*`) — shared room-logic state. Most plugins need only `state_write`. Declare `variable_write` only when the plugin explicitly contributes to user-variable state, e.g., a sensor reporting occupancy into `var.room_occupied` or a bridge mirroring an external system. A `var.*` key the plugin *creates* (one that didn't already exist) is removed on stop/uninstall; writing to a variable already declared in the project leaves it intact.

Calling a method without the required capability raises `PluginPermissionError`.

### MIT-Compatible Licenses

All plugins and their dependencies must use one of these licenses:

`MIT`, `BSD-2-Clause`, `BSD-3-Clause`, `Apache-2.0`, `ISC`, `PSF`, `Unlicense`, `0BSD`, `CC0-1.0`

**No GPL, LGPL, or AGPL.**

### Categories

| Category | Directory | When to Use |
|----------|-----------|-------------|
| `control_surface` | `control_surfaces/` | Physical button panels, fader banks, keypads (Stream Deck, X-Keys, MIDI) |
| `integration` | `integrations/` | Protocol bridges, external platform connections (MQTT, Dante, Home Assistant) |
| `sensor` | `sensors/` | Environmental inputs (occupancy, temperature, ambient light) |
| `utility` | `utility/` | Analytics, logging, voice control bridges |

---

## 4. CONFIG_SCHEMA

Define `CONFIG_SCHEMA` as a class-level dict to declare configurable settings. The Programmer IDE auto-renders a configuration form from this schema.

Each field is a dict, keyed by the setting's config key, and a `group`'s `fields` is a dict of fields of the same kind. OpenAVC refuses to start a plugin with a field that is not a dict and names it by its place, as `CONFIG_SCHEMA['connection']['fields']['port'] must be a dict, got int`.

### Field Types

```python
CONFIG_SCHEMA = {
    # Text input
    "broker_host": {
        "type": "text",
        "label": "Broker Host",
        "description": "MQTT broker hostname or IP",
        "default": "localhost",
        "required": True,
        "pattern": "^[a-zA-Z0-9._-]+$",  # Optional regex validation
    },

    # Integer input
    "broker_port": {
        "type": "integer",
        "label": "Broker Port",
        "default": 1883,
        "min": 1,
        "max": 65535,
        "step": 1,
    },

    # Decimal input
    "threshold": {
        "type": "float",
        "label": "Threshold",
        "default": 0.5,
        "min": 0.0,
        "max": 1.0,
        "step": 0.1,
    },

    # Toggle switch
    "auto_reconnect": {
        "type": "boolean",
        "label": "Auto Reconnect",
        "default": True,
    },

    # Color picker (stores a hex string like "#1a1a2e")
    "accent_color": {
        "type": "color",
        "label": "Accent Color",
        "default": "#8ab493",
    },

    # Dropdown
    "qos": {
        "type": "select",
        "label": "QoS Level",
        "options": [
            {"value": 0, "label": "0 - At most once"},
            {"value": 1, "label": "1 - At least once"},
            {"value": 2, "label": "2 - Exactly once"},
        ],
        "default": 1,
    },

    # State key picker (autocomplete from live state)
    "watch_key": {
        "type": "state_key",
        "label": "State Key to Watch",
        "default": "",
    },

    # Macro picker (dropdown of project macros)
    "on_trigger_macro": {
        "type": "macro_ref",
        "label": "Trigger Macro",
        "default": "",
    },

    # Device picker (dropdown of project devices)
    "target_device": {
        "type": "device_ref",
        "label": "Target Device",
        "default": "",
    },

    # Collapsible group
    "connection": {
        "type": "group",
        "label": "Connection Settings",
        "fields": {
            "host": {"type": "text", "required": True, "label": "Host"},
            "port": {"type": "integer", "default": 1883, "label": "Port"},
        },
    },

    # Repeatable row list
    "topic_mappings": {
        "type": "mapping_list",
        "label": "Topic Mappings",
        "item_schema": {
            "topic": {"type": "text", "required": True, "label": "MQTT Topic"},
            "state_key": {"type": "state_key", "required": True, "label": "State Key"},
            "direction": {
                "type": "select",
                "options": [
                    {"value": "inbound", "label": "MQTT to OpenAVC"},
                    {"value": "outbound", "label": "OpenAVC to MQTT"},
                    {"value": "bidirectional", "label": "Both"},
                ],
                "default": "inbound",
                "label": "Direction",
            },
        },
    },
}
```

### Settings that name a macro or a device

Before a macro or a device is deleted, OpenAVC lists what still uses it, and a plugin's settings are part of that list (platform 0.42.0 and later). A `macro_ref` field with a macro chosen, a `device_ref` field with a device chosen, and a `state_key` field holding one of a device's keys (`device.<id>.<property>`) are listed under their label, at the top level, in a `group` (`"Connection, When Lost"`) or as a `mapping_list` column (`"Inbound, row 2, Macro"`). A `command_ref` field names a command, not its device: the `device_ref` beside it is the one a device delete lists. A field its `visible_when` hides is not listed: the settings form keeps a hidden field's value, and the plugin should act only on what the form shows. A layout no schema describes (a control surface's keys) names its macros, devices and state keys through the optional `config_references` class method (section 6).

### Groups and Required Settings

A `group`'s values are saved under the group's key, not beside it. With the example above, the host is `api.config["connection"]["host"]`, and `api.config.get("host")` is not set:

```python
connection = api.config.get("connection", {})
host = connection.get("host")
port = connection.get("port", 1883)
```

A field with `required: True` and no `default` is one the integrator must fill in. Until it has a value, the plugin's page in the Programmer says what is missing by the field's label ("Needs: Host"; platform 0.42.0 and later), and the AI assistant is told the same; a field its `visible_when` hides is not listed. OpenAVC still starts the plugin, so check for the value in `start()` and raise `PluginRefusal` when it is not set (section 6.1).

### A Setting a New Version Adds

A project saved before the plugin's update holds no value for a setting the new version adds. From platform 0.42.0, `api.config` holds that setting's `default`, at its place (inside its group for a field in a group), and the settings form shows the same value; the project is not changed until the integrator next saves the plugin's settings. A value the saved config already holds is kept, an empty one or `null` included, and a field inside a group is left out when the saved config has the same key at the top level. A `default` of the wrong type for its field (`"5"` for an `integer`) is never filled, since a save refuses it: give each `default` the field's own type. On 0.41.0 and earlier the setting is missing until the settings are saved, so read every setting with the same fallback as its schema `default` (`api.config.get("retain", True)` for `"default": True`).

### Secrets (passwords, API keys, tokens)

Declare every setting that holds a login, so OpenAVC keeps it on the system instead of in the project. A declared value is stored in the system's login file, and the project file holds the placeholder `<saved on this system>` in its place. A backup, an export, a template and the copies the cloud keeps then never contain it.

A settings field is a login when it is marked `secret: True`, top level or inside a `group`. A field named `password` counts without the mark; mark it anyway.

```python
CONFIG_SCHEMA = {
    "username": {"type": "string", "label": "Username"},
    "password": {"type": "string", "label": "Password", "secret": True},
    "connection": {
        "type": "group",
        "label": "Connection",
        "fields": {
            "api_key": {"type": "string", "label": "API key", "required": True, "secret": True},
        },
    },
}
```

`secret` must be `True` or `False`. A `mapping_list` column cannot be a secret: its rows have no id to keep a login under.

A login inside a list the plugin keeps in its config (not a `CONFIG_SCHEMA` field) is declared in `CONFIG_SECRETS`, keyed by the list's config key:

```python
CONFIG_SECRETS = {
    # Each item of config["streams"] is identified by its "stream_id";
    # its "password" is a login.
    "streams": {"id": "stream_id", "fields": ["password"]},
    # Keys the plugin makes itself: nobody is asked for one.
    "displays": {"id": "id", "fields": ["display_key"], "generated": True},
}
```

| Key | Meaning |
|-----|---------|
| `id` | The key in each item that holds its unique id. A login is kept under the item's id, so a reordered list keeps every login with its item. |
| `fields` | The keys in each item that hold a login. |
| `generated` | Optional, default `False`. `True` when the plugin makes these values itself (a key it hands out). OpenAVC never asks a person for one. |

What OpenAVC does with a declared login:

- **Every config save moves it**: the settings form, the API, the AI assistant, and the plugin's own `api.save_config()`. The project keeps the placeholder.
- **`api.config` holds the saved value**, so the plugin reads its login as it always did.
- **A login not saved on this system is handed to the plugin as `""`**, never as the placeholder: after a restore onto another system, an import without logins, or a space built from a template. The settings form asks for it again. A `generated` value comes back empty too, so the plugin makes a new one, as it would for a new item.
- **An older OpenAVC ignores both declarations** and keeps the value in the project, as before. Declaring a secret needs no `min_openavc_version` raise.

A plugin that serves its own HTTP routes keeps the login inside the plugin: answer with the placeholder instead of the value (`from openavc.core.device_logins import SAVED_LOGIN`, with the literal `"<saved on this system>"` as the fallback on an older OpenAVC), and read the placeholder sent back as "keep the saved one".

---

## 5. Plugin API Reference

The `PluginAPI` object is passed to your `start()` method. It is your only interface to the OpenAVC runtime.

**Source reference:** [`openavc/core/plugin_api.py`](https://github.com/open-avc/openavc/blob/main/openavc/core/plugin_api.py)

### 5.1 State Methods

```python
# Read any state key (requires: state_read)
value = await api.state_get("device.projector.power")

# Read all keys matching glob pattern (requires: state_read)
devices = await api.state_get_pattern("device.*.power")
# Returns: {"device.proj1.power": "on", "device.proj2.power": "off"}

# Write state in plugin namespace (requires: state_write)
# Auto-prefixed with plugin.<plugin_id>. -- do NOT include the prefix yourself
await api.state_set("status", "connected")
# Actual key: plugin.my_plugin.status

# Write a user variable (requires: variable_write)
# Writes to var.<variable_id> — shared room-logic state
await api.variable_set("room_occupied", True)

# Subscribe to state changes matching glob (requires: state_read)
# Callback signature: (key: str, value: Any, old_value: Any) -> None  (sync or async)
sub_id = await api.state_subscribe("device.*.power", on_power_change)

# Unsubscribe
await api.state_unsubscribe(sub_id)
```

**Slow callbacks:** a callback that takes longer than a key takes to change is given every change while it is less than a second behind, then only the newest value. When it goes on skipping for 10 seconds, the plugin's page says it can't keep up with that key. Up to 25 runs of one callback go at once. A callback still running when the plugin stops is cancelled after `stop()` returns, and nothing the plugin writes from then on is stored.

**State value constraints:** Values must be flat primitives only: `str`, `int`, `float`, `bool`, `None`. No lists, dicts, or nested objects.

**State key namespaces:**
```
device.<device_id>.<property>    # Device state (read-only for plugins)
var.<variable_id>                # User variables (writable via variable_set; requires variable_write)
ui.<element_id>.<property>       # UI element state
system.<property>                # System state (uptime, version, etc.)
plugin.<plugin_id>.*             # Plugin namespace (writable via state_set)
```

### 5.2 Event Methods

```python
# Emit event (requires: event_emit)
# Auto-prefixed with plugin.<plugin_id>. -- do NOT include the prefix
await api.event_emit("connected", {"broker": "mqtt.example.com"})
# Actual event: plugin.my_plugin.connected

# Subscribe to events matching glob (requires: event_subscribe)
# Callback signature: (event_name: str, payload: dict) -> None  (sync or async)
handler_id = await api.event_subscribe("device.connected.*", on_device_connected)

# Unsubscribe
await api.event_unsubscribe(handler_id)
```

**Standard events you can subscribe to:**
```
state.changed                    # Any state change
state.changed.<key>              # Specific key changed
device.connected.<device_id>     # Device came online
device.disconnected.<device_id>  # Device went offline
device.error.<device_id>         # Device error
ui.press.<element_id>            # Button pressed
ui.release.<element_id>          # Button released
ui.change.<element_id>           # Slider/select changed
system.started                   # Engine started
system.stopping                  # Engine shutting down
macro.started.<macro_id>         # Macro execution began
macro.completed.<macro_id>       # Macro finished
```

### 5.3 Action Methods

```python
# Execute a macro by ID and get how it ended (requires: macro_execute):
# "completed", "failed" (a step did not run), "cancelled" or "skipped"
outcome = await api.macro_execute("all_off")

# Send a command to a device (requires: device_command)
result = await api.device_command("projector1", "power_on")
result = await api.device_command("switcher1", "set_input", {"input": 3})

# Add a device of a driver in the plugin's own drivers folder (no capability;
# platform 0.42.0 and later, feature-detect with getattr)
await api.add_device(
    "my_plugin_gateway", "lighting_gateway", "Lighting Gateway", {"host": "127.0.0.1", "port": 9000},
)
```

`add_device(driver_id, device_id, name="", config=None)` adds the device to the project as Add Device would: `config` holds the settings Add Device saves, and `name` defaults to the device ID. From then on it is an ordinary device that the integrator renames, edits and can delete.

- `driver_id` must be a driver in the plugin's own `drivers` folder (section 2). Any other raises `PluginPermissionError`.
- A device ID already in the project raises `ValueError`. Add the device once (the first time the plugin runs in a project, noted in its config) rather than at every start, and catch the error where the device may already be there.
- The device is added before the call returns, unless the platform is applying a project change or stopping at that moment: then it is added right after the change, and a refusal shows only in the log. `start()` runs inside a change when the plugin is enabled, when a project is opened and when a settings change restarts it, and outside one when the server starts or the plugin is updated, so don't rely on the device being there on the next line.

### 5.4 Background Task Methods

```python
# Create a managed async task (auto-cancelled on stop)
task = api.create_task(my_coroutine(), name="my_worker")

# Create a repeating task (auto-cancelled on stop)
# Calls the function (sync or async) every interval_seconds. An interval that
# is no number of seconds above 0 (0, a negative one, words, a bool, NaN,
# infinity) raises ValueError and starts nothing.
task_id = api.create_periodic_task(check_status, interval_seconds=30.0, name="status_check")

# Cancel a periodic task by ID
api.cancel_task(task_id)
```

**Always use `api.create_task()` instead of `asyncio.create_task()`.** The API version tracks tasks for automatic cleanup when the plugin stops.

### 5.5 Configuration

```python
# Read configuration (read-only dict)
config = api.config
broker = api.config.get("broker_host", "localhost")
host = api.config.get("connection", {}).get("host")  # a field inside the "connection" group

# Save updated configuration to project file (the plugin is not restarted).
# Must be JSON-serializable (a non-serializable/cyclic value raises
# PluginPermissionError instead of corrupting the project).
await api.save_config({"broker_host": "new-broker.example.com", "broker_port": 1883})
```

`api.config` holds the saved values as soon as `save_config` is called, so a save built on `api.config` keeps the one before it. The save is written before the call returns, after any other project change being saved at that moment. The exception is a save made while the platform is applying a project change or stopping (from the `start()`, `stop()` or `on_config_changed()` that runs, or from an event handler): that one is written right after the change, and a failure shows only in the log. If the save fails, or the plugin's task is cancelled while the save waits, `api.config` goes back to the saved config, so it never reports an unsaved value. A save still waiting is not written once the plugin has been handed a newer config (the settings form, a restart) or a later save of its own has landed first. Once written, the save fires `system.project.reloaded` as every project change does, except a save made from a handler of that event while the handler runs, so a plugin that saves when it hears the event does not set itself off again.

`api.config` holds each declared login's saved value (section 4, Secrets), and `api.save_config()` moves each one back into the system's login file. Save the whole config as `api.config` gave it; a login that came back empty because it is not saved on this system stays waiting for a person to enter it.

### 5.6 Identity and Logging

```python
# Plugin ID
plugin_id = api.plugin_id  # "my_plugin"

# Current platform
platform = api.platform  # "win_x64", "linux_x64", "linux_arm64", "mac_arm64", "mac_x64" or "unknown"

# Log a message (appears in Programmer IDE System Log)
api.log("Connected to broker", level="info")  # level: "info", "warning", "error", "debug"
```

### 5.7 HTTP Endpoints

```python
from fastapi import APIRouter, HTTPException

# Mount authed routes under /api/plugins/<id>/ext/* (requires: http_endpoints)
# Callers: the Programmer IDE (programmer auth) and the plugin's own panel
# iframe (platform-minted plugin token). Call from start(); routes are mounted
# after start() returns and removed on stop.
router = APIRouter()

@router.get("/status")
async def status():
    return {"ok": True}

api.register_router(router)

# Optional panel_paths keyword (added in platform 0.24.0): mark specific ext
# routes reachable from a STANDALONE room panel (wall tablet / kiosk — it
# holds no programmer credential; the platform admits it once it is approved)
# on a claimed instance. Without it, panel elements
# calling /ext/* only work where the panel is embedded in the authenticated
# Programmer IDE. Each entry is a path glob relative to the /ext mount,
# optionally prefixed with one HTTP method ("GET /streams"); * crosses path
# segments. Declare only what panel elements need (read-only media/signaling
# paths) — a declared route is reachable by anything that can load the panel.
# Keep CRUD routes undeclared; they stay programmer-only. Malformed patterns
# raise ValueError at registration. Plugins using it must set
# min_openavc_version >= 0.24.0.
#     api.register_router(router, panel_paths=["/whep/*", "GET /mjpeg/*"])

# Optional media_paths keyword (added in platform 0.31.0): mark ext routes
# that carry a continuous media stream so they land on the rate limiter's
# media budget (3000/min) instead of its standard one (60/min). One
# low-latency HLS tile spends about 390 requests a minute, so an undeclared
# media route 429s within seconds of the first viewer and the panel shows a
# connection error instead of a picture. Same pattern shape as panel_paths;
# the two are separate lists because they answer different questions -- who
# may reach it, versus how much of it is normal. The media budget is large
# but finite and changes nothing about who may reach the route.
#     api.register_router(router, panel_paths=[...], media_paths=["GET /hls/*"])

# HTTP routes only. A WebSocket route on this router raises ValueError at
# registration, so the plugin does not start (OpenAVC releases after 0.42.1;
# earlier ones mounted it and then refused every connection). For live values,
# publish state with api.state_set() and read openavc:state in the page. For a
# WebSocket, use register_guest_router below and check who is connecting in the
# route itself.

# Proxy an incoming request to another URL (requires: http_endpoints)
# Forwards method, body, query, and headers; refuses internal/loopback hosts
# unless allow_internal=True (explicit opt-in for a plugin's own localhost
# sidecar). What the browser signed in to OpenAVC with (Authorization, Cookie,
# X-API-Key, the plugin token) is not forwarded, and an upstream's cookies do
# not come back (OpenAVC releases after 0.42.1). An upstream with a login of its
# own takes it in the URL: "http://user:password@127.0.0.1:9000/path".
resp = await api.proxy_to("http://127.0.0.1:9000/path", request, allow_internal=True)

# Where is this viewer, and may a cloud-gated feature reach them?
# (requires: http_endpoints; added in platform 0.31.0)
# Returns "local", "remote", or "remote_blocked". A viewer on the LAN is
# answered WITHOUT the entitlement being consulted, so a panel on the
# customer's own network cannot go dark because a lookup was wrong. Keep the
# local branch first and let it return before anything else is read.
where = api.viewer_access(request, "tunnel_video")
if where == "local":
    return cheap_local_answer()
if where == "remote_blocked":
    raise HTTPException(402, "Remote video is not included in this plan.")
return expensive_remote_answer()

# Mount UNAUTHENTICATED routes under /api/plugins/<id>/guest/*
# (requires: guest_endpoints — a separate, bigger grant than http_endpoints;
# added in platform 0.23.0)
guest = APIRouter()

@guest.get("/view/{room_id}")
async def view(room_id: str, key: str = ""):
    if not key_is_valid(room_id, key):
        raise HTTPException(401, "Invalid or missing key")
    ...

api.register_guest_router(guest)
```

Guest routes exist for devices that have no OpenAVC login and can never get
one — a visitor's own laptop, an unattended receiver box that must survive
server restarts. They are reachable by anything that can reach the OpenAVC
HTTP port, even on an instance with authentication configured, so **the plugin
must gate every guest route itself** (a long-lived per-resource key in the
URL, a PIN exchange, or a deliberate decision to serve something harmless
openly). Return `401` on a bad credential — the platform's per-IP rate limiter
counts 401 responses toward its brute-force throttle. Keep guest handlers
minimal and read-only where possible; never expose project mutation, code
execution, or other plugins' data through a guest route. From OpenAVC releases
after 0.42.1, a guest request's body is at most 256 KB: a larger one is
refused with `413` before the handler sees it.

**Guest tokens (code→token exchange, requires: guest_endpoints).** When the
guest credential is something a person types once (a join code, a PIN), don't
make every call re-send it — exchange it for a platform-minted token bound to
`(this plugin, scope)`:

```python
@guest.post("/connect")
async def connect(data: ConnectIn):
    if not self._code_valid(data.code):
        raise HTTPException(401, "Wrong code")          # feeds brute-force throttle
    token, expires_at = api.mint_guest_token(f"session:{data.name}", ttl=4 * 3600)
    return {"token": token, "expires_at": expires_at}

@guest.post("/stream/{name}")
async def stream(name: str, request: Request, token: str = ""):
    if not api.verify_guest_token(token, f"session:{name}"):
        raise HTTPException(401, "Invalid or expired token")
    ...
```

The `scope` string is plugin-defined — bind it to what the token may touch (a
session, a resource, a claimed name) so one guest's token can't act as
another's. Tokens are HMAC-signed with an in-memory per-process secret:
nothing lands on disk, and every token dies on server restart (the guest
re-enters the code). Return `401` on verification failure.

**Top-level short route (`guest_alias`).** A guest URL a human has to *type*
can't look like `/api/plugins/my_plugin/guest/join`. A plugin with
`guest_endpoints` may declare `"guest_alias": "myshare"` in PLUGIN_INFO; the
guest router is then *also* mounted at `/myshare/*` (a route defined as
`@guest.get("/join")` serves at both `/myshare/join` and
`/api/plugins/my_plugin/guest/join`). One lowercase URL segment
(`[a-z][a-z0-9_-]*`, max 32 chars); reserved platform paths (`api`, `panel`,
`programmer`, `pair`, `setup`, ...) are refused at load. If two running
plugins claim the same alias, the first one wins and the loser keeps its
canonical `/guest/*` routes; the same goes for an alias one of the server's
own routes already uses. The loser's page in the Programmer says the short
address is not set up and gives the long one. Alias traffic gets the same
rate-limit tier and 401 accounting as the canonical routes. The Programmer IDE
shows the alias as the plugin's "Guest URL" (the long address while the short
one is not set up). Added in platform 0.23.0.

**Where guests reach you (`guest_path()`, requires: guest_endpoints).** A
plugin that shows its guest address to people (on a display, in a QR code)
asks `api.guest_path()` each time it shows it, rather than building
`/<alias>` itself: it answers `/myshare` while the short address is set up,
and `/api/plugins/my_plugin/guest` when another plugin or a server route
already had `/myshare` when yours started. Inside `start()` it answers the
short address, which the platform sets up right after `start()` returns.
Platform 0.42.0 and later; a plugin that also runs on earlier releases
feature-detects it:

```python
ask = getattr(api, "guest_path", None)
path = ask() if callable(ask) else "/myshare"
```

### 5.8 Connecting to Devices

```python
# Where a connection to AV equipment at `host` leaves from (added in platform
# 0.37.0; no capability needed). Settings > Network > Reach devices through
# can pin device traffic to one adapter on a computer with several networks.
# Returns that adapter's address, or None when no adapter is chosen and for a
# host on this computer (your own sidecar, a local service). A host at a
# 169.254 address gets the adapter's own 169.254 address when it holds one,
# and a host at an IPv6 address one of the adapter's IPv6 addresses (releases
# after 0.42.1). While the chosen adapter has no address at all, or no IPv6
# address for a host at one, it raises ConnectionError, with a sentence naming
# the adapter: handle it as a connection that failed.
# Ask for every connection, not once at start: the address follows DHCP.
ip = api.local_address(host)
local_addr = (ip, 0) if ip else None
reader, writer = await asyncio.open_connection(host, port, local_addr=local_addr)
sock = socket.create_connection((host, port), timeout=5, source_address=local_addr)

# httpx: give the client a transport only when ip is set. A client given a
# transport ignores its own verify/cert/limits/http2/trust_env, so pass those
# to AsyncHTTPTransport as well.
transport = httpx.AsyncHTTPTransport(local_address=ip) if ip else None
client = httpx.AsyncClient(timeout=10.0, transport=transport)
```

Leave connections to services on the internet (a cloud API, a broker hosted
elsewhere) unbound: the chosen adapter may have no route to them. A plugin
that calls `local_address` sets `min_openavc_version` to at least `0.37.0`,
or feature-detects it with `getattr(api, "local_address", None)` and connects
unbound when it is missing. In tests, `PluginTestHarness` answers it by the same
rule from `harness.reach_devices_address`,
`harness.reach_devices_link_local_address` (the adapter's 169.254 address) and
`harness.reach_devices_ipv6_addresses` (a list, in releases after 0.42.1); all
are empty by default, as with no adapter chosen.

```python
# Why a connection to a device failed before it opened, as the device card
# says it (releases after 0.42.1; no capability needed). Pass what connecting
# raised (an OSError, asyncio.TimeoutError or an httpx error). Returns
# {"code": ..., "message": ...}, code one of the device card's offline
# reasons (unreachable, connection_refused, tls_cert_untrusted, ...), or None
# when nothing is known beyond the error itself.
describe = getattr(api, "describe_connection_failure", None)
said = describe(host, port, exc) if describe else None
if said and said["code"] in ("unreachable", "connection_refused"):
    reason = said["message"]
```

It includes what only the platform knows: for a device at a 169.254 address
that the adapter chosen in Reach devices through has no 169.254 address to
reach, the sentence gives the adapter's name and the fix. Some sentences name a device's
settings (Verify SSL Certificate) that what your plugin shows may not have, so
take the codes whose words fit and keep your own words for the rest, and for
every failure on an earlier release (feature-detect it as above, or raise
`min_openavc_version` to the release that has it). Video Panel's MJPEG preview
asks it first (`integrations/video_panel/preview_pull.py`). In tests,
`PluginTestHarness` answers it by the same rule, the 169.254 sentence decided by
`harness.reach_devices_address` and `harness.reach_devices_link_local_address`.

A port the plugin opens itself (a media server, a receiver of its own) binds
where Settings > Network > Accept connections from allows. Routes registered
with `register_router` are served by OpenAVC's own listener and follow it
already.

```python
# Where a listener the plugin opens binds (added in platform 0.42.1; no
# capability needed): "0.0.0.0" for Any network, the chosen adapter's address
# for one adapter, "127.0.0.1" when nothing on the network can connect (This
# computer only, or the chosen adapter is unplugged). Any other answer is also
# the address to give people: a join link, a WebRTC host candidate. Read it at
# start: a change to the choice takes a restart, which starts the plugin again.
read = getattr(api, "listen_address", None)
host = read() if read else "0.0.0.0"   # an earlier platform: every adapter
server = await asyncio.start_server(handle, host, port)
```

In tests, `PluginTestHarness` answers it from
`harness.accept_connections_address`, `"0.0.0.0"` by default.

---

## 6. Plugin Lifecycle

### 6.1 Required Methods

```python
class MyPlugin:
    PLUGIN_INFO = { ... }

    async def start(self, api):
        """Called when the plugin is enabled.
        Store the api reference. Begin operation: subscribe to
        events/state, start background tasks, open connections.
        """
        self.api = api
        # ... setup code ...

    async def stop(self, reason=None):
        """Called when the platform stops the plugin: it was switched off,
        its settings changed, the server is stopping (6.1.1 lists every
        reason). Close external connections and release hardware here.
        State keys, subscriptions, and tasks are cleaned up automatically.
        """
        # ... teardown code ...
```

**`stop()` is also called after a `start()` that failed or timed out**, so
write it to tolerate a half-built plugin: guard anything `start()` assigns
(`if self._proc is not None:`) rather than assuming it exists. This is the only
chance to release something `start()` opened before it was interrupted — a
child process, a socket, a serial port — because nothing else holds a reference
to it. The platform bounds the call and logs anything it raises, so a `stop()`
that trips over a missing attribute costs a log line and nothing more.

#### 6.1.1 Why the plugin is stopped

From platform 0.42.0, a `stop()` that declares a `reason`
parameter is handed why the platform is stopping the plugin:

| `reason` | When |
|----------|------|
| `switched_off` | The plugin was switched off: in the Programmer, by the AI assistant, or by loading a project that has it switched off. |
| `not_in_project` | The project no longer lists the plugin: its settings were removed from the project, or a project was loaded that does not have it. |
| `removed` | The plugin is being uninstalled while it runs. A plugin the project has switched on must be switched off before it can be uninstalled, so most plugins hear `switched_off` first and are not running when they are removed. |
| `settings` | The plugin is being restarted to take new settings. `start()` follows. |
| `update` | A new version of the plugin is being installed. The new version's `start()` follows; when it does not start, the previous version is put back and its `start()` runs again. |
| `server_stopping` | The server is stopping or restarting. |
| `failures` | The platform stopped the plugin after 10 consecutive callback failures (6.5). |
| `start_failed` | The plugin's own `start()` raised or timed out. |

Most plugins close the same things whatever the reason and can ignore it. It
matters to a plugin that keeps something running outside the server, such as a
helper process, and wants to leave it running through a restart or an update
and end it only when someone switches the plugin off:

```python
    async def stop(self, reason=None):
        await self.connection.close()
        if reason == "switched_off":
            await end_helper(self.api.config)
```

Write the parameter as `reason=None`. An earlier platform calls `stop()` with
nothing, so the plugin runs there as it did and needs no `min_openavc_version`.
The platform passes `reason` by keyword, and only to a `stop()` that declares a
parameter of that name: a `stop(self)` is called as before, and so is a
`stop(self, **kwargs)`.

A plugin that is not running has no instance to stop. See
`on_switched_off_while_stopped` in 6.2 for the plugin that is switched off
while it is not running.

**`start()` returns as soon as the plugin is set up; it never waits on the
network.** Saving the plugin's settings restarts it and waits for `start()`
before the Save button finishes, and the platform gives `start()` 30 seconds
before it reports the plugin as failed. A connection to a broker, a cloud
service or a device goes in a task (`api.create_task()`), which reports how it
is going through the plugin's state and `health_check()`: an address that drops
packets would otherwise hold every save for the full 30 seconds. MQTT Bridge is
the example: its first broker connection runs in a task, each attempt is
bounded, and its card says why it is not connected.

**When `start()` can't go on because of something the integrator can put
right** (an API key not entered, a device not connected, a native library not
installed), raise `PluginRefusal` with a sentence that says what to do. The
plugin's card in the Programmer shows it, and the AI assistant answers with it
as written, so the assistant can tell the integrator what to change. Anything
else `start()` raises still shows on the card, but the assistant is told only
that the plugin couldn't start and that the Programmer's Log has the details.
`PluginRefusal` is new in platform 0.38.0; import it with a fallback, and the
plugin needs no `min_openavc_version` for it (on an earlier release the card
shows the sentence as before):

```python
try:
    from openavc.core.plugin_api import PluginRefusal
except ImportError:  # OpenAVC before 0.38.0
    PluginRefusal = RuntimeError


class WeatherPlugin:
    async def start(self, api):
        self.api = api
        if not api.config.get("api_key"):
            raise PluginRefusal("Enter the weather service API key in this plugin's settings.")
```

### 6.2 Optional Methods

```python
    async def health_check(self):
        """Called periodically to check plugin health.
        Return a dict with 'status' and 'message'.
        Status: 'ok', 'degraded', or 'error'.
        """
        if self.connected:
            return {"status": "ok", "message": "Connected to broker"}
        return {"status": "error", "message": "Broker connection lost"}

    async def on_config_changed(self, new_config):
        """Optional. Hot-apply a config change without a restart.

        Without this hook, saving config stops and restarts the plugin.
        With it, the platform swaps self.api.config to the new values and
        awaits the hook. Return True = handled (no restart); False or an
        exception = the platform falls back to the normal restart. Define
        it when a restart is disruptive (open hardware handles, live
        connections) — rebuild subscriptions/renders from the new config
        and keep the hardware open.
        """
        await self.rebuild_from_config()
        return True

    @classmethod
    def validate_config(cls, config):
        """Optional. Name what a proposed config gets wrong, before it is saved.

        OpenAVC calls this on the class (the plugin may not be running) when
        the IDE or the AI saves this plugin's config, after the CONFIG_SCHEMA
        type check. Return a list of sentences, one per part the plugin would
        skip or misread, each naming that part and what happens to it; an
        empty list means the plugin can use the config as written. A save that
        adds a problem is refused with your sentences; a problem the stored
        config already had is saved and reported back as `config_problems`, so
        a project that arrived with one can still be edited. A project load is
        not checked. You are handed a copy. Keep it synchronous and
        side-effect free, and never refuse a shape your own editor saves while
        someone is still filling it in. Anything other than a list, or a raise,
        counts as no opinion. Optional: older OpenAVC never calls it, and a
        plugin without it is never checked, so adding it raises no
        `min_openavc_version`.
        """
        problems = []
        if not isinstance(config.get("rules", []), list):
            problems.append("rules is not a list, so no rule runs.")
        return problems

    @classmethod
    def config_references(cls, config):
        """Optional. Name each macro, device and state key a layout no
        CONFIG_SCHEMA describes uses.

        Before a macro or a device is deleted, OpenAVC lists what still uses
        it: a `macro_ref`, `device_ref` or `state_key` settings field is read
        for you, and this names the rest (a control surface's keys). Return
        one entry per place and part: {"type": "macro_ref" | "device_ref" |
        "state_key", "value": <macro id, device id or state key>, "where":
        <the place, in your plugin's own words>}. The list reads
        "Plugin "<name>": <where>", once per place for a device. OpenAVC
        calls it on the class, whether or not the plugin is running, each
        time a macro or a device is deleted, with a copy of the saved
        settings. Keep it synchronous, quick and side-effect free, and name
        only what the plugin really runs. An entry with no value or no place
        is skipped; a raise, or anything other than a list, names nothing and
        is logged. Optional: older OpenAVC never calls it, so it raises no
        `min_openavc_version`.
        """
        return [
            {"type": "macro_ref", "value": rule["macro"], "where": f"Rule {i + 1}"}
            for i, rule in enumerate(config.get("rules", []))
            if isinstance(rule, dict) and rule.get("macro")
        ]

    @classmethod
    async def on_switched_off_while_stopped(cls, config):
        """Optional. The plugin was switched off while it was not running.

        A plugin is not running, though the project has it switched on, when
        its start() failed or the platform stopped it after repeated callback
        failures. When someone then switches it off (the Programmer, the AI
        assistant, a loaded project that has it switched off), there is no
        instance to call stop() on, so OpenAVC calls this on the class. A
        running plugin is told through stop(reason="switched_off") instead,
        never both. You are handed a copy of the plugin's saved settings,
        with saved logins filled in, and no api. It must be async; the
        platform gives it 10 seconds and logs anything it raises. Define it
        when stop() does something for "switched_off" that still has to
        happen when the plugin is not running. Optional: an earlier platform
        never calls it, so adding it raises no `min_openavc_version`.
        """
        await end_helper(config)
```

### 6.3 Lifecycle Flow

1. **Discovery:** Plugin loader scans `plugin_repo/` at startup and takes each folder's plugin class from the first of its files that holds a class with `PLUGIN_INFO` (`__init__.py`, `<folder>_plugin.py`, then the other `.py` files by name).
2. **Validation:** `PLUGIN_INFO` checked for required fields, valid capabilities, compatible license, platform support.
3. **Enable:** User enables plugin in IDE. A required field with no default and no value is listed on the plugin's page ("Needs: Host") until it is filled in.
4. **Start:** `PluginAPI` created with declared capabilities. `start(api)` called.
5. **Running:** Plugin responds to state changes, events, etc. Config changes call `on_config_changed` when defined (hot apply); otherwise they trigger a restart.
6. **Stop:** `stop()` called, with the reason when it takes one (6.1.1). All subscriptions, state keys, and background tasks automatically cleaned up.

### 6.4 Automatic Cleanup

When a plugin stops, the system automatically:
- Removes all state subscriptions
- Removes all event subscriptions
- Deletes all state keys under `plugin.<id>.*`
- Cancels all managed tasks and periodic tasks

You do not need to manually unsubscribe or delete state keys in `stop()`. You only need to close external connections and release hardware.

### 6.5 Callback Failure Protection

If a plugin's callbacks fail 10 consecutive times, the plugin is automatically disabled. The counter resets on any successful callback. Implement proper error handling in callbacks to prevent this.

### 6.6 Hot Reload

Two distinct things get called "reload":

- **Config reload** (user toggles enable, edits config in the IDE, project file changes). The platform calls `stop()`, then instantiates a new plugin from the cached class and calls `start()` with the new config. The plugin file is **not** re-read; code edits do not take effect.
- **Code reload** (server restart, fresh plugin scan). The platform re-executes the plugin file via `importlib`. A new module object and a new class object replace the cached ones. Module-level state (globals, top-level caches) is reset.

Two things to avoid:

- **Don't cache `type(self)` or the plugin class outside the platform's registry.** After a code reload, the registry holds the new class; any external cache still holds the old one. `isinstance(new_instance, OldClass)` returns False, and method lookup against the stale class runs old code.
- **Don't rely on module-level state surviving a code reload.** Counters or caches defined at the top of your plugin file are reset when the file is re-executed. Put long-lived state on the instance (`self.foo`) so each `start()` rebuilds it.

---

## 7. Extensions (UI Integration)

Plugins can extend the Programmer IDE with UI elements by defining an `EXTENSIONS` class attribute.

**Validation (enforced at enable time and by `validate.py`):** `EXTENSIONS` must be a dict. Each key must be one of `views`, `device_panels`, `status_cards`, `context_actions`, `panel_elements`, and each value must be a list of dicts. Every entry needs an identifier — `id` for all types except `panel_elements`, which uses `type` — and that identifier must be unique within its type in your plugin; another plugin may use the same one. A malformed `EXTENSIONS` makes the plugin fail to enable (it won't silently break the extensions other plugins contribute), and none of its entries reach the IDE or the panel.

**Fields (checked by `validate.py`; OpenAVC still starts a plugin that breaks them):** each entry may hold only the fields its type documents below, and `validate.py` names a misspelled or unknown one. A view and a device panel need a `renderer` (a view: `surface`, `state_table`, `log`, `video_streams` or `page`; a device panel: `state_table` or `log`), and a `page` view needs its `page` file (7.2.1); a context action's `context` is `global`, `device` or `plugin`. Every state key an entry names must be one of the plugin's own, under `plugin.<plugin_id>.`: a `state_pattern`, a status card metric's `key`, a panel element setting's `options_source`. OpenAVC serves one outside it as the namespace's own pattern, or leaves the metric or the options off. A panel element's `type` takes letters, digits, `_` and `-` only.

### 7.1 Status Cards

Compact metric cards shown on the Dashboard.

```python
EXTENSIONS = {
    "status_cards": [
        {
            "id": "mqtt_status",            # Unique within plugin
            "label": "MQTT Bridge",         # Card title
            "icon": "activity",             # Lucide icon name (https://lucide.dev)
            "metrics": [
                {"key": "plugin.mqtt.connected", "label": "Connected", "format": "boolean"},
                {"key": "plugin.mqtt.messages_in", "label": "Messages In", "format": "number"},
                {"key": "plugin.mqtt.messages_out", "label": "Messages Out", "format": "number"},
            ],
        },
    ],
}
```

### 7.2 Views

Top-level sidebar views.

```python
EXTENSIONS = {
    "views": [
        {
            "id": "mqtt_monitor",
            "label": "MQTT Monitor",       # Sidebar label
            "icon": "activity",             # Lucide icon name
            "renderer": "state_table",      # surface | state_table | log | video_streams | page
            "state_pattern": "plugin.mqtt.*",  # For state_table renderer
        },
    ],
}
```

`video_streams` is a screen the IDE ships rather than one the plugin draws
(the streams REST client is already part of the IDE). Declaring it is what puts
Video Streams in the sidebar; a system without the plugin gains no entry. It
takes no other fields, and only `video_panel` has a reason to ask for it.

#### 7.2.1 A page of the plugin's own (`renderer: "page"`)

For an editor or a dashboard the built-in kinds cannot draw, the plugin ships its own HTML page. The IDE lists the view in the sidebar and shows the page in a sandboxed iframe that fills the view. Platform 0.42.0 and later; an earlier one lists the view and says its renderer is not supported.

```python
EXTENSIONS = {
    "views": [
        {
            "id": "designer",
            "label": "Widget Designer",
            "renderer": "page",
            "page": "ui/designer.html",                    # required: a file in the plugin's folder
            "state_pattern": "plugin.my_plugin.design.*",  # optional: the own state keys the page is sent (default: all)
            "sandbox_permissions": ["allow-same-origin"],  # optional, same tokens as a panel element (section 10)
            "allow_features": ["fullscreen"],              # optional, same tokens as a panel element
            "ext_auth": True,                              # optional: hand the page a token for the plugin's /ext/* routes
        },
    ],
}
```

- `page` is a relative path to an `.html` file inside the plugin's folder, with `/` between folders: no leading `/`, no `..`, no folder starting with `.`. It and everything it loads are served from `/api/plugins/{plugin_id}/files/{path}`, so relative links work.
- The iframe is `sandbox="allow-scripts"` plus the `sandbox_permissions` declared, cut down by the server to the panel element lists (section 10, Security). A page that calls the plugin's own routes needs `allow-same-origin` (a trust grant, shown with the plugin's permissions) and `ext_auth`.

**Messages the page receives** (`window.addEventListener('message', ...)`, read `event.data`):

| Type | When | Payload |
|------|------|---------|
| `openavc:init` | The page loaded, or asked with `openavc:request-init` | `{plugin_id, view_id, theme, scheme, state, ext_token}` |
| `openavc:state` | One of the plugin's own state keys changed | `{key, value}`; `value` is `null` when the key is gone |
| `openavc:theme` | The IDE's theme changed while the page is open | `{theme, scheme}` |
| `openavc:token` | A few minutes before the token ends | `{ext_token}`: the next one |

`theme` is a dict of the IDE's CSS variables and `scheme` is `"dark"` or `"light"`. Set each variable on `document.documentElement` and the page matches the IDE in both themes: `--bg-base`, `--bg-surface`, `--bg-elevated`, `--bg-hover`, `--bg-selected`, `--text-primary`, `--text-secondary`, `--text-muted`, `--text-on-accent`, `--accent`, `--accent-hover`, `--accent-dim`, `--accent-bg`, `--accent-bg-hover`, `--color-success`, `--color-warning`, `--color-error`, `--color-info` (each with a `-bg` version), `--border-color`, `--border-radius`, `--font-family`, `--font-mono`, `--font-size-sm`, `--font-size-base`, `--font-size-lg`.

`state` is the plugin's own state (`plugin.<plugin_id>.*`, or what `state_pattern` matches). There is no live socket for plugin routes: publish what the page should follow with `api.state_set()` and read it from `openavc:state`.

**Messages the page sends** (`parent.postMessage({...}, '*')`):

| Type | Purpose | Payload |
|------|---------|---------|
| `openavc:unsaved` | Say whether the page holds unsaved changes | `{unsaved}`: `true` or `false` |
| `openavc:navigate` | Open another IDE view | `{view}`: `dashboard`, `project`, `devices`, `variables`, `ui-builder`, `macros`, `scripts`, `plugins`, `isc`, `ai`, `cloud`, `log`, `settings`, `updates` |
| `openavc:request-init` | Ask for `openavc:init` again, with a new token | none |
| `openavc:error` | Show the person a failure | `{message}` |

While the page has said `unsaved: true`, the IDE asks before leaving the view (Stay / Discard & Leave) and the browser asks before the tab closes; send `unsaved: false` once saved. The page is loaded again each time the view opens, so keep what must last on the server. Key presses in the page stay in the page (its own shortcuts and undo). The panel element bridge (`openavc:action`) is not part of a page: a page acts through the plugin's own routes.

The mouse wheel is the page's own too. In the IDE, scrolling over a number box that has the cursor leaves its number alone: the box lets go of the cursor first. A page with number boxes adds it:

```javascript
document.addEventListener('wheel', (event) => {
  const box = event.target;
  if (box.tagName === 'INPUT' && box.type === 'number' && box === document.activeElement) box.blur();
}, { capture: true, passive: true });
```

**Calling the plugin's own routes** (registered with `api.register_router()`, section 5):

```javascript
// .../files/ui/designer.html -> .../ext
const EXT = location.pathname.replace(/\/files\/.*$/, '/ext');
let token;
window.addEventListener('message', (event) => {
  const msg = event.data;
  if (msg.type === 'openavc:init' || msg.type === 'openavc:token') token = msg.ext_token;
});
async function getDesign() {
  const res = await fetch(EXT + '/design', {
    headers: token ? { 'x-openavc-plugin-token': token } : {},
  });
  if (res.status === 401) { parent.postMessage({ type: 'openavc:request-init' }, '*'); return null; }
  return res.json();
}
```

On a system with no Programmer password the token is absent and the routes need none. The page cannot send the IDE's own sign-in, so a route called without the token answers 401 there.

### 7.3 Device Panels

Panels shown on device detail pages, scoped to matching devices.

```python
EXTENSIONS = {
    "device_panels": [
        {
            "id": "dante_channels",
            "label": "Dante Audio Channels",
            "icon": "music",
            "match": {
                "driver_id": "dante_*",     # Glob match
                "category": "audio",        # Optional filter
            },
            "renderer": "state_table",
            "state_pattern": "plugin.dante.device.{device_id}.*",
        },
    ],
}
```

### 7.4 Context Actions

Action buttons in the Programmer IDE. Clicking one emits an event your plugin subscribes to.

```python
EXTENSIONS = {
    "context_actions": [
        {
            "id": "scan_network",
            "label": "Scan Dante Network",
            "icon": "search",
            "context": "global",            # global | device | plugin
            "event": "action.scan_network", # Emits: plugin.<id>.action.scan_network
        },
        {
            "id": "clear_routes",
            "label": "Clear All Routes",
            "icon": "x-circle",
            "context": "plugin",
            "event": "action.clear_routes",
            "confirm": "Clear every route?", # Asked before the event is sent
        },
        {
            "id": "identify",
            "label": "Identify on Dante",
            "icon": "eye",
            "context": "device",
            "match": {"driver_id": "dante_*"},
            "event": "action.identify",     # Payload includes {device_id: "..."}
        },
    ],
}
```

An action's `context` decides where it is drawn and what its event's payload holds:

| `context` | Drawn on | Payload |
|---|---|---|
| `device` | the page of each device whose driver its `match.driver_id` glob names (every device page when it has no `match`) | `{"device_id": "<the device's id>"}` |
| `global`, `plugin` | the plugin's own page in the Plugins view, under **Actions** | `{}` |

An action with any other `context` is drawn nowhere; the plugin still enables.

`event` is `action.<name>`. The IDE sends `<name>`, and OpenAVC emits `plugin.<id>.action.<name>`. A name is a letter followed by letters, digits, `_` or `-`. Any other name is refused when the button is clicked, and the IDE shows the refusal below the buttons.

`confirm` is optional: a question the IDE asks before it sends the event, answered with Cancel or the action's label. Give one to an action that throws work away, such as clearing every route.

An older OpenAVC draws only `device` actions and does not read `confirm`: there a `global` or `plugin` action has no button and nothing else changes, so declaring either needs no `min_openavc_version` raise.

Subscribe to context action events in `start()`:

```python
async def start(self, api):
    self.api = api
    await self.api.event_subscribe("plugin.my_plugin.action.*", self.on_action)

async def on_action(self, event, payload):
    if event.endswith("scan_network"):
        # Handle scan
        pass
```

---

## 8. Macro Actions

Plugins can register new macro action types that show up in the macro builder and run inside the macro engine alongside built-in actions like `device.command` and `state.set`.

Use this for actions that aren't tied to a single device — playing a sound on every panel, sending a notification, posting to Slack, triggering a scene on an external system.

### 8.1 Declaration

Define `MACRO_ACTIONS` as a class-level dict. Each entry maps an action type string to a handler method name plus a parameter schema for the macro builder.

```python
class AudioPlayerPlugin:

    PLUGIN_INFO = {
        "id": "audio_player",
        "name": "Audio Player",
        ...
    }

    MACRO_ACTIONS = {
        "audio_player.play": {
            "label": "Play Sound",
            "description": "Play a sound on every panel with the Audio Player element",
            "icon": "volume-2",                 # Lucide icon name (optional)
            "handler": "action_play",            # method name on this class
            "params": [
                {
                    "key": "sound",
                    "type": "select",
                    "label": "Sound",
                    "required": True,
                    "options_source": "plugin.audio_player.sounds",
                },
                {
                    "key": "volume",
                    "type": "float",
                    "label": "Volume",
                    "default": 1.0,
                    "min": 0.0,
                    "max": 1.0,
                    "step": 0.1,
                },
            ],
        },
        "audio_player.stop": {
            "label": "Stop All Sounds",
            "handler": "action_stop",
            "params": [],
        },
    }

    async def action_play(self, params, context):
        sound = params["sound"]
        volume = params.get("volume", 1.0)
        # Plugin already has self.api from start() — write play_request, etc.
        ...

    async def action_stop(self, params, context):
        ...
```

### 8.2 Action Naming

Every action type must be **prefixed with the plugin's id** followed by a dot. The suffix must be lowercase letters, digits, or underscores (`audio_player.play`, `mqtt_bridge.publish`, `slack.send_message`). The validator rejects anything else at load time, which prevents two plugins from claiming the same action name.

### 8.3 Param Schema

Each param entry supports the following fields:

| Field | Required | Notes |
|-------|----------|-------|
| `key` | Yes | The key under `step.params`. Must be unique within the action. |
| `type` | Yes | One of: `string`, `text`, `integer`, `float`, `boolean`, `select`, `color`, `state_key`, `macro_ref`, `device_ref`, `command_ref`, `group`, `mapping_list`. This list is `VALID_CONFIG_TYPES` in `validate.py` — `group` is a heading rather than a value, and `mapping_list` is the repeatable row list (see the example above; it needs an `item_schema`). |
| `label` | No | Human-readable label in the macro builder form. |
| `description` | No | Inline help text under the field. |
| `required` | No | Marks the field with a red asterisk. |
| `default` | No | Initial value when a new step is added. |
| `min`, `max`, `step` | No | Numeric input constraints. |
| `options` | For `select` | Array of `{value, label}` for static dropdowns. |
| `options_source` | For `select` | State key that holds a JSON list, populated dynamically by the plugin. The list may be plain strings (`["a","b"]`) or `{value, label}` objects. Either `options` or `options_source` is required for `select`. A row may also say more than "here is a choice" — see below. |

Field types `text`, `integer`, `float`, and `select` also support **dynamic values**: a user can switch the field into "$var.foo" mode and the macro engine will resolve it from state at runtime before invoking the handler.

### 8.4 Handler Signature

```python
async def handler(self, params: dict, context: dict) -> None:
    ...
```

- `params` is the resolved parameter dict (with `$var.foo` already looked up).
- `context` is the macro execution context (currently used for trigger payloads).
- Handlers must be `async`. The validator rejects plain `def` methods.
- Raise to fail the step. The error message is shown in the macro builder and emitted as a `macro.step_error.<macro_id>` event with the plugin id in the context.

### 8.5 Lifecycle

Actions register automatically when the plugin starts and unregister when it stops. There is no API call to make — the platform reads `MACRO_ACTIONS` from the class. If a project file references an action whose plugin isn't installed or enabled, the macro builder shows a "Missing plugin" warning on the affected steps and the macro fails at that step if run.

### 8.6 No Capability Required

`MACRO_ACTIONS` is purely declarative, like `EXTENSIONS`. The handler runs in the plugin's own code with whatever `self.api` permissions you declared in `capabilities`.

---

## 9. Script API

Plugins can expose methods that user scripts call as `openavc.plugins.<plugin_id>.<method>(...)`. Same shape as the macro action declaration but with a different runtime — scripts call methods like normal Python functions (positional + keyword arguments) instead of dispatching through the macro engine with a uniform params dict.

Use this to give script authors a clean Pythonic interface to plugin behavior. A user writing a script shouldn't have to construct JSON state writes to play a sound; they should be able to write `await plugins.audio_player.play("chime_soft", volume=0.6)`.

### 9.1 Declaration

```python
class AudioPlayerPlugin:

    PLUGIN_INFO = {
        "id": "audio_player",
        "name": "Audio Player",
        ...
    }

    SCRIPT_API = {
        "play": {
            "handler": "script_play",
            "doc": "Play a sound on every panel with the Audio Player element.",
        },
        "stop": {
            "handler": "script_stop",
            "doc": "Stop currently-playing sounds on every panel.",
        },
        "list_sounds": {
            "handler": "script_list_sounds",
            "doc": "Return the list of available sounds.",
            "sync": True,    # handler is `def`, not `async def`
        },
    }

    async def script_play(self, sound: str, volume: float = 1.0) -> None:
        # Reuse the macro action handler; signature differs
        await self.action_play({"sound": sound, "volume": volume}, {})

    async def script_stop(self) -> None:
        await self.action_stop({}, {})

    def script_list_sounds(self) -> list[dict]:
        return list(self._builtin_sounds)
```

### 9.2 Method and Plugin Naming

The plugin id and every method name must be valid Python identifiers (lowercase start, letters/digits/underscores only). Names beginning with underscore are rejected so plugins can't shadow proxy machinery. The validator catches all of this at load time.

If your plugin id has dashes or other illegal-in-Python characters, declaring `SCRIPT_API` will fail validation. Pick an identifier-friendly id — `audio_player`, not `audio-player`.

### 9.3 Async vs Sync Handlers

Default is async. Set `"sync": True` when the handler is a regular `def`. The validator enforces that the flag matches the actual method type — mismatches fail to load with a clear error.

Mixed plugins are normal: most methods async (because they touch state, await macros, etc.), but quick read-only accessors like `list_sounds` can stay sync.

### 9.4 Method Signatures

Pure Python — positional args, keyword args, defaults, type hints all work. No `(params, context)` envelope (that's macro actions). Scripts call them like any other function:

```python
from openavc import plugins, on_event

@on_event("ui.press.lobby_chime")
async def on_press(event):
    await plugins.audio_player.play("chime_soft", volume=0.6)
    await plugins.audio_player.list_sounds()  # sync, no await
```

Raised exceptions propagate to the script and surface in the System Log.

### 9.5 Lifecycle and Capabilities

`SCRIPT_API` is purely declarative. No capability declaration is required to declare methods, and no API call is needed to register them. Methods are picked up at plugin start and removed at plugin stop. They run as the plugin instance, with whatever capabilities you declared in `PLUGIN_INFO`.

When a plugin stops, scripts that still hold a reference to `plugins.<plugin_id>` get an `AttributeError` on subsequent attribute access ("not currently running"). When a plugin isn't installed at all, `plugins.<plugin_id>` raises `AttributeError` ("not installed or not currently running"). Both error messages are explicit so script authors can fix typos and missing-plugin issues quickly.

### 9.6 Sharing Code with Macro Actions

A plugin can expose the same behavior as both a macro action and a script method. The cleanest pattern is to keep the underlying logic in a private helper (or in the macro action handler) and have the script-API method delegate:

```python
async def action_play(self, params: dict, _context: dict) -> None:
    await self._do_play(params["sound"], params.get("volume", 1.0))

async def script_play(self, sound: str, volume: float = 1.0) -> None:
    await self._do_play(sound, volume)

async def _do_play(self, sound: str, volume: float) -> None:
    # actual work here
    ...
```

This keeps the two surfaces in sync without forcing one to call into the other.

---

## 10. Panel Elements (Custom UI)

Plugins can provide custom HTML/CSS/JS UI elements for touch panels via iframes.

### 10.1 Declaration

```python
EXTENSIONS = {
    "panel_elements": [
        {
            "type": "status_display",           # Unique in this plugin; also names the file: panel/status_display.html
            "label": "Status Display",          # Shown in Element Palette
            "renderer": "iframe",               # Only "iframe" supported
            "default_size": {"w": 25, "h": 25},   # % of the page, when dropped
            "config_schema": [
                {"key": "title", "type": "string", "label": "Title", "default": "Status"},
                {"key": "state_key", "type": "state_key", "label": "State Key", "default": ""},
            ],
            # Optional: "sandbox_permissions" and "allow_features" (see Security below), and
            # "ext_auth": True when the page calls the plugin's own /ext/* routes
            # (the panel hands it a token for them in openavc:init).
        },
    ],
}
```

### 10.2 File Placement

Place panel files in a `panel/` subdirectory within your plugin directory. The
panel loads `panel/<type>.html` for each element — the HTML file **must** be
named to match the element's `type` (there is no separate URL field). A `type`
holds letters, digits, underscores and hyphens only; the Element Palette does
not offer an element of any other type, and the panel draws a placeholder for
one already on a page:

```
my_plugin/
├── my_plugin_plugin.py
└── panel/
    ├── status_display.html   # matches "type": "status_display"
    ├── style.css
    └── app.js
```

### 10.3 Communication API

The iframe communicates with the panel via `postMessage`.

**Messages received by iframe:**

| Type | When | Payload |
|------|------|---------|
| `openavc:init` | Once, on iframe load | `{config, theme, state, elementId, grant}` — `state` is a snapshot of this plugin's own namespace (`plugin.<plugin_id>.*`) plus whatever the element was granted; `grant` is `{devices, variables, macros, navigate}` |
| `openavc:state` | When a key this element may see changes | `{key, value}` — the same scope as the init snapshot, so a key absent there never arrives as an update |
| `openavc:theme` | When the panel's colours change while the iframe stays open | `{theme}` — the same CSS variables `openavc:init` carries, with their new values |

Apply the theme variables from `openavc:init` and again from each `openavc:theme`, so the element follows a theme saved in the Theme Studio or a switch to another theme. Handle `openavc:theme` on its own rather than re-running your init: it arrives while your element is already running. A change that draws the page again reloads the iframe instead, and the new colours arrive in `openavc:init`. An older OpenAVC never sends `openavc:theme`, and the element keeps the colours it opened on there, so handling it needs no `min_openavc_version` raise.

**Messages sent by iframe:**

Commands, state writes and macros use `type: "openavc:action"`, with an `action` field selecting the operation. Changing pages and saying somebody is there have types of their own.

| Type | `action` | Purpose | Payload |
|------|----------|---------|---------|
| `openavc:action` | `device.command` | Send a device command | `{device, command, params}` |
| `openavc:action` | `state.set` | Write a state value | `{key, value}` |
| `openavc:action` | `macro.run` | Run a macro | `{macro}` |
| `openavc:navigate` | — | Navigate to a page | `{page}` |
| `openavc:activity` | — | Say somebody is using the element | — |

**Somebody using your element keeps the panel awake.** In OpenAVC releases after 0.42.1, a tap, a click or a key inside the element resets the panel's idle timer and a Remote Access session's idle clock, with nothing to send. Send `openavc:activity` for what the panel cannot see: scrolling, or a drag held for more than a few seconds. On 0.42.1 and earlier, and in a tablet browser too old to report a tap, only a message from the element counts (any message), so an element whose controls send the panel nothing, such as buttons that only call the plugin's own routes, sends it on `pointerdown` too:

```javascript
document.addEventListener("pointerdown", () => {
    window.parent.postMessage({ type: "openavc:activity" }, "*");
});
```

A message counts only while the element has the focus, which it gets from a tap inside it and loses to a tap anywhere else, so an element nobody is touching cannot hold a panel awake.

**This bridge is gated by the element's grant, not by your plugin's `capabilities`.** Whoever places your element on a page ticks the devices and variables it may reach, plus switches for running a macro and changing pages ("Can reach" in the UI Builder properties panel). Your declared `capabilities` still gate the server-side PluginAPI; they have no effect here.

- `device.command` — only a device on the element's list.
- `state.set` — your own `plugin.<plugin_id>.*` keys always (that state is your plugin's), and `var.<name>` only when that variable is on the list. `device.*`, `system.*`, `isc.*`, `ui.*` and another plugin's namespace are always dropped.
- `macro.run` / `openavc:navigate` — only with the matching switch.

An element can be placed with nothing granted, and that is the default. **Read `grant` out of `openavc:init` and adapt** rather than assuming a device is reachable: hide the control you cannot use. A dropped action logs a `[panel]` console warning and returns nothing your code can catch.

**Example iframe JavaScript:**

```javascript
window.addEventListener("message", (event) => {
    if (event.data.type === "openavc:init") {
        const { config, theme, state, elementId, grant } = event.data;
        // Initialize from the config, the theme, and the state this element
        // may see. Use `grant` to hide anything it was not given:
        //   if (!grant.devices.includes("projector1")) hidePowerButton();
    }
    if (event.data.type === "openavc:state") {
        const { key, value } = event.data;
        // Update display based on state change
    }
});

// Send a device command
window.parent.postMessage({
    type: "openavc:action",
    action: "device.command",
    device: "projector1",
    command: "power_on",
    params: {}
}, "*");

// Write a state key
window.parent.postMessage({
    type: "openavc:action",
    action: "state.set",
    key: "plugin.my_plugin.foo",
    value: "bar"
}, "*");
```

**Security:** By default, iframes are sandboxed with `allow-scripts` only and run with an **opaque origin** — no parent DOM access, no cookies / localStorage / sessionStorage, no credentialed fetch requests to the host, no navigating the parent page. All interaction with the panel goes through the postMessage API above.

A panel element can opt into extra permissions with two optional fields on its declaration. The server filters both against whitelists; unknown tokens are dropped with a warning in the system log.

| Field | Allowed tokens | Deliberately excluded |
|-------|----------------|-----------------------|
| `sandbox_permissions` (extra `iframe.sandbox` tokens) | `allow-same-origin`, `allow-forms`, `allow-modals`, `allow-popups` | `allow-top-navigation`, `allow-popups-to-escape-sandbox`, `allow-pointer-lock` (sandbox escapes) |
| `allow_features` (Permissions-Policy tokens) | `autoplay`, `encrypted-media`, `fullscreen`, `picture-in-picture` | `camera`, `microphone`, `geolocation` (sensor access) |

**`allow-same-origin` is a trust grant.** Combined with the always-present `allow-scripts`, it gives the element's UI the same origin as the panel page — its storage and credentialed fetches — effectively removing the iframe sandbox boundary in the browser. That is an accepted posture (a plugin is already arbitrary Python on the server; the sandbox is defense-in-depth, not the trust boundary), but it is part of the trust a user extends at install time: the Programmer IDE surfaces each plugin's sandbox permissions alongside its capabilities, and review expects a plugin declaring `allow-same-origin` to clearly need it (same-origin fetches or storage). Declare it only when the element cannot work without it.

---

## 11. Surface Layout (Control Surfaces)

Control surface plugins (Stream Deck, MIDI controllers) declare their physical layout so the IDE can show a visual configurator.

### Grid Layout (Button Panels)

```python
SURFACE_LAYOUT = {
    "type": "grid",
    "rows": 2,                   # Number of button rows
    "columns": 4,                # Number of button columns
    "key_size_px": 72,           # Button size in pixels
    "key_spacing_px": 4,         # Gap between buttons
    "supports_pages": True,      # Multi-page button assignment
    "max_pages": 10,             # Static-grid plugins only (see below)
    # Device-backed surfaces only (all three optional):
    "requires_device": True,                  # editor renders only for real units
    "device_label": "Stream Deck",            # noun used in the editor chrome
    "virtual_models": ["Stream Deck Neo"],    # enables the add-virtual-unit flow
    "network": True,                          # enables the add-network-unit flow
}
```

**Network units (`"network": True`):** the editor offers "Add network deck" flows (empty state, deck inspector, and status cards for configured-but-offline entries). The plugin must then: read a top-level `network_decks: [{host, port?, serial?}]` config array (explicit opt-in — never auto-attach to LAN devices), serve two ext routes — `POST ext/network/scan` returning `{browse_available, found: [{host, port, name, serial, kind, already_added}]}` (use `api.mdns_browse` when available, feature-detected) and `POST ext/network/test` taking `{host, port}` and returning `{success, error?}`; both the units' connections and the test bind to `api.local_address(host)` (section 5.8) — and publish per-entry status at `plugin.<id>.net.<host_port_sanitized>.status` plus `plugin.<id>.<serial>.transport` (`"usb" | "network" | "virtual"`) and `<serial>.address` once connected.

The actual layout may be detected from hardware at runtime. The static definition provides the default geometry while no hardware is connected.

**Device-backed surfaces (`requires_device`):** when set, the IDE never renders the static grid as if hardware were attached. With zero units connected it shows a connect prompt instead ("No <device_label> detected... connect by USB"), plus an add-virtual-unit option when `virtual_models` is declared (the model strings must match what the plugin's own virtual-unit config accepts). Plugins that omit `requires_device` keep the static-grid behavior and the `max_pages` page cap. The IDE renders the plugin's `CONFIG_SCHEMA` settings form at the bottom of the surface view when the schema is non-empty -- a surface plugin whose settings are all edited in context (the Stream Deck plugin) can omit `CONFIG_SCHEMA` entirely and no settings form renders anywhere.

**The workbench editor (device-backed surfaces):** for `requires_device` plugins the IDE draws the unit as a live picture (the mirror convention below) with a persistent inspector rail: clicking a control edits it, Shift+click presses it (`simulate_input`), and with nothing selected the rail shows the unit itself (name, status, per-unit settings, Identify). Page tabs are **emergent** -- the editor derives the page count from the config content (entry placements, page names, paging rules, numeric navigate targets) rather than `max_pages`, and the runtime should clamp navigation the same way. Tab switches send the plugin's `set_page` context action and follow `<serial>.current_page`, so the editor and the hardware can never show different pages.

**Live geometry override:** when the plugin publishes `plugin.<id>.connected = true` together with `plugin.<id>.rows` and `plugin.<id>.columns` state keys, the Surface Configurator renders that detected grid instead of the static `SURFACE_LAYOUT`. Publish these (plus capability keys like `dial_count`, `touch_key_count`, `has_touchscreen`, `has_info_screen` if the hardware has those controls) when your plugin connects, so the editor always draws the device that's actually plugged in.

**Multiple physical units:** a surface plugin that supports more than one attached device publishes `plugin.<id>.deck_serials` (comma-separated serials, connect order) and per-unit keys at `plugin.<id>.<serial>.*` (`connected`, `model`, and the geometry keys above, plus `current_page`). With one unit the editor stays card-free (the unit's identity lives on the picture and the idle inspector); with several known units it shows selection cards, including dimmed cards for remembered units that are not connected. Per-unit config overrides live in a top-level `decks` map keyed by serial (a unit without an entry mirrors the flat config — presented to users as "the shared layout" vs. "this unit's own layout"; never expose the storage terms). Keep *unit properties* (friendly name, base brightness) in top-level maps **outside** the override (`deck_names`, `deck_settings`) so setting them never forks a layout. Surface entries that must stay identical on every page live in a `global_buttons` array (same shape as `buttons`, no `page` field; an entry there wins over any per-page entry at the same index). See the Stream Deck plugin for the reference implementation.

**Live mirror + simulated input (virtual units):** a surface plugin can let the IDE display and drive the surface with no hardware attached. The convention (no new platform API — it composes `http_endpoints` routes, state keys, and context actions):

- Serve the currently rendered images over the plugin's registered router at `GET /api/plugins/<id>/ext/live/{serial}/{item}` (`key_<n>`, plus display items like `touchscreen`/`screen`), capturing the **pre-native** rendering (native device bytes are often flipped/rotated). Bump `plugin.<id>.<serial>.render_version` (monotonic int, debounced per render batch) so the IDE knows to re-fetch.
- Accept a `simulate_input` context action (`{serial, type: key|dial_turn|dial_push|touch, index?, pressed?, amount?, x?, y?, touch_type?, x_out?}`) that dispatches into the same handler paths as hardware input — a `key`/`dial_push` without `pressed` is a full press+release tap, and `touch` takes `touch_type: short|long|drag` (drag needs `x_out`) so every gesture is exercisable from the editor and CI — plus a `set_live_mirror` action (`{on: bool}`) so physical units only pay the mirror cost while a Live View is open.
- Software-only units are declared in config (`virtual_decks: [{model, serial}]` in the Stream Deck plugin), open through the normal session path, and publish `plugin.<id>.<serial>.virtual = true` so pickers can mark them.

**Input echo:** publishing `plugin.<id>.<serial>.last_input = "<kind>:<index>:<seq>"` on each physical input (`key`/`dial`/`touch`; `seq` is a monotonic counter because the state store dedupes unchanged writes) lets the Surface Configurator flash the matching control while a user maps hardware to assignments.

### Matrix Layout (Routing)

A routing plugin declares a matrix: its rows (destinations) and columns (sources) come from the state keys it publishes, so they appear as the system discovers them.

```python
SURFACE_LAYOUT = {
    "type": "matrix",
    "rows_label": "Receivers (Rx)",
    "columns_label": "Transmitters (Tx)",
    "rows_state_pattern": "plugin.acme_router.rx.*",      # one row per key matched
    "columns_state_pattern": "plugin.acme_router.tx.*",   # one column per key matched
    "route_state_pattern": "plugin.acme_router.source.{row}",  # each row's route key
    "route_match": "exact",                               # optional; "exact" or "port"
    "presets": True,                                      # optional preset toolbar
}
```

- **Rows and columns.** `*` matches any run of characters, anywhere in the pattern; the text it matched is the row's or column's token (`amp_01.1`), which a click sends back. Each key's value is the name the matrix heads that row or column with (`"Amp 1 / L"`, `"Mic 1 / 01"`; the token when it is blank), and a column's value is also the name its source is routed by.
- **The route.** Publish one route key per row, `route_state_pattern` with `{row}` replaced by the row's token, whose value names the source routed to it in the same words as that source's column value, and `""` when nothing is routed. A crosspoint draws routed when the two name the same source.
- **`route_match`.** `"exact"` (the default) compares the two values apart from case and the spaces at either end, so `"Stagebox / 01"` and `"Laptop / 01"` are two sources. `"port"` also matches two values that name one port number (`"IN2"` and `2`), for sources a device numbers.
- **Your own keys only.** All three patterns must start with `plugin.<plugin_id>.`. OpenAVC leaves off one that does not, so the matrix has no rows, no columns or no routes to draw. To show a device's or a variable's value, publish it as one of the plugin's own keys.
- **Clicks.** A click on an unrouted crosspoint emits the `route` context action, and on a routed one `unroute`, each with `{"row": <row token>, "col": <column token>}`.
- **Presets.** `"presets": True` adds a toolbar that saves, recalls, updates and deletes named routing snapshots in `config["_presets"]`, through the `save_preset`, `recall_preset`, `update_preset` and `delete_preset` context actions. Publish `plugin.<id>.active_preset` and `plugin.<id>.preset_dirty` so the toolbar shows which one is recalled and whether the routes moved since.

`validate.py` refuses a layout the Programmer cannot draw as written: an unknown `type`, a field that layout type does not have, a matrix missing a pattern or its route key, a pattern outside the plugin's own state, or a value of the wrong kind. OpenAVC still starts such a plugin; only its surface is affected.

See the Dante plugin (`integrations/dante/`) for a working matrix.

**Source reference for control surface implementation:** [`control_surfaces/streamdeck/streamdeck_plugin.py`](https://github.com/open-avc/openavc-plugins/blob/main/control_surfaces/streamdeck/streamdeck_plugin.py)

---

## 12. Native Dependencies

For plugins that require platform-level libraries (C shared libraries, USB drivers, etc.).

```python
PLUGIN_INFO = {
    # ...
    "native_dependencies": [
        {
            "id": "hidapi",
            "name": "HIDAPI",
            "version": "0.15.0",
            "license": "BSD-3-Clause",       # Must be MIT-compatible
            "required": True,                 # False = plugin works without it
            "check": {
                "type": "library_load",       # library_load | env_var | file_exists
                "names": {
                    "Windows": "hidapi.dll",
                    "Linux": "libhidapi-libusb.so.0",
                },
            },
            "platforms": {
                "win_x64": {
                    "type": "zip",
                    "url": "https://github.com/.../hidapi-win.zip",
                    "extract": "x64/hidapi.dll",
                    "sha256": "<the SHA-256 of hidapi-win.zip, 64 hex characters>",
                },
                "linux_x64": {
                    "package": "libhidapi-libusb0",
                    "install_cmd": "sudo apt-get install -y libhidapi-libusb0",
                },
                "linux_arm64": {
                    "package": "libhidapi-libusb0",
                    "install_cmd": "sudo apt-get install -y libhidapi-libusb0",
                },
            },
        },
    ],
}
```

**Check types:**

| Type | Description | Fields |
|------|-------------|--------|
| `library_load` | Check if the library can be found: its file in `plugin_repo/.deps/`, or a system library `ctypes.util.find_library` knows. It is not loaded, so a library built for another processor still passes; raise `PluginRefusal` from `start()` when loading it fails | `names: {System: "lib_name"}` |
| `env_var` | Check if environment variable exists | `key: "VAR_NAME"` |
| `file_exists` | Check if file exists | `path: "/path/to/file"` |

**Pip dependencies** are listed in `"dependencies"` and installed automatically to `plugin_repo/.deps/`. Each entry must be a plain requirement — `package`, `package>=1.2`, `package[extra]`, optionally with an environment marker. URLs, VCS specs (`git+...`), `@ url` direct references, and pip options (anything starting with `-`) are rejected by `validate.py` and refused at install time, because they would let install-time code run from an attacker-chosen index or repo.

Every plugin shares the one `.deps` folder. A package already there, or one OpenAVC itself comes with (`httpx`, `pyserial` and `PyYAML` among them), is used as it is, whatever version you ask for; when its version does not meet what you ask for, the plugin's page in the Programmer says so (from OpenAVC 0.42.0). Ask for the widest range your plugin works with rather than an exact version.

From OpenAVC 0.42.0, a dependency that could not be installed (no internet connection, no release or download for the system, a failed native-library install) does not stop the install. The plugin is installed, can be enabled, and its page names each package and why under **Needs Attention**, with a **Retry** that installs them again. So import a pip dependency inside `start()` or where it is used, and raise `PluginRefusal` naming what is missing when the import fails: a plugin that imports it at the top of its module does not load at all until the package is there.

**Write `min_openavc_version`, `dependencies` and `native_dependencies` out as values in `PLUGIN_INFO`**, in the file that defines the plugin class. The installer reads them from the source, without running the plugin, before it installs anything: a value built by code (a function call, a list assembled at import) cannot be read there, so nothing is installed for it and the version is not checked until the plugin is enabled.

**Native-dependency URLs** (`native_dependencies[].platforms.<plat>.url`) must use `https` and resolve to a public host, and so must every redirect the download follows; the installer refuses private/loopback/link-local addresses (SSRF guard) and caps download size.

**Pin every download by its SHA-256.** Give each download entry a `sha256`: the SHA-256 of the file at its `url`, as 64 hexadecimal characters (take it from the publisher's checksum file and check it against a download of your own). From OpenAVC 0.42.1 the installer checks the download against it before extracting anything, and a download that does not match is not installed: the plugin's page names the library under **Needs Attention**, without a Retry. An earlier OpenAVC ignores the field. `validate.py` requires it on every download entry in this repository, so a changed file can never reach an install unnoticed.

From OpenAVC releases after 0.42.1, a file a pinned download put in `.deps` is not downloaded again while it is unchanged: installing or updating the plugin, or a **Retry**, leaves the file as it is when its entry names the same `sha256` and `extract`, so two plugins that bundle the same build fetch it once. Change the `url` and `sha256` and the file is downloaded again. Two plugins that name different downloads of the same file replace each other's copy on each install, so pin the same build as any other plugin here that bundles it.

**A helper two plugins download is one file.** Every helper lands in `plugin_repo/.deps/` under the basename of its `extract` path, so two plugins naming the same file (Present and Video Panel both name `mediamtx` and `ffmpeg`) share one copy: pin the same build, byte for byte, in both, or whichever installs last replaces the other's. From OpenAVC 0.42.1 the installer leaves a file whose bytes are already in place alone and otherwise renames the new one into place, so a plugin already running the helper keeps running; on 0.42.0, installing the second plugin while the first runs the helper fails on Linux and Windows, and on a Mac the helper cannot start again until the first stops.

---

## 13. Testing

OpenAVC provides a test harness for plugin development.

**Source reference:** [`openavc/core/plugin_test_harness.py`](https://github.com/open-avc/openavc/blob/main/openavc/core/plugin_test_harness.py)

```python
from openavc.core.plugin_test_harness import PluginTestHarness

async def test_my_plugin():
    harness = PluginTestHarness()
    plugin = MyPlugin()

    # Start plugin with optional config and capability overrides
    api = await harness.start_plugin(plugin, config={"broker_host": "localhost"})

    # Simulate state changes
    await harness.state_set("device.projector.power", "on")

    # Check plugin set its own state
    status = await harness.state_get("plugin.my_plugin.status")
    assert status == "running"

    # Simulate events
    await harness.emit_event("device.connected.projector")

    # Check logs
    assert harness.log_contains("Connected")

    # Check what macros were executed
    macros = harness.get_executed_macros()

    # Check what device commands were sent
    commands = harness.get_device_commands()
    # Returns: [(device_id, command, params), ...]

    # Stop plugin
    await harness.stop_plugin(plugin)
```

`harness.stop_plugin(plugin, "switched_off")` hands `stop()` a reason the way
the platform does (6.1.1); an unknown reason raises `ValueError`. With no
reason, `stop()` is called with nothing, as an earlier platform calls it.
`await harness.switch_off_while_stopped(MyPlugin, config)` calls the class's
`on_switched_off_while_stopped` with a copy of `config`, and returns `False`
when the class does not define it.

`harness.added_devices` lists what the plugin added with `api.add_device()`,
in order: each a dict of `driver_id`, `device_id`, `name` and `config`. The
harness has no project and no `drivers` folder, so it takes any driver ID and
raises `ValueError` only for a device ID it already holds.

### Tests in this repository

`tests/` runs in CI on the current OpenAVC platform (`main`), with pytest and pytest-asyncio, every library the plugins' `PLUGIN_INFO` declares (`scripts/plugin_requirements.py`, which reads them as OpenAVC does when it installs a plugin), and node with jsdom (`npm ci` in the platform's `openavc/web/programmer`). The run sets `OPENAVC_REQUIRE_PLATFORM=1`, under which any skipped test fails it (`tests/conftest.py`), so a test can rely on those and nothing else. Locally, an openavc checkout beside this repository is found automatically (`OPENAVC_PLATFORM_ROOT` names another), and a test that needs something missing skips.

---

## 14. Repository Structure and Naming

```
openavc-plugins/
├── control_surfaces/    # Stream Deck, X-Keys, MIDI controllers
├── integrations/        # MQTT, Dante, Home Assistant
├── sensors/             # Occupancy, temperature, light
├── utility/             # Analytics, logging, voice bridges
├── template/            # Plugin template (copy to start)
├── tests/               # Test files
├── docs/                # Contributing guide
├── scripts/             # build_manifest.py (rebuilds manifest.json), vendor_platform_rules.py (copies OpenAVC's plugin rules into _vendor/)
├── index.json           # Plugin catalog
├── manifest.json        # Generated per-file SHA-256 for every published plugin
├── validate.py          # Validation script
└── AGENTS.md            # This file
```

### Naming Conventions

- **Plugin ID:** Lowercase letters, digits and underscores, starting with a letter. (e.g., `mqtt_bridge`, `streamdeck`)
- **Directory name:** Same as plugin ID. (e.g., `integrations/mqtt/`)
- **Main file:** `<id>_plugin.py`. (e.g., `mqtt_bridge_plugin.py`)
- **No dots** or other characters in plugin IDs: the id is one segment of every `plugin.<id>.` state key and the name of the plugin's folder. OpenAVC does not install, load or start a plugin whose id holds anything but lowercase letters, digits and underscores.

### plugin.json

Every plugin directory must include a `plugin.json` that mirrors `PLUGIN_INFO`. Every field the two both hold must agree (the validator compares them, lists in any order):

```json
{
    "id": "my_plugin",
    "name": "My Plugin",
    "version": "0.1.0",
    "author": "Your Name",
    "description": "What it does.",
    "category": "utility",
    "license": "MIT",
    "platforms": ["all"],
    "capabilities": ["state_read", "state_write", "event_emit"],
    "dependencies": [],
    "min_openavc_version": "0.3.0"
}
```

### README.md

Every plugin must include a `README.md` that covers:

1. **What the plugin does** -- one-paragraph summary
2. **Requirements** -- any hardware, accounts, or services needed
3. **Configuration** -- explain each config field and expected values
4. **State keys** -- list the `plugin.<id>.*` keys the plugin sets, so users can bind to them
5. **Events** -- list the events the plugin emits, so users can create triggers
6. **Troubleshooting** -- common issues and solutions

---

## 15. index.json Catalog Entry

Every plugin must have an entry in `index.json`. The catalog is used by the Programmer IDE's "Browse Plugins" feature.

```json
{
    "id": "my_plugin",
    "name": "My Plugin",
    "file": "category/my_plugin",
    "format": "directory",
    "category": "utility",
    "version": "0.1.0",
    "author": "Your Name",
    "license": "MIT",
    "platforms": ["all"],
    "min_openavc_version": "0.3.0",
    "capabilities": ["state_read", "state_write", "event_emit"],
    "has_native_dependencies": false,
    "verified": false,
    "description": "One-line description."
}
```

| Field | Required | Notes |
|-------|----------|-------|
| `id` | Yes | Must match plugin's `id` field exactly. |
| `name` | Yes | Must match plugin's `name`. |
| `file` | Yes | Path to plugin directory, relative to repo root. |
| `format` | Yes | Always `"directory"` for plugin packages. |
| `category` | Yes | Must match plugin's `category`. |
| `version` | Yes | Must match plugin's `version`. |
| `author` | Yes | Must match plugin's `author`. |
| `license` | Yes | Must match plugin's `license`. |
| `platforms` | Yes | Must match plugin's `platforms`. |
| `capabilities` | Yes | Must match plugin's `capabilities`. |
| `has_native_dependencies` | Yes | `true` if plugin has native dependencies. Must match `plugin.json` where it has one. |
| `verified` | Yes | Always `false` for community contributions. |
| `description` | Yes | Must match plugin's `description`. |
| `min_openavc_version` | No | Minimum compatible OpenAVC version. Must match plugin's `min_openavc_version`. |
| `manufacturer` | No | Hardware manufacturer (for control surface plugins). |

### manifest.json (generated — regenerate it, don't hand-edit)

`manifest.json` holds a SHA-256 for every committed file in every published plugin. OpenAVC installs a plugin by asking GitHub for its directory listing and downloading what it is told about, so it checks each file against this manifest before writing anything: a file whose hash doesn't match, a file the manifest doesn't list, and a manifest entry that never arrived are all refused. Per-file hashes on their own wouldn't be enough — without the "nothing extra" rule, an injected file would sail through.

Regenerate it in the same pull request as any change to your plugin's files, including files that aren't code (a README, an asset, a font):

```bash
python scripts/build_manifest.py            # rewrite manifest.json
python scripts/build_manifest.py --check    # verify it is in sync (what CI runs)
```

The file set comes from `git ls-files`, so commit your files first — anything untracked is invisible to the manifest and would be refused at install time. A stale manifest fails CI, and would otherwise break installs of the plugin that changed.

---

## 16. Validation

Run the validation script before submitting:

```bash
python validate.py                                   # Validate all plugins
python validate.py integrations/mqtt                  # Validate a specific plugin
python validate.py --check-index                      # Also validate index.json consistency
python scripts/build_manifest.py --check              # Verify manifest.json is in sync
```

The validator judges what a plugin declares by OpenAVC's own rules, the ones that refuse a plugin when it is enabled, and reports each problem in the words OpenAVC uses. It reads the plugin's source without running it, from the file OpenAVC would take the class from. Two of OpenAVC's checks are left out: whether the machine running the validator is one the plugin lists (or a new enough OpenAVC), and whether a `MACRO_ACTIONS` or `SCRIPT_API` handler is an async method of the class.

It checks:
- `PLUGIN_INFO`: required fields, the id (lowercase letters, digits and underscores), an MIT-compatible license, category, capabilities, `guest_alias`, `network_ports`, and that `platforms` lists only `win_x64`, `linux_x64`, `linux_arm64`, `mac_arm64`, `mac_x64` or `all`. A Mac reports `mac_arm64` (Apple silicon) or `mac_x64` (Intel) from platform 0.42.0, and `unknown` before, so a plugin that names a Mac download, or lists only Mac ids, reaches a Mac only from that release
- `CONFIG_SCHEMA` (each field a dict, a group's `fields` included), `CONFIG_SECRETS`, `MACRO_ACTIONS`, `SCRIPT_API` and `EXTENSIONS`, as OpenAVC checks them when the plugin is enabled
- A plugin ID that starts with a letter, a semver version, and plain dependency strings
- `CONFIG_SCHEMA` field types, `secret` set to `True` or `False` only, and a warning for a `mapping_list` column that holds a login
- `validate_config` and `config_references` are each a `@classmethod` or `@staticmethod`, and not async
- `start()` and `stop()` methods exist
- `plugin.json` exists, and every field it shares with `PLUGIN_INFO` holds the same value
- `README.md` exists
- With `--check-index`: every index.json entry's fields agree with the plugin's `plugin.json`, and with its `PLUGIN_INFO` on any field `plugin.json` leaves out. A list (`platforms`, `capabilities`) may be in any order; a field one copy leaves out is not compared

A value written as code (a function call, a name imported from another module) cannot be read without running the plugin, so it is not checked; the validator warns and names it.

OpenAVC's rules are copied into `scripts/_vendor/` from the platform. Never edit them here: CI fails when they differ from the platform's, and `python scripts/vendor_platform_rules.py` (with an OpenAVC checkout beside this repository) brings them up to date.

---

## 17. Complete Examples

### 17.1 Minimal Plugin (Utility)

```python
"""
Room Activity Logger

Logs device state changes to plugin state for dashboard display.
"""


class RoomActivityPlugin:

    PLUGIN_INFO = {
        "id": "room_activity",
        "name": "Room Activity Logger",
        "version": "1.0.0",
        "author": "Your Name",
        "description": "Tracks device activity and shows room status on the dashboard.",
        "category": "utility",
        "license": "MIT",
        "platforms": ["all"],
        "capabilities": ["state_read", "state_write", "event_subscribe"],
    }

    CONFIG_SCHEMA = {
        "track_pattern": {
            "type": "text",
            "label": "State Pattern",
            "description": "Glob pattern for state keys to track (e.g., device.*.power)",
            "default": "device.*.power",
        },
    }

    EXTENSIONS = {
        "status_cards": [
            {
                "id": "activity",
                "label": "Room Activity",
                "icon": "activity",
                "metrics": [
                    {"key": "plugin.room_activity.devices_on", "label": "Devices On", "format": "number"},
                    {"key": "plugin.room_activity.last_event", "label": "Last Event", "format": "string"},
                ],
            },
        ],
    }

    async def start(self, api):
        self.api = api
        pattern = self.api.config.get("track_pattern", "device.*.power")

        await self.api.state_set("devices_on", 0)
        await self.api.state_set("last_event", "none")

        await self.api.state_subscribe(pattern, self.on_state_change)
        self.api.log(f"Tracking: {pattern}")

    async def stop(self):
        pass  # Cleanup is automatic

    async def on_state_change(self, key, value, old_value):
        await self.api.state_set("last_event", f"{key} = {value}")

        # Count devices that are "on" or True
        all_power = await self.api.state_get_pattern("device.*.power")
        on_count = sum(1 for v in all_power.values() if v in ("on", True, "1", 1))
        await self.api.state_set("devices_on", on_count)

    async def health_check(self):
        return {"status": "ok", "message": "Tracking active"}
```

### 17.2 Integration Plugin (MQTT Bridge)

```python
"""
MQTT Bridge Plugin

Bridges OpenAVC state to and from an MQTT broker.
Supports inbound (MQTT -> OpenAVC) and outbound (OpenAVC -> MQTT) mapping.
"""

import asyncio
import json


class MQTTBridgePlugin:

    PLUGIN_INFO = {
        "id": "mqtt_bridge",
        "name": "MQTT Bridge",
        "version": "1.0.0",
        "author": "Your Name",
        "description": "Bridge OpenAVC state to and from an MQTT broker.",
        "category": "integration",
        "license": "MIT",
        "platforms": ["all"],
        "dependencies": ["paho-mqtt"],
        "capabilities": [
            "state_read", "state_write",
            "event_emit", "event_subscribe",
        ],
    }

    CONFIG_SCHEMA = {
        "broker_host": {
            "type": "text",
            "label": "Broker Host",
            "required": True,
        },
        "broker_port": {
            "type": "integer",
            "label": "Broker Port",
            "default": 1883,
            "min": 1,
            "max": 65535,
        },
        "topic_prefix": {
            "type": "text",
            "label": "Topic Prefix",
            "default": "openavc",
            "description": "Prefix for all MQTT topics (e.g., openavc/device/proj/power)",
        },
    }

    EXTENSIONS = {
        "status_cards": [
            {
                "id": "mqtt_status",
                "label": "MQTT Bridge",
                "icon": "radio",
                "metrics": [
                    {"key": "plugin.mqtt_bridge.connected", "label": "Connected", "format": "boolean"},
                    {"key": "plugin.mqtt_bridge.messages_in", "label": "Messages In", "format": "number"},
                ],
            },
        ],
    }

    async def start(self, api):
        self.api = api
        self.msg_count = 0

        await self.api.state_set("connected", False)
        await self.api.state_set("messages_in", 0)

        # Subscribe to all device state changes for outbound publishing
        await self.api.state_subscribe("device.*", self.on_device_state)

        # Start MQTT connection in background task
        self.api.create_task(self._connect(), name="mqtt_connect")

    async def stop(self):
        if hasattr(self, "client"):
            self.client.loop_stop()
            self.client.disconnect()

    async def _connect(self):
        import paho.mqtt.client as mqtt

        broker = self.api.config.get("broker_host", "localhost")
        port = self.api.config.get("broker_port", 1883)

        self.client = mqtt.Client()
        self.client.on_connect = self._on_mqtt_connect
        self.client.on_message = self._on_mqtt_message

        try:
            self.client.connect(broker, port)
            self.client.loop_start()
            await self.api.state_set("connected", True)
            self.api.log(f"Connected to {broker}:{port}")
        except Exception as e:
            self.api.log(f"Connection failed: {e}", level="error")
            await self.api.state_set("connected", False)

    def _on_mqtt_connect(self, client, userdata, flags, rc):
        prefix = self.api.config.get("topic_prefix", "openavc")
        client.subscribe(f"{prefix}/set/#")

    def _on_mqtt_message(self, client, userdata, msg):
        self.msg_count += 1
        # Handle inbound MQTT messages (runs in MQTT thread)
        asyncio.get_event_loop().call_soon_threadsafe(
            asyncio.create_task,
            self._handle_inbound(msg.topic, msg.payload.decode())
        )

    async def _handle_inbound(self, topic, payload):
        await self.api.state_set("messages_in", self.msg_count)
        self.api.log(f"Received: {topic} = {payload}")

    async def on_device_state(self, key, value, old_value):
        if not hasattr(self, "client"):
            return
        prefix = self.api.config.get("topic_prefix", "openavc")
        topic = f"{prefix}/{key.replace('.', '/')}"
        try:
            self.client.publish(topic, json.dumps(value))
        except Exception:
            pass

    async def health_check(self):
        connected = hasattr(self, "client") and self.client.is_connected()
        if connected:
            return {"status": "ok", "message": "Connected to broker"}
        return {"status": "error", "message": "Disconnected from broker"}
```

### 17.3 Sensor Plugin (Occupancy)

```python
"""
Occupancy Sensor Plugin

Reads occupancy state from a network sensor and sets a user variable.
"""


class OccupancySensorPlugin:

    PLUGIN_INFO = {
        "id": "occupancy_sensor",
        "name": "Occupancy Sensor",
        "version": "1.0.0",
        "author": "Your Name",
        "description": "Reads occupancy from a network sensor and sets a user variable.",
        "category": "sensor",
        "license": "MIT",
        "platforms": ["all"],
        "capabilities": ["state_read", "state_write", "variable_write", "event_emit"],
    }

    CONFIG_SCHEMA = {
        "sensor_url": {
            "type": "text",
            "label": "Sensor URL",
            "required": True,
            "description": "HTTP endpoint that returns occupancy JSON",
        },
        "poll_seconds": {
            "type": "integer",
            "label": "Poll Interval",
            "default": 10,
            "min": 1,
            "max": 300,
        },
        "variable_id": {
            "type": "text",
            "label": "Variable ID",
            "default": "room_occupied",
            "description": "User variable to set (true/false)",
        },
    }

    async def start(self, api):
        self.api = api
        interval = self.api.config.get("poll_seconds", 10)
        await self.api.state_set("status", "polling")
        self.api.create_periodic_task(self.check_sensor, interval, name="poll_sensor")

    async def stop(self):
        pass

    async def check_sensor(self):
        import aiohttp

        url = self.api.config.get("sensor_url", "")
        variable = self.api.config.get("variable_id", "room_occupied")

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    data = await resp.json()
                    occupied = bool(data.get("occupied", False))
                    await self.api.variable_set(variable, occupied)
                    await self.api.state_set("status", "polling")
        except Exception as e:
            self.api.log(f"Sensor poll failed: {e}", level="warning")
            await self.api.state_set("status", "error")

    async def health_check(self):
        status = await self.api.state_get(f"plugin.{self.api.plugin_id}.status")
        if status == "polling":
            return {"status": "ok", "message": "Sensor responding"}
        return {"status": "error", "message": "Sensor not responding"}
```

---

## 18. Common Mistakes

### Plugin Structure

| Mistake | Fix |
|---------|-----|
| File not named `*_plugin.py` | The loader looks for `*_plugin.py` files specifically. |
| Plugin ID contains dots | OpenAVC does not load the plugin: the id is a segment of its `plugin.<id>.` state keys. Use underscores only. |
| Missing `plugin.json` | Required for the catalog. Must mirror `PLUGIN_INFO`. |
| Missing `README.md` | Required for community plugins. Document config, state keys, events. |
| `PLUGIN_INFO` and `plugin.json` don't match | Keep them identical. The validator checks this. |

### API Usage

| Mistake | Fix |
|---------|-----|
| Using `asyncio.create_task()` | Use `api.create_task()`. Framework tasks are auto-cancelled on stop. |
| Including `plugin.<id>.` prefix in `state_set()` | The prefix is added automatically. Just pass the key name. |
| Including `plugin.<id>.` prefix in `event_emit()` | Same -- auto-prefixed. |
| Writing to state keys outside plugin namespace | `state_set()` only allows `plugin.<id>.*`. Use `variable_set()` for user vars (requires `variable_write`). |
| Calling `variable_set()` with only `state_write` declared | `variable_set()` needs the separate `variable_write` capability. Add it to your manifest. |
| Storing nested objects in state | State values must be flat primitives: str, int, float, bool, None. |
| Not declaring capabilities | API calls without matching capability raise `PluginPermissionError`. |
| Blocking the event loop | Use `await` for I/O. Never use `time.sleep()` -- use `asyncio.sleep()`. |
| Not handling errors in callbacks | 10 consecutive callback failures auto-disable the plugin. |
| Raising `RuntimeError("Enter the API key...")` from `start()` | Raise `PluginRefusal` (section 6.1). The AI assistant answers only with a refusal's sentence; for anything else it says the plugin couldn't start and points at the Log. |
| Manually cleaning up subscriptions in `stop()` | Cleanup is automatic. Only close external connections in `stop()`. |
| Starting your own reconnect when a connection drops | Closing the connection in `stop()` calls the disconnect handler too, and a settings save starts the new plugin straight after, so a reconnect started there opens a second connection that the new plugin then fights: a broker keeps one connection per client id and closes the older one each time the other connects. A client library that reconnects by itself (gmqtt does) keeps doing so until you call its `disconnect()`, so leave reconnecting a dropped connection to it, call `disconnect()` on every client you stop using, and set a stopping flag first in `stop()` that any retry of your own checks. |
| Subscribing to `*` (everything) | Use narrow patterns. Broad subscriptions cause unnecessary callback overhead. |
| Calling `api.add_device()` at every start | The integrator may have deleted the device on purpose, and an ID already in the project raises `ValueError`. Add it once and note that in the plugin's config (section 5.3). |
| Opening a connection to AV equipment without asking `api.local_address(host)` | On a computer with several networks, Settings > Network > Reach devices through sends device traffic out one adapter, and an unbound socket ignores it. Bind every connection to a device to the answer (section 5.8); leave internet services unbound. |

### Configuration

| Mistake | Fix |
|---------|-----|
| Required field with no `default` but no `required: True` | Mark it `required: True`, so the plugin's page lists it as needed until it is filled in. |
| Using `config_schema` instead of `CONFIG_SCHEMA` | It's a class attribute named `CONFIG_SCHEMA` (uppercase). |
| `select` field without `options` list | `select` type requires an `options` array with `value` and `label`. |
| A password, API key or token not declared | Mark the field `secret: True`, or declare its list in `CONFIG_SECRETS` (section 4, Secrets). An undeclared login is in every copy of the project. |
| A plugin route that answers with a stored login | Answer with the `<saved on this system>` placeholder, and read it sent back as "keep the saved one" (section 4, Secrets). |

### index.json

| Mistake | Fix |
|---------|-----|
| `file` path wrong | Path is relative to repo root, points to directory (e.g., `integrations/mqtt`). |
| `format` set to `"python"` | For directory-based plugins, use `"directory"`. |
| `verified` set to `true` | Only maintainers verify. Always submit with `false`. |
| Fields don't match `PLUGIN_INFO` / `plugin.json` | Every field two of the three copies both hold must agree, `platforms` and `capabilities` included. `validate.py --check-index` names each one that doesn't. |

### Macro Actions

| Mistake | Fix |
|---------|-----|
| Action key not prefixed with plugin id | Action types must look like `<plugin_id>.<name>`. The validator rejects mismatches. |
| Handler is `def`, not `async def` | All macro action handlers must be coroutines. |
| `handler` field references a missing method | The method must exist on the plugin class with the exact name. |
| `select` param has no `options` or `options_source` | One or the other is required for `select` type. |
| Manually resolving `$var.foo` inside the handler | The macro engine resolves dynamic params before calling your handler. Just use `params[key]`. |

### Ports a plugin needs open (platform 0.31.0)

If your plugin bundles a sidecar that listens on a port, **declare it** — nothing
will open it for you. The installers cannot: Windows scopes its firewall rule to
`openavc-server.exe` by program and a sidecar is a different executable, and the
Linux helper opened TCP only. You will not notice in development, because
loopback never consults a firewall. It shows up the first time a real panel on a
real network connects, and on Windows it shows up silently.

```python
PLUGIN_INFO = {
    ...
    "capabilities": ["network_listen"],   # required for this
    "network_ports": [
        {"port": 8189, "protocol": "udp",
         "reason": "WebRTC video from the sidecar to panels on the network"},
    ],
}
```

| Field | |
|-------|-|
| `port` | 1-65535. Ports belonging to the host (22, 3389, 445, ...) are refused, so a typo cannot open SSH. |
| `protocol` | `tcp` (default) or `udp`. Nothing else. |
| `reason` | **Required.** What an administrator reads when they find the port open and want to know if it can be closed. |

A malformed entry fails the manifest check rather than being quietly dropped —
a plugin that asked for a port, did not get it, and then failed on a network
nobody can see is the outcome this avoids. The rule is removed when the plugin
stops.

A port something on the server already holds is not given to the plugin. When
the plugin starts, each declared port is checked against OpenAVC's own web
listeners (the HTTP port, the HTTPS port while HTTPS is on, port 80 while Short
URLs are on), the ports the project's devices send their updates to, and the
ports of plugins that started earlier. A held port is left out of what the
firewall opens, the plugin keeps running, and its page in the Programmer says
which port and what holds it (`problems["network_ports"]` on the plugin
listing). The verdict stands until the plugin stops; the plugin that started
first keeps the port. Pick a port no common AV device or service uses. On Linux the port opens at the next service restart (the firewall helper
runs before the server, so it acts on what the last run wrote); on Windows the
server applies it immediately when it has the privilege and logs the exact
`netsh` command when it does not.

### Option rows that explain themselves

A row in an `options_source` list may carry more than `value` and `label`. All
of it is optional, and a consumer that predates any of it ignores it:

| Key | Meaning |
|-----|---------|
| `group` | A heading to list this row under, e.g. the device it came from. |
| `status` | Marks the row. `offline` / `needs_setup` / `unavailable`, or your own word (shown as published). Absent means nothing to say. |
| `detail` | One sentence about that status, in your own words. |
| `setup` | `{"device": "<device id>", "field": "<config field>"}` — a device config field that would make this row usable. The picker offers that exact field inline, looked up in the driver's own `config_schema` for its label and help, and writes the value back to the device. |
| `id` | Identity for a row that has no `value` (below). |

**Leave `value` off when the row cannot be chosen.** That is the whole mechanism
for saying "this source exists and here is why you cannot use it yet" without
letting somebody build a page around something that can never work. The shared
option parser drops any entry with no `value`, so a picker that predates this
shows exactly what it showed before, which is why none of it needs a version
gate.

```python
await self.api.state_set("stream_ids", json.dumps([
    {"value": "cam-1", "label": "Lectern", "group": "Encoders"},
    {"value": "cam-2", "label": "Rear", "group": "Encoders",
     "status": "offline", "detail": "This device is not connected right now."},
    {"id": "out-3", "label": "vMix Output 3", "group": "vMix",
     "status": "needs_setup",
     "detail": "SRT is running on Output 3, but vMix does not report which port.",
     "setup": {"device": "video_1", "field": "srt_port_3"}},
]))
```

A source that cannot be drawn is worth listing with its reason. Hiding it makes
it indistinguishable from a room that has none, which is the one thing a picker
must never do.

**A panel element built on the same list has to read those rows too.** The
picker is not the only reader: a tile already pointed at a source watches the
list for its own row, and a row that has lost its `value` means the thing it is
drawing has gone away. Match on `id` as well as `value` or the row is invisible
to it, and it will sit reconnecting to something that is not there while the
sentence explaining why is one field away. Stop, say the `detail`, and start
again by itself when the row comes back -- the list is republished on every
change, so nobody has to touch the panel.

### Script API

| Mistake | Fix |
|---------|-----|
| Plugin id contains dashes or starts with a digit | Plugin id must be a valid Python identifier — `audio_player`, not `audio-player`. |
| Method name starts with `_` | Underscore-prefixed names are reserved for proxy machinery; pick a public name. |
| Sync `def` handler without `"sync": True` | Default expects async. Add `"sync": True` to opt out, or make the handler `async def`. |
| `"sync": True` on an async handler | The flag must match the actual method type. |
| Calling another plugin's script methods from inside your plugin | Don't reach across plugin boundaries. Use state keys, events, or macros to coordinate. |

---

## License

All plugins in this repository must be MIT licensed. All pip dependencies must use MIT-compatible licenses. See the list in section 3.
