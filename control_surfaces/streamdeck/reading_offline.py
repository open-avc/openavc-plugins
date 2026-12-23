"""
Whether a reading a deck draws can be believed: the touch panel's rule for a
device that is away.

A touch panel draws a reading from a device it cannot reach as no reading at
all, and a deck draws the same key the same way: its look goes back to the
key's own (no state is claimed), its value line shows ``--``, its live label
goes back to the key's own label, and a toggle reads as off, so its press
fires the action that turns it on, as a panel's toggle press does.

A copy of the platform's rule (openavc/ui/reading_offline.py, the server's
copy of the panel's), kept here so the plugin does not reach into platform
internals, and held to it, with the two lists below, by
tests/test_streamdeck_reads_as_the_panel.py:

- a key reports from the device its second segment names
  (``device.<id>.<prop>``, a child's ``device.<id>.<type>.<local>.<prop>``
  too), except a key naming one of the platform's own props
  (``PLATFORM_DEVICE_KEYS`` for a device, ``CHILD_RESERVED_PROPS`` for a
  child): those describe the device rather than come from it, so they keep
  telling the truth while it is away;
- the device is away under every word its ``device.<id>.presence`` key
  holds but ``online``; no word yet is not away, so a deck on an OpenAVC that
  publishes no presence draws every reading as it arrives.

A panel keeps the reading of a control whose press wakes a device that is
asleep on purpose; a deck key names no device its press wakes, so a device
asleep is away here, as it is on a panel control that wakes nothing.
"""

#: The ``device.<id>.<prop>`` props the platform writes about a device
#: rather than reads from it.
PLATFORM_DEVICE_KEYS = frozenset({
    "asleep", "connected", "driver_not_loaded", "enabled", "name", "offline_detail", "offline_reason",
    "orphan_reason", "orphaned", "paused", "paused_for", "presence",
    "reconnect_attempt", "reconnect_failed", "restart_seconds", "restarting", "wake_command", "web_ui_url",
})

#: A child entity's props the platform writes
#: (``device.<id>.<type>.<local>.<prop>``).
CHILD_RESERVED_PROPS = ("label", "offline_detail", "offline_reason", "online")

#: The one presence word under which a device's readings are believed.
ONLINE = "online"


def reporting_device(key):
    """The device a state key reports from, or None when it names none or
    names one of the platform's own props."""
    if not isinstance(key, str) or not key.startswith("device."):
        return None
    parts = key.split(".")
    if len(parts) < 3 or _names_platform_prop(parts):
        return None
    return parts[1] or None


def _names_platform_prop(parts):
    if len(parts) == 3:
        return parts[2] in PLATFORM_DEVICE_KEYS
    if len(parts) == 5:
        return parts[4] in CHILD_RESERVED_PROPS
    return False


def presence_key(key):
    """The presence key of the device ``key`` reports from, or None."""
    device_id = reporting_device(key)
    return None if device_id is None else f"device.{device_id}.presence"


def with_presence(keys):
    """``keys``, then the presence key of each device they report from, each
    once: what a part that draws them redraws on."""
    watched = list(keys)
    for key in keys:
        presence = presence_key(key)
        if presence is not None and presence not in watched:
            watched.append(presence)
    return watched


async def reading_offline(key, state_get):
    """Whether ``key``'s reading cannot be believed: the device it reports
    from is away (any presence word but ``online``), read through
    ``state_get``."""
    presence = presence_key(key)
    if presence is None:
        return False
    word = await state_get(presence)
    return isinstance(word, str) and word != ONLINE
