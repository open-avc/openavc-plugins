"""
The decks the config declares beyond the ones plugged in over USB: the
``virtual_decks`` list (software decks, virtual_deck.py) and the
``network_decks`` list (decks reached over TCP, net_deck.py).

The watchdog reads these lists to know which decks to run, and the config
check (config_check.py) reads each entry the same way, through the helpers
here, to say which ones the watchdog would skip.

The plugin also writes ``network_decks`` entries, through ``edit_network_decks``:
the serials a deck reported (``record_serials``) and the address discovery
found it at. Those writers match an entry by ``entry_address``, which is not
the watchdog's reading: it takes NET_DEFAULT_PORT for a port that is no whole
number, where the watchdog skips the entry, so a skipped entry at the same
host is written alongside the deck on the default port.
"""

import re

from .net_deck import NET_DEFAULT_PORT
from .virtual_deck import VIRTUAL_MODELS


def virtual_serial(item):
    """The serial a ``virtual_decks`` entry gives, cut to the characters a
    state key takes (letters, digits, - and _)."""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(item.get("serial", "")))


def virtual_model(item):
    """The model a ``virtual_decks`` entry names, or None when it is not one
    VIRTUAL_MODELS has. A model that is not text is no model: a list or an
    object there makes no deck rather than stopping the lookup."""
    model = item.get("model")
    if isinstance(model, str) and model in VIRTUAL_MODELS:
        return model
    return None


def _virtual_deck(item):
    """The ``{model, serial}`` one entry declares, or None when it is not an
    object, names no model (virtual_model) or gives no serial (virtual_serial).
    The config check reads each entry through this too, so it names exactly
    the entries the watchdog skips."""
    if not isinstance(item, dict):
        return None
    model = virtual_model(item)
    serial = virtual_serial(item)
    if model is None or not serial:
        return None
    return {"model": model, "serial": serial}


def _first_of_each(raw, read, field):
    """``read`` on each item of a list, in order, dropping the items it
    answers None for and every entry whose ``field`` an earlier one took."""
    if not isinstance(raw, list):
        return []
    entries = []
    seen = set()
    for item in raw:
        entry = read(item)
        if entry is None or entry[field] in seen:
            continue
        seen.add(entry[field])
        entries.append(entry)
    return entries


def virtual_deck_entries(raw):
    """The decks a ``virtual_decks`` list declares, as ``{model, serial}``;
    a serial an earlier deck took is skipped."""
    return _first_of_each(raw, _virtual_deck, "serial")


def _endpoint(item, bad_port):
    host = str(item.get("host", "")).strip()
    try:
        port = int(item.get("port", NET_DEFAULT_PORT))
    except (TypeError, ValueError, OverflowError):
        port = bad_port
    return host, port


def network_endpoint(item):
    """The ``(host, port)`` a ``network_decks`` entry names: the host with the
    spaces around it trimmed, and the port as a whole number (NET_DEFAULT_PORT
    when it is left out), or None when it is not one (an infinite number
    included)."""
    return _endpoint(item, None)


def usable_port(port):
    """True for a port the plugin connects to: a whole number from 1 to
    65535 (``network_endpoint``'s)."""
    return port is not None and 0 < port < 65536


def endpoint_key(host, port):
    """``"host:port"``, the address a deck is known by, for an endpoint the
    plugin connects to; None for one it skips (no host, or no port in 1-65535)."""
    if host and usable_port(port):
        return f"{host}:{port}"
    return None


def _network_deck(item):
    """The deck one ``network_decks`` entry declares, or None when it names
    no address the plugin connects to."""
    if not isinstance(item, dict):
        return None
    host, port = network_endpoint(item)
    key = endpoint_key(host, port)
    if key is None:
        return None
    return {
        "host": host,
        "port": port,
        "key": key,
        # The deck's own serial (recorded after the first connect)
        "serial": str(item.get("serial", "") or ""),
        # The serial the unit advertises via discovery (recorded at add
        # time): for a dock this is the dock's serial, not the docked
        # deck's, so re-resolve accepts either.
        "mdns_sn": str(item.get("mdns_sn", "") or ""),
    }


def network_deck_entries(raw):
    """The decks a ``network_decks`` list declares, each with its ``key``; an
    address an earlier deck took is skipped."""
    return _first_of_each(raw, _network_deck, "key")


def entry_address(item):
    """The ``"host:port"`` a writer matches a ``network_decks`` entry by: its
    ``network_endpoint``, with NET_DEFAULT_PORT for a port that is not a whole
    number."""
    host, port = _endpoint(item, NET_DEFAULT_PORT)
    return f"{host}:{port}"


def edit_network_decks(raw, edit):
    """A ``network_decks`` list with ``edit(entry, address)`` run on a copy of
    each object entry (its ``entry_address``); other items are kept as they
    are. Returns the new list and whether any edit reported a change, or
    ``(None, False)`` for a value that is not a list."""
    if not isinstance(raw, list):
        return None, False
    updated, changed = [], False
    for item in raw:
        entry = dict(item) if isinstance(item, dict) else item
        if isinstance(entry, dict) and edit(entry, entry_address(entry)):
            changed = True
        updated.append(entry)
    return updated, changed


def unrecorded_serials(entry, reported):
    """The serials a deck ``reported`` (by entry field, DockLink.reported_serials)
    that its entry does not hold yet. ``serial`` is the deck's own (its
    identity everywhere), ``mdns_sn`` the one the unit advertises (a dock's
    alias, kept only to find the deck again): different strings for the same
    deck, never collapsed, or the deck cards twice."""
    return {
        field: value for field, value in reported.items()
        if value and entry.get(field) != value
    }


def record_serials(entry, reported):
    """Write the serials a deck reported onto its entry; True when that
    changed it."""
    changes = unrecorded_serials(entry, reported)
    entry.update(changes)
    return bool(changes)
