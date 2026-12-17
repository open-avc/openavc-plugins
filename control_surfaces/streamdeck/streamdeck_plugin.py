"""
Elgato Stream Deck plugin for OpenAVC.

Turns any Elgato Stream Deck into a physical control surface for AV room control.
Button presses execute macros; button images update based on system state.

Supported models: Neo, Mini, MK.2/Original V2, XL, Plus, Pedal, and over the
network the Network Dock and the Stream Deck Studio (net_deck.py).

Beside this module: brightness.py (the level a deck shows, from its rules or
its unit's base, and when idle dim lowers it), conditions.py (the rule
visible_when, auto_page and auto_brightness are judged by), config_check.py
(what validate_config reports), declared_decks.py (the virtual and network
decks the config declares, and the writes to a network deck's entry), dials.py
(what a dial gesture runs, and the touch strip's zones), key_entries.py (which
config entry a key runs, the actions a binding holds, and what a deck may
write), layouts.py (where each part of a key, a strip zone, the idle clock and
an overlay is drawn), looks.py (what a key, a strip zone or an info item
shows: the value line, the meter, the feedback style, and a touch key's
color), macro_marks.py (the mark a key shows while a macro it runs is running
and after it ends), screens.py (the info screen's elements, and when the touch
strip or the info screen is idle and shows the clock), context_actions.py
(what a context action or a simulated input asks for), deck_answers.py (what
a network deck's discovery answer says), deck_profile.py (what a deck says
about itself: its transport, serial, model and geometry when it opens, and
how big its touch strip and info screen are), pages.py (how many pages a deck
has, and which page a value names), virtual_deck.py (a deck that exists only
in software) and watch_keys.py (which state keys a deck reads, and what each
one redraws).
"""

import asyncio
import functools
import io
import json
import os
import platform as platform_mod
import time
from pathlib import Path
from types import SimpleNamespace

from .brightness import base_level, clamp_level, idle_dim_setting, rule_levels
from .conditions import DECIDE, SURFACE, eval_condition, value_words
from .config_check import config_problems
from .context_actions import action_for, deck_action_args, simulated_inputs
from .decimals import display_decimals
from .declared_decks import (
    edit_network_decks,
    network_deck_entries,
    record_serials,
    unrecorded_serials,
    virtual_deck_entries,
)
from .key_entries import (
    action_list,
    assignment_for,
    press_actions,
    variable_name,
    write_door,
)
from .key_press import HOLD, PRESS, TOGGLE_OFF, key_mode, press_entry, runs
from .deck_answers import answer_address, answer_serial, scan_listing
from .deck_classes import net_deck_class
from .deck_profile import (
    UNCONNECTED_GEOMETRY,
    UNKNOWN_SERIAL,
    connected_line,
    deck_geometry,
    deck_identity,
    is_touch_key,
    key_total,
    lcd_key_indexes,
    panel_size,
    strip_format,
    strip_width,
    tell_link_serial,
    touch_key_indexes,
)
from .dials import (
    dial_entry,
    fader_value,
    lay_out_zones,
    live_adjust,
    push_deferred,
    release_actions,
    turn_route,
    turned_value,
    zone_fader,
)
from .layouts import (
    clock_slots,
    key_layout,
    overlay_keys_slot,
    overlay_panel_slot,
    zone_layout,
)
from .looks import (
    Look,
    hex_to_rgb,
    meter_fill,
    plain,
    styled,
    toggle_lit,
    touch_key_color,
    value_line,
)
from .macro_marks import MARK_COLORS, RUNNING, SHOW_SECONDS, mark_for_event
from .net_deck import NET_DEFAULT_PORT, NET_MDNS_SERVICE, DockLink, classify_net_error
from .pages import key_target_page, page_count, page_number, page_step
from .press_timing import press_seconds
from .reading_offline import reading_offline
from .references import config_references
from .screens import CLOCK, info_idle_mode, info_items, strip_idle_mode
from .virtual_deck import VIRTUAL_MODELS, VirtualDeck
from .watch_keys import DeckWatch, deck_watch, keys_watching, zone_watches_key

# A sentence raised as PluginRefusal from start() is the one the AI assistant
# repeats to the integrator; on an older OpenAVC the card shows it either way.
try:
    from openavc.core.plugin_api import PluginRefusal
except ImportError:  # OpenAVC before 0.38.0
    PluginRefusal = RuntimeError

# StreamDeck and PIL are imported lazily in start() to ensure
# the .deps/ DLL search path is set up by the plugin loader first.
StreamDeck = None
PILHelper = None
Image = None
ImageDraw = None
ImageFont = None

# What a show_message overlay writes on, on the keys, the strip and the screen.
_OVERLAY_BACKGROUND = "#101018"


def _lazy_import():
    """Import streamdeck and PIL after DLL paths are configured."""
    global StreamDeck, PILHelper, Image, ImageDraw, ImageFont
    if StreamDeck is not None:
        return

    from StreamDeck import DeviceManager as _DM
    from StreamDeck.ImageHelpers import PILHelper as _PH
    from PIL import Image as _Img, ImageDraw as _ID, ImageFont as _IF

    StreamDeck = _DM
    PILHelper = _PH
    Image = _Img
    ImageDraw = _ID
    ImageFont = _IF

    # On Linux, LD_LIBRARY_PATH set after process start is not picked up by
    # dlopen (glibc caches it at startup), and on a Mac nothing adds .deps/
    # to the library search at all.  Extend the StreamDeck library's HIDAPI
    # search to also try full paths into .deps/, which makes dlopen treat
    # them as path lookups instead of name-only lookups.
    if platform_mod.system() in ("Linux", "Darwin"):
        _patch_hidapi_search()


def _names_hid_library(error):
    """True for an error that names the native HID library (hidapi): the
    plugin cannot reach a USB deck until it is installed."""
    return "hid" in str(error).lower()


def _patch_hidapi_search():
    """Extend HIDAPI library search to find the library bundled in .deps/."""
    try:
        from StreamDeck.Transport.LibUSBHIDAPI import LibUSBHIDAPI
    except ImportError:
        return

    deps_dir = str(Path(__file__).parent.parent / ".deps")
    original_load = LibUSBHIDAPI.Library._load_hidapi_library

    def _extended_load(self, search_list):
        # Try the standard system search first
        result = original_load(self, search_list)
        if result is not None:
            return result
        # Fall back to full paths in .deps/
        deps_paths = [os.path.join(deps_dir, os.path.basename(n)) for n in search_list]
        return original_load(self, deps_paths)

    LibUSBHIDAPI.Library._load_hidapi_library = _extended_load


class _DeckSession:
    """Per-deck runtime state for one connected Stream Deck.

    The plugin holds one session per attached deck; every handler and render
    method takes the session it acts on, so multiple decks run independently
    (own page, own pressed keys, own subscriptions, own idle timer).
    """

    def __init__(self, deck):
        self.deck = deck
        self.device_id = None      # HID path — stable while attached
        self.serial = UNKNOWN_SERIAL
        self.model = ""
        self.geometry = {}         # key_count/rows/columns/dials/touch/screens
        self.transport = ""        # virtual / network / usb, once opened
        self.is_network = False
        self.address = ""          # a network deck's host:port
        self.current_page = 0
        self.pressed_keys = set()  # keys currently held (momentary highlight)
        self.hold_tasks = {}       # key_index -> periodic task ID (hold-repeat)
        self.press_times = {}      # key_index -> timestamp (tap/hold mode)
        self.dial_press_times = {} # dial index -> push timestamp (deferred click)
        self.dial_turned = set()   # dials that turned while held (chord, no click)
        self.feedback_subs = []    # state subscription IDs for this deck
        self.watch = DeckWatch()   # the state keys its config reads (watch_keys.py)
        self.last_input = 0.0      # loop time of the last key/dial/touch input
        self.idle_dimmed = False   # True while idle_dim has lowered brightness
        self.is_virtual = False
        self.render_version = 0    # bumped when mirrored images change
        self.touch_key_colors = {}  # key index -> current hex color (mirror)
        self.mirror_bump_handle = None  # debounce timer for render_version
        self.overlay_active = False     # show_message overlay suppresses renders
        self.overlay_handle = None      # auto-restore timer for the overlay
        self.strip_image = None         # cached full-strip PIL render (partial updates)
        self.strip_render_task = None   # debounced strip-redraw task
        self.strip_dirty = None         # zone indexes pending redraw, or "all"
        self.flash_zones = {}           # zone index -> clear timer (touch flash)
        self.clock_minute = -1          # last minute an idle clock rendered
        self.macro_marks = {}           # (page, key_index) -> running|done|error
        self.macro_clear_handles = {}   # (page, key_index) -> flash-clear timer
        self.input_seq = 0              # monotonic counter for the input echo

    def take_profile(self, identity, geometry):
        """Hold what the deck said about itself when it opened
        (deck_profile.py)."""
        self.device_id = identity.device_id
        self.serial = identity.serial
        self.model = identity.model
        self.is_virtual = identity.is_virtual
        self.is_network = identity.is_network
        self.address = identity.address
        self.transport = identity.transport
        self.geometry = geometry

    @property
    def drawable(self):
        """True for an attached deck with a screen to draw on (a Pedal has
        none). Every path that draws asks this first."""
        return bool(self.deck) and bool(self.deck.is_visual())

    def shows(self, page):
        """True when a key stored under ``page`` is on the page showing; page
        None is a locked key, on every page."""
        return page is None or page == self.current_page

    def macro_mark_showing(self, key_index):
        """The macro mark a key shows on the page showing. A locked key's
        mark is stored under page None (lit on every page) and wins."""
        return (
            self.macro_marks.get((None, key_index))
            or self.macro_marks.get((self.current_page, key_index))
        )

    def mark_macro_run(self, spot, mark):
        """Set the macro run mark of the key at ``spot`` (``(page, index)``),
        or drop it for None; either way the end of a flash it showed is
        cancelled."""
        handle = self.macro_clear_handles.pop(spot, None)
        if handle is not None:
            handle.cancel()
        if mark is None:
            self.macro_marks.pop(spot, None)
        else:
            self.macro_marks[spot] = mark

    def flash_macro_mark(self, spot, seconds, flash_ended):
        """Show the mark at ``spot`` for ``seconds``, then call
        ``flash_ended(page, index)``."""
        self.macro_clear_handles[spot] = asyncio.get_event_loop().call_later(
            seconds, flash_ended, *spot
        )

    def drop_macro_marks(self):
        """Forget every key's macro mark and the end of any flash showing;
        the next macro event marks the keys that run it again."""
        for handle in self.macro_clear_handles.values():
            handle.cancel()
        self.macro_clear_handles.clear()
        self.macro_marks.clear()

    def end_macro_flash(self, spot, drop_mark):
        """A flash is over: forget its timer and, when ``drop_mark``, its mark.
        True when a mark was dropped."""
        self.macro_clear_handles.pop(spot, None)
        return drop_mark and self.macro_marks.pop(spot, None) is not None

    def cancel_timers(self):
        """Cancel every timer and debounced task the deck has running: the
        mirror bump, the overlay restore, the strip redraw, the touch flashes
        and the macro marks' clears."""
        if self.mirror_bump_handle is not None:
            self.mirror_bump_handle.cancel()
            self.mirror_bump_handle = None
        if self.overlay_handle is not None:
            self.overlay_handle.cancel()
            self.overlay_handle = None
        if self.strip_render_task is not None:
            self.strip_render_task.cancel()
            self.strip_render_task = None
        for handle in self.flash_zones.values():
            handle.cancel()
        self.flash_zones.clear()
        for handle in self.macro_clear_handles.values():
            handle.cancel()
        self.macro_clear_handles.clear()


class StreamDeckPlugin:

    PLUGIN_INFO = {
        "id": "streamdeck",
        "name": "Elgato Stream Deck",
        "version": "1.49.0",
        "author": "OpenAVC",
        "description": "Use Elgato Stream Deck hardware as a physical control surface.",
        "usage": (
            "Plug in a Stream Deck over USB, add one on the network (Elgato "
            "Network Dock or a Stream Deck Studio's Ethernet port), or add a "
            "virtual deck to design without hardware. Open the **Stream "
            "Deck** view in the sidebar: the picture of your deck is live. "
            "Click any key to set what it does (run a macro, send a device "
            "command, set a variable, switch pages); Shift+click presses it "
            "for real. Add pages with the + tab, and lock keys you want on "
            "every page — like page switchers. Dials, the touch strip, and "
            "the info screen are set up by clicking them in the picture."
        ),
        "category": "control_surface",
        "license": "MIT",
        "platforms": ["win_x64", "linux_x64", "linux_arm64", "mac_arm64", "mac_x64"],
        # 0.37.0: a network deck's connections and the Test button bind to
        # api.local_address (Settings > Network > Reach devices through),
        # which earlier platforms do not have. (The routes' response shapes
        # need 0.24.0, covered by the same floor.)
        "min_openavc_version": "0.37.0",
        "dependencies": ["streamdeck", "pillow>=10.0"],
        "native_dependencies": [
            {
                "id": "hidapi",
                "name": "HIDAPI",
                "version": "0.15.0",
                "license": "BSD-3-Clause",
                "required": True,
                "check": {
                    "type": "library_load",
                    "names": {
                        "Windows": "hidapi.dll",
                        "Linux": "libhidapi-libusb.so",
                        "Darwin": "libhidapi.dylib",
                    },
                },
                "platforms": {
                    "win_x64": {
                        "url": "https://github.com/libusb/hidapi/releases/download/hidapi-0.15.0/hidapi-win.zip",
                        "type": "zip",
                        "extract": "x64/hidapi.dll",
                        "sha256": "d18c43ec9506a2f6d7faa9c7e0a342c4b64fbae521b71b5d4ac0777fd24dda93",
                    },
                    "linux_x64": {
                        "url": "https://github.com/open-avc/openavc-plugins/releases/download/hidapi-0.15.0/hidapi-linux-x86_64.zip",
                        "type": "zip",
                        "extract": "libhidapi-libusb.so",
                        "sha256": "17386acef3e5474dde2437da47159fee18f6e57bf302f88aa8f607a7faa88984",
                    },
                    "linux_arm64": {
                        "url": "https://github.com/open-avc/openavc-plugins/releases/download/hidapi-0.15.0/hidapi-linux-aarch64.zip",
                        "type": "zip",
                        "extract": "libhidapi-libusb.so",
                        "sha256": "76200efd41ea8c1a08e7a2c1dfc7c5b37320b1cfceb41e0db87307bf1b2affa6",
                    },
                    # One universal library for Apple silicon and Intel, built
                    # by .github/workflows/build-hidapi-macos.yml.
                    "mac_arm64": {
                        "url": "https://github.com/open-avc/openavc-plugins/releases/download/hidapi-0.15.0-macos/hidapi-macos-universal.zip",
                        "type": "zip",
                        "extract": "libhidapi.dylib",
                        "sha256": "c3a89679516e74edd9cde88122dfa8667915dde502b8ec734a3e025f0ad1b671",
                    },
                    "mac_x64": {
                        "url": "https://github.com/open-avc/openavc-plugins/releases/download/hidapi-0.15.0-macos/hidapi-macos-universal.zip",
                        "type": "zip",
                        "extract": "libhidapi.dylib",
                        "sha256": "c3a89679516e74edd9cde88122dfa8667915dde502b8ec734a3e025f0ad1b671",
                    },
                },
            },
        ],
        "capabilities": [
            "state_read",
            "state_write",
            "variable_write",
            "event_emit",
            "event_subscribe",
            "macro_execute",
            "device_command",
            "usb_access",
            # Network-attached decks: outbound TCP to the deck plus mDNS
            # browse (api.mdns_browse, feature-detected — older cores fall
            # back to manual add-by-address).
            "network_listen",
            "http_endpoints",
        ],
    }

    # No CONFIG_SCHEMA: every setting is edited in context inside the
    # Stream Deck view (brightness on the deck, colors under Appearance,
    # pages as tabs), so the generic settings form has nothing to show.
    # The config keys themselves (brightness, button_color, text_color,
    # deck_settings, ...) are documented in AI_GUIDE and the README.

    SURFACE_LAYOUT = {
        "type": "grid",
        "rows": 2,
        "columns": 4,
        "key_size_px": 72,
        "key_spacing_px": 4,
        "supports_pages": True,
        # Device-backed surface: the IDE editor renders only real units
        # (USB, network, or virtual). With none connected it shows a connect /
        # add-deck state instead of this fallback grid.
        "requires_device": True,
        "device_label": "Stream Deck",
        # The editor offers "Add network deck" (ext/network/scan + /test
        # routes, network_decks config array).
        "network": True,
        # The models a virtual deck can be (virtual_deck.py).
        "virtual_models": list(VIRTUAL_MODELS),
    }

    AI_GUIDE = (
        "The default SURFACE_LAYOUT is for the Neo (2x4). The actual hardware "
        "is detected at runtime and published to state: plugin.streamdeck.model, "
        "rows, columns, key_count, dial_count, touch_key_count, "
        "has_touchscreen, and has_info_screen. Read these keys to learn what "
        "the connected deck offers before configuring it — dials and a "
        "touchscreen exist only on the Stream Deck + (dial_count 4, "
        "has_touchscreen true); side touch keys and the info screen only on "
        "the Neo (touch_key_count 2, has_info_screen true). When connected is "
        "false, no deck is attached and the geometry keys are stale or zero. "
        "Touch keys are configured as ordinary 'buttons' entries at the "
        "indices after the LCD keys (Neo: 8 and 9). They have no display — "
        "only their bg_color (and feedback bg colors) show, as an RGB glow; "
        "label and icon are ignored. "
        "When has_info_screen is true, a top-level 'info_strip' object renders "
        "the small info screen: {\"source\": \"state\", \"key\": "
        "\"var.room_temp\", \"label\": \"Temp\"} shows the key's live value "
        "under the label, or {\"source\": \"text\", \"text\": \"Room A\"} "
        "shows static text. Info elements also accept 'icon', 'unit', "
        "'meter', and 'feedback' (see the display fields below), and an "
        "'items' array of up to two such elements renders them side by side "
        "({\"items\": [{\"label\": \"Temp\", \"key\": \"var.room_temp\", "
        "\"unit\": \"F\"}, {\"source\": \"text\", \"text\": \"Room A\"}]}). "
        "With no info_strip configured the screen shows a clock; "
        "{\"source\": \"clock\"} asks for it explicitly and "
        "{\"source\": \"blank\"} turns the screen off. "
        "Brightness can follow state: a top-level 'auto_brightness' array of "
        "{\"level\": 0-100, \"when\": {condition}} rules (same operator "
        "schema; first match wins, no match falls back to the base "
        "'brightness' config). A top-level 'idle_dim' object "
        "{\"after_seconds\": N, \"level\": 0-100} dims the deck after N "
        "seconds without any key/dial/touch input; any input wakes it. "
        "Example: dim to 10 when device.projector_1.power is off, and "
        "idle-dim to 5 after 600 seconds. "
        "Base brightness is the top-level 'brightness' (0-100, default 70). "
        "Per-deck base levels live in a top-level 'deck_settings' map: "
        "{\"deck_settings\": {\"ABC123\": {\"brightness\": 40}}} — a unit "
        "property that never creates a decks override. Default key colors "
        "are the top-level 'button_color' and 'text_color' hex values. "
        "Multiple decks: every connected deck is listed in "
        "plugin.streamdeck.deck_serials (comma-separated) with per-deck state "
        "at plugin.streamdeck.<serial>.* (connected, model, rows, columns, "
        "key_count, dial_count, touch_key_count, has_touchscreen, "
        "has_info_screen, current_page). The un-prefixed singleton keys track "
        "the primary (earliest-connected) deck. By default every deck mirrors "
        "the main config; to give a specific deck its own assignments, add a "
        "top-level 'decks' map keyed by serial — the entry fully replaces the "
        "per-deck sections (buttons, global_buttons, auto_page, dials, "
        "touchscreen, info_strip, auto_brightness, idle_dim, page_names) for "
        "that deck: {\"decks\": {\"ABC123\": {\"buttons\": [...]}}}. "
        "Macros can drive the deck with an event.emit step targeting "
        "plugin.streamdeck.action.<name> — actions: set_page {page}, "
        "set_brightness {level} (holds until the next brightness rule, idle "
        "dim, or wake), flash_key {index, times?}, show_message {text, "
        "seconds?} (splashes the text across the whole deck; the first press "
        "dismisses it without firing that key), identify_deck {}. All accept "
        "an optional serial to target one deck; omitted means every deck. "
        "Example macro step: {\"action\": \"event.emit\", \"event\": "
        "\"plugin.streamdeck.action.show_message\", \"payload\": {\"text\": "
        "\"Mics are LIVE\", \"seconds\": 10}}. "
        "To work with no hardware attached, add a top-level 'virtual_decks' "
        "array: [{\"model\": \"Stream Deck +\", \"serial\": \"VIRT-1\"}] — "
        "models: Stream Deck Neo, Stream Deck Mini, Stream Deck MK.2, Stream "
        "Deck XL, Stream Deck +, Stream Deck Pedal. A virtual deck behaves "
        "exactly like attached hardware (sessions, pages, dials, state, decks "
        "overrides); the user sees and clicks it in the IDE's Live View, and "
        "per-serial state marks it with <serial>.virtual = true. "
        "Decks reached over the network (Elgato Network Dock, or a Stream "
        "Deck Studio's built-in Ethernet) are added with a top-level "
        "'network_decks' array: [{\"host\": \"192.168.1.40\", \"port\": 5343}] "
        "— port is optional (default 5343), and the plugin records the deck's "
        "serial on the entry after the first connect so it can follow the "
        "deck to a new DHCP address. Network decks never attach on their own; "
        "an entry here is the explicit opt-in. Once connected they behave "
        "exactly like USB decks (same buttons/pages/decks config, same state "
        "keys) with <serial>.transport = \"network\" and <serial>.address "
        "set. Connection progress per entry is published at "
        "plugin.streamdeck.net.<host_port>.status (host_port has non-"
        "alphanumerics replaced with _, e.g. 192_168_1_40_5343). "
        "Button indices go left-to-right, "
        "top-to-bottom (e.g. Neo: 0-3 top row, 4-7 bottom row; MK.2: 0-4 top, "
        "5-9 middle, 10-14 bottom). Use page 0 unless multi-page is requested. "
        "A button's 'press' is an array of one or more actions, run in order. "
        "Supported press actions are exactly: macro, device.command, state.set, "
        "and navigate (deck page: page \"__next_page__\", \"__prev_page__\", or a "
        "page index). state.set may write only this plugin's own "
        "plugin.streamdeck.* state or a var.* user variable; writes to device.*, "
        "ui.*, or system.* are ignored. script.call and value_map are panel-only "
        "and do not run on surface buttons — to call a script from a button, run "
        "a one-line macro instead. "
        "Keys that must stay the same on every page (page switchers, "
        "mute-all, help) go in a top-level 'global_buttons' array: same entry "
        "shape as 'buttons' but with NO 'page' field. A global_buttons entry "
        "at an index wins over any per-page button at that index, on every "
        "page. Example page-switcher pair: {\"global_buttons\": [{\"index\": "
        "6, \"icon\": \"chevron-left\", \"bindings\": {\"press\": "
        "[{\"action\": \"navigate\", \"page\": \"__prev_page__\"}]}}, "
        "{\"index\": 7, \"icon\": \"chevron-right\", \"bindings\": "
        "{\"press\": [{\"action\": \"navigate\", \"page\": "
        "\"__next_page__\"}]}}]}. A key that navigates to a specific page "
        "index is automatically highlighted while that page is showing. "
        "Common AV icons: power, volume-2, volume-x, play, pause, square (stop), "
        "skip-back, skip-forward, mic, mic-off, monitor, tv, sun, moon, "
        "thermometer, fan, camera, video, airplay, cast. "
        "Always set a label OR icon (or both) so the button isn't blank. "
        "To hide a button based on state, add a 'visible_when' object to its "
        "bindings (same shape as panel UI visible_when): "
        "{\"key\": \"device.projector_1.power\", \"operator\": \"eq\", "
        "\"value\": \"on\"} — operators eq/ne/gt/lt/gte/lte/truthy/falsy, plus "
        "an 'any':[...] array for OR logic. A hidden button shows as a blank "
        "black key and ignores presses. "
        "To switch pages automatically, add a top-level 'auto_page' array to "
        "the config (alongside 'buttons'): each entry is {\"page\": N, \"when\": "
        "{condition}} using the same operator schema. Rules are evaluated in "
        "order and the first match wins, so put more specific conditions first. "
        "Pages exist by being used — there is no page-count setting: placing "
        "a button, auto_page rule, page name, or numeric navigate target on "
        "page N creates pages 0 through N (every deck always has page 0). "
        "Pages can be labeled with a per-deck 'page_names' section "
        "({\"0\": \"Sources\"}), and decks with a top-level 'deck_names' map "
        "({\"<serial>\": \"Lectern\"}) — names are display-only. "
        "Display fields (shared by touchscreen zones, info elements, and "
        "buttons): 'label_source' (state key whose live value replaces the "
        "label), 'value_source' (state key shown as a live value) with "
        "optional 'unit' (\"dB\", \"%\") and 'display_decimals' (0-20: a number "
        "shown rounded to that many places, as on a panel label), 'icon', and "
        "'meter' — a live level "
        "bar driven by value_source. A meter draws automatically when the "
        "element's adjust/drag_adjust declares min and max; set \"meter\": "
        "{\"min\": 0, \"max\": 100, \"color\": \"#8ab493\", \"thresholds\": "
        "[{\"above\": 90, \"color\": \"#e05341\"}]} to control it, "
        "\"meter\": false to suppress it (button meters are never automatic "
        "and default to 0..100 when bounds are omitted). Zones and info "
        "elements also accept 'feedback' with the same schema as button "
        "feedback (condition or states map) for state-driven colors — e.g. "
        "a zone that turns red while device.amp.clip is true. "
        "When dial_count > 0, a top-level 'dials' array configures the rotary "
        "encoders (not paged — dials keep their assignment on every page): "
        "{\"index\": 0, \"label\": \"Volume\", \"icon\": \"volume-2\", "
        "\"unit\": \"%\", \"adjust\": {\"key\": "
        "\"var.volume\", \"step\": 2, \"min\": 0, \"max\": 100}, \"cw\": "
        "[actions], \"ccw\": [actions], \"press\": [actions], \"long_press\": "
        "[actions], \"hold_threshold_ms\": 500, \"pressed_adjust\": {\"key\": "
        "\"var.volume\", \"step\": 1, \"min\": 0, \"max\": 100}}. 'adjust' "
        "increments the key by step per detent turned (clamped to min/max) — "
        "ideal for volume, mic gain, or camera pan/tilt speed; the key must be "
        "a var.* variable or this plugin's own state, and a macro/trigger can "
        "watch it to drive the device. 'cw'/'ccw' actions run once per detent "
        "turned (capped at 8 per event, so command-per-click mappings track "
        "fast spins). 'press' runs on dial push; with 'long_press' or any "
        "pressed_* field configured, a quick release fires 'press', a release "
        "past hold_threshold_ms fires 'long_press', and turning while held "
        "routes to 'pressed_adjust'/'pressed_cw'/'pressed_ccw' (fine trim) "
        "and fires no click. All actions use the same format as button press "
        "arrays. "
        "When has_touchscreen is true, the touch strip shows one zone per dial "
        "by default: the dial's label, icon, live adjust value, and an "
        "automatic meter when the adjust has bounds — no config needed. "
        "Tapping a dial's zone presses the dial (its 'press'/'long_press'), "
        "or set dial-level 'touch'/'long_touch' overrides; \"fader\": true on "
        "the dial makes taps and swipes on its zone jump the adjust value to "
        "the touched position. With nothing configured at all the strip shows "
        "a clock ({\"touchscreen\": {\"idle\": \"blank\"}} opts out). "
        "To take over the strip, set a top-level 'touchscreen' object: "
        "{\"zones\": [{\"label\": \"Mics\", \"value_source\": \"var.mic_gain\", "
        "\"unit\": \"dB\", \"icon\": \"mic\", \"meter\": {...}, \"feedback\": "
        "{...}, \"touch\": [actions], "
        "\"long_touch\": [actions], \"drag_adjust\": {\"key\": \"var.x\", "
        "\"step\": 1, \"min\": 0, \"max\": 100, \"fader\": true}, "
        "\"bg_color\": \"#1a1a2e\", \"text_color\": \"#e0e0e0\"}]}. Zones "
        "split the strip evenly (or set explicit 'x'/'w' pixel bounds, strip "
        "is 800x100); 'touch' runs on tap, 'long_touch' on long-press "
        "(falls back to 'touch' when absent), and a horizontal swipe steps "
        "'drag_adjust' like turning a dial — or jumps straight to the touched "
        "position when its 'fader' is true (needs min and max). Every touch "
        "briefly flashes the touched zone on the glass. Custom zones replace "
        "ALL default per-dial zones, so carry over any readouts you still "
        "want. "
        "Buttons can show live data too: 'value_source' (+ 'unit') renders "
        "the value under the label, 'label_source' makes the label itself "
        "live, and 'meter' adds a level bar along the key's bottom edge — "
        "e.g. a mic-level key on a Stream Deck XL dashboard."
    )

    EXTENSIONS = {
        "status_cards": [
            {
                "id": "deck_status",
                "label": "Stream Deck",
                "icon": "gamepad",
                "metrics": [
                    {
                        "key": "plugin.streamdeck.connected",
                        "label": "Connected",
                        "format": "boolean",
                    },
                    {
                        "key": "plugin.streamdeck.model",
                        "label": "Model",
                        "format": "string",
                    },
                    {
                        "key": "plugin.streamdeck.serial",
                        "label": "Serial",
                        "format": "string",
                    },
                    {
                        "key": "plugin.streamdeck.current_page",
                        "label": "Page",
                        "format": "number",
                    },
                ],
            },
        ],
        "context_actions": [
            {
                "id": "identify_deck",
                "label": "Identify Stream Deck",
                "icon": "eye",
                "context": "plugin",
                "event": "action.identify",
            },
        ],
        "views": [
            {
                "id": "surface",
                "label": "Stream Deck",
                "icon": "gamepad",
                "renderer": "surface",
            },
        ],
    }

    @classmethod
    def validate_config(cls, config):
        """Sentences naming each part of a proposed config the deck would
        skip or misread: a key with no index, an action type it does not
        run, a virtual deck model it does not have. OpenAVC asks before
        storing a config and refuses one that adds a problem; an empty list
        is a config the deck can use as written."""
        return config_problems(config)

    # The macros its keys, dials and zones run, for a macro delete (references.py).
    config_references = staticmethod(config_references)

    def __init__(self):
        self.api = None
        # device_id -> _DeckSession, in connect order (first = primary deck)
        self._sessions = {}
        self._loop = None
        self._opening = False    # re-entrancy guard while decks are being opened
        # Live mirror: (serial, item) -> (png bytes, media type). Virtual decks
        # always mirror; physical decks mirror while the Live View is open.
        self._mirror_blobs = {}
        self._mirror_physical = False
        self._icon_map = {}      # icon-name -> unicode code point
        self._icon_cache = {}    # (icon_name, size, color_hex) -> PIL Image
        self._text_font_path = None  # Bundled label font (legible on Linux/Pi)
        self._font_cache = {}    # size -> ImageFont
        self._label_cache = {}   # (label, w, h, color, max_font, max_lines) -> RGBA
        # "host:port" -> DockLink for each configured network deck
        self._dock_links = {}

    async def start(self, api):
        """Initialize and connect to the Stream Deck."""
        self.api = api
        self._loop = asyncio.get_event_loop()
        self._import_libraries()

        # Load Lucide icon font for button icon rendering
        self._load_icon_font()
        # Load the bundled text font for legible labels on every platform
        self._load_text_font()

        await self._publish_unconnected()
        self._check_hid_library()
        await self._wire_up()

    def _import_libraries(self):
        """Import the StreamDeck library and Pillow, after the plugin loader
        has set up the .deps/ DLL search path; refused with what to install
        when either is missing."""
        try:
            _lazy_import()
        except ImportError as e:
            if _names_hid_library(e):
                raise PluginRefusal(self._hidapi_error_message()) from e
            raise PluginRefusal(
                "Failed to import Stream Deck library. "
                "Make sure the 'streamdeck' and 'pillow' packages are installed."
            ) from e

    async def _publish_unconnected(self):
        """What the plugin publishes before any deck is attached. The geometry
        keys are filled in by _open_deck once a deck is detected; the Surface
        Configurator falls back to the static SURFACE_LAYOUT while connected
        is false."""
        await self.api.state_set("connected", False)
        await self.api.state_set("model", "")
        await self.api.state_set("serial", "")
        await self.api.state_set("current_page", 0)
        for key, value in UNCONNECTED_GEOMETRY:
            await self.api.state_set(key, value)
        await self.api.state_set("deck_count", 0)
        await self.api.state_set("deck_serials", "")

    def _check_hid_library(self):
        """Enumerate once now, so a missing native HID library fails the
        plugin with a clear message instead of silently looping in the
        watchdog. Any other enumerate error is raised as it is."""
        try:
            StreamDeck.DeviceManager().enumerate()
        except Exception as e:
            if _names_hid_library(e):
                raise PluginRefusal(self._hidapi_error_message()) from e
            raise

    async def _wire_up(self):
        """Subscribe to context actions and macro events, serve the routes,
        and start the watchdog. The subscriptions are the plugin's, not a
        deck's: they outlive every reconnect."""
        await self.api.event_subscribe(
            "plugin.streamdeck.action.*", self._on_context_action
        )

        # HTTP routes serving the live-mirror images (rendered key/strip
        # images for the IDE's Live View and for virtual decks).
        self.api.register_router(self._build_ext_router())

        # Macro lifecycle events drive run/done/error marks on any key whose
        # bindings reference the macro — no matter who started it.
        await self.api.event_subscribe("macro.*", self._on_macro_event)

        # A single watchdog opens every deck present now, recovers decks after
        # a mid-session unplug, and connects decks that appear later. Its
        # first iteration runs almost immediately.
        self.api.create_periodic_task(
            self._watchdog, interval_seconds=3, name="deck_watchdog"
        )

    async def stop(self):
        """Release every connected Stream Deck."""
        for session in list(self._sessions.values()):
            session.cancel_timers()
            try:
                session.deck.reset()
                session.deck.close()
            except Exception as e:
                self.api.log(f"Error closing deck: {e}", level="warning")
        self._sessions.clear()
        self._mirror_blobs.clear()
        for link in self._dock_links.values():
            link.close()
        self._dock_links.clear()
        self.api.log("Stream Deck plugin stopped")

    async def health_check(self):
        """Report deck connection health."""
        connected = [
            s for s in self._sessions.values()
            if s.deck and s.deck.is_open()
        ]
        if connected:
            models = ", ".join(f"{s.model} ({s.serial})" for s in connected)
            return {"status": "ok", "message": f"Connected: {models}"}
        return {"status": "degraded", "message": "No Stream Deck connected"}

    async def on_config_changed(self, new_config):
        """Hot-apply a config change without restarting (no USB churn).

        The platform has already swapped ``self.api.config`` when this runs.
        Each session rebuilds its subscriptions against the new config view,
        clamps/re-evaluates its page, wakes from idle dim (the new delay runs
        from now) to its active brightness, drops its macro marks (a key may
        no longer run the macro that set one, so its end would never clear
        it), and re-renders — physical deck handles are never closed, so the
        deck doesn't blank.
        Virtual deck additions/removals reconcile on the next watchdog tick
        (within seconds). Returning True tells the platform to skip the
        stop/start restart.
        """
        for session in list(self._sessions.values()):
            # The config under any in-flight press just changed — end hold
            # repeats now rather than trusting the (possibly re-bound)
            # release to find them. A still-held key simply re-presses.
            self._end_hold_repeats(session)
            await self._drop_feedback_subscriptions(session)
            await self._setup_feedback_subscriptions(session)
            await self._settle_page(session)

            self._restart_idle_clock(session)
            await self._apply_active_brightness(session)
            session.drop_macro_marks()
            await self._render_deck(session)

        await self._publish_deck_state()
        return True

    async def _settle_page(self, session):
        """After a config change: a page past the new last page moves to the
        last one, then the first matching auto_page rule's page, if any,
        is shown."""
        max_pages = self._effective_page_count(session)
        if session.current_page >= max_pages:
            await self._change_page(session, max_pages - 1)
        target = await self._evaluate_auto_page(session)
        if target is not None and target != session.current_page:
            await self._change_page(session, target)

    def _end_hold_repeats(self, session):
        """Cancel every hold-repeat a deck has running."""
        for task_id in list(session.hold_tasks.values()):
            self.api.cancel_task(task_id)
        session.hold_tasks.clear()

    async def _drop_feedback_subscriptions(self, session):
        """End a deck's state subscriptions; one already gone is skipped."""
        for sub_id in session.feedback_subs:
            try:
                await self.api.state_unsubscribe(sub_id)
            except Exception:
                pass
        session.feedback_subs = []

    # ──── Device Management ────

    def _primary_session(self):
        """The earliest-connected deck still attached (drives singleton keys)."""
        return next(iter(self._sessions.values()), None)

    def _deck_config(self, session):
        """Per-deck config view.

        A ``decks[serial]`` override fully replaces the per-deck sections
        (buttons, global_buttons, auto_page, dials, touchscreen, info_strip,
        auto_brightness, idle_dim, page_names) for that deck. Decks without
        an override mirror the flat top-level config — so a single deck never
        deals with serials, and a second deck shows the same controls until
        it's given its own layout. Unit properties (``deck_settings``,
        ``deck_names``) live outside this view on purpose: setting them never
        forks a layout.
        """
        decks = self.api.config.get("decks")
        if isinstance(decks, dict):
            override = decks.get(session.serial)
            if isinstance(override, dict):
                return override
        return self.api.config

    def _deck_setting(self, session, key, default):
        """A scalar setting from the deck's config view, falling back to the
        flat config (so an override can omit e.g. colors and inherit them)."""
        cfg = self._deck_config(session)
        if isinstance(cfg, dict) and key in cfg:
            return cfg[key]
        return self.api.config.get(key, default)

    async def _publish_deck_state(self):
        """Publish per-deck state keys and the primary-deck singleton keys.

        Every deck gets ``plugin.streamdeck.<serial>.*`` keys; the un-prefixed
        singleton keys mirror the primary deck so the status card and simple
        automations keep working unchanged with one deck. Both say the same
        things about a deck (``_deck_facts``): the primary adds its serial,
        each deck its name and address.
        """
        sessions = list(self._sessions.values())
        await self.api.state_set("deck_count", len(sessions))
        await self.api.state_set("deck_serials", ",".join(s.serial for s in sessions))

        primary = self._primary_session()
        if primary is None:
            await self.api.state_set("connected", False)
        else:
            await self._publish("", self._deck_facts(primary, [("serial", primary.serial)]))

        deck_names = self.api.config.get("deck_names")
        deck_names = deck_names if isinstance(deck_names, dict) else {}
        for session in sessions:
            own = [
                ("name", str(deck_names.get(session.serial, ""))),
                ("address", getattr(session, "address", "")),
            ]
            await self._publish(f"{session.serial}.", self._deck_facts(session, own))

    async def _publish(self, prefix, facts):
        """Write each (key, value) of ``facts`` as state, under ``prefix``."""
        for key, value in facts:
            await self.api.state_set(prefix + key, value)

    @staticmethod
    def _deck_facts(session, own):
        """What a deck says about itself, in the order it is published:
        connected, its model, the ``own`` (key, value) pairs the caller has
        read, its geometry, then the page showing; the model, the geometry
        and the page are read as each is reached."""
        yield "connected", True
        yield "model", session.model
        yield from own
        yield from session.geometry.items()
        yield "current_page", session.current_page

    async def _open_deck(self, deck):
        """Open a deck, configure it, and set up its callbacks."""
        deck.open()
        deck.reset()

        session = _DeckSession(deck)
        identity = deck_identity(deck)
        tell_link_serial(deck, identity)
        session.take_profile(identity, deck_geometry(deck, identity))

        self._sessions[session.device_id] = session

        # Apply brightness (base config level or the first matching
        # auto_brightness rule), and start the idle timer fresh.
        session.last_input = asyncio.get_event_loop().time()
        deck.set_brightness(await self._current_brightness_level(session))
        self._wire_callbacks(session)

        # Publish the detected hardware to state. The Surface Configurator
        # prefers these keys over the static SURFACE_LAYOUT while connected,
        # so the editor always draws the surface that's actually plugged in.
        await self._publish_deck_state()

        self.api.log(connected_line(identity, session.geometry))
        await self.api.event_emit(
            "connected", {"model": session.model, "serial": session.serial}
        )

        # Subscribe to state changes for feedback, visibility, and auto-page keys
        await self._setup_feedback_subscriptions(session)
        await self._show_opening_page(session)
        await self._render_deck(session)

    def _wire_callbacks(self, session):
        """Bind a deck's key, dial and touch callbacks to its session, the
        dial and touch ones only where the deck has them (async variants:
        they fire on the plugin's loop)."""
        deck = session.deck
        deck.set_key_callback_async(
            functools.partial(self._on_key_change, session), loop=self._loop
        )
        if session.geometry["dial_count"] > 0:
            deck.set_dial_callback_async(
                functools.partial(self._on_dial_event, session), loop=self._loop
            )
        if session.geometry["has_touchscreen"]:
            deck.set_touchscreen_callback_async(
                functools.partial(self._on_touchscreen_event, session),
                loop=self._loop,
            )

    async def _show_opening_page(self, session):
        """Open on the first matching auto_page rule's page, set before the
        first render so the deck never shows page 0 and then switches. The
        un-prefixed page key follows only the primary deck."""
        initial_page = await self._evaluate_auto_page(session)
        if initial_page is None:
            return
        session.current_page = initial_page
        await self.api.state_set(f"{session.serial}.current_page", initial_page)
        if self._primary_session() is session:
            await self.api.state_set("current_page", initial_page)

    async def _watchdog(self):
        """Keep every deck connected: open new ones, recover after unplug.

        Runs on a single periodic task for the plugin's whole lifetime. A deck
        unplugged mid-session is detected by its dead session and torn down
        (the bundled library closes the deck object on a transport error but
        never re-opens it); newly attached decks are recognized by their HID
        path and opened. Periodic ticks never overlap, but an ``_opening``
        guard is kept so a slow open can't be re-entered.

        Each tick tends the decks it holds before it looks for new ones, so a
        deck lost this tick frees its path for a deck found at it.
        """
        if self._opening:
            return

        declared_virtual = self._virtual_deck_entries()
        await self._tend_held_decks({entry["serial"] for entry in declared_virtual})

        new_decks = self._unheld_usb_decks() + self._unmade_virtual_decks(declared_virtual)
        # Network decks: reconnect configured units (with backoff) and add
        # any decks whose connection came up since the last tick. It appends
        # as it goes, so a deck it added before failing is still opened.
        try:
            await self._reconcile_network_decks(new_decks)
        except Exception as e:
            self.api.log(f"Network deck reconcile error: {e}", level="warning")

        if new_decks:
            await self._open_decks(new_decks)

    async def _tend_held_decks(self, declared_serials):
        """Run each held deck's tick, or tear it down when it went away."""
        for session in list(self._sessions.values()):
            if self._still_held(session, declared_serials):
                await self._tick_held_deck(session)
            else:
                await self._handle_deck_lost(session)

    @staticmethod
    def _still_held(session, declared_serials):
        """True while a deck is open and connected, and, for a virtual deck,
        still declared in the config."""
        try:
            healthy = session.deck.is_open() and session.deck.connected()
        except Exception:
            healthy = False
        if session.is_virtual and session.serial not in declared_serials:
            healthy = False
        return healthy

    async def _tick_held_deck(self, session):
        """What a held deck does on each watchdog tick: the idle-dim clock,
        then the idle clock's minute."""
        await self._check_idle_dim(session)
        await self._tick_clock(session)

    def _unheld_usb_decks(self):
        """The attached decks the plugin does not hold yet, matched by HID
        path; a deck whose path cannot be read is never held, so it is
        offered again each tick. Empty when the library cannot enumerate."""
        try:
            decks = StreamDeck.DeviceManager().enumerate()
        except Exception:
            decks = []
        new_decks = []
        for deck in decks:
            try:
                device_id = deck.id()
            except Exception:
                device_id = None
            if device_id is None or device_id not in self._sessions:
                new_decks.append(deck)
        return new_decks

    def _unmade_virtual_decks(self, declared_virtual):
        """A deck for each declared virtual deck that is not running yet."""
        return [
            VirtualDeck(entry["model"], entry["serial"], VIRTUAL_MODELS[entry["model"]])
            for entry in declared_virtual
            if f"virtual:{entry['serial']}" not in self._sessions
        ]

    async def _open_decks(self, new_decks):
        """Open each deck in turn under the ``_opening`` guard; one that fails
        is logged and the rest still open."""
        self._opening = True
        try:
            for deck in new_decks:
                try:
                    await self._open_deck(deck)
                except Exception as e:
                    self.api.log(f"Failed to open Stream Deck: {e}", level="warning")
        finally:
            self._opening = False

    async def _handle_deck_lost(self, session):
        """Tear down one deck that has gone away (others keep running).

        Cancels in-flight hold-repeat tasks, drops the deck's feedback
        subscriptions (re-created on re-open), closes the stale deck object,
        and publishes the disconnect. The context-action subscription is left
        intact — it lives for the plugin's whole lifetime, not per-deck.
        """
        self.api.log(
            f"Stream Deck disconnected ({session.model} S/N: {session.serial})",
            level="warning",
        )

        self._end_hold_repeats(session)
        session.press_times.clear()
        session.dial_press_times.clear()
        session.dial_turned.clear()
        await self._drop_feedback_subscriptions(session)

        self._sessions.pop(session.device_id, None)
        try:
            session.deck.close()
        except Exception:
            pass

        await self.api.state_set(f"{session.serial}.connected", False)
        session.cancel_timers()
        session.strip_image = None
        session.strip_dirty = None
        session.overlay_active = False
        self._drop_mirror_blobs(session.serial)
        await self._publish_deck_state()
        await self.api.event_emit("disconnected", {"serial": session.serial})

    # ──── Virtual decks + live mirror ────

    def _virtual_deck_entries(self):
        """The virtual decks the config declares (declared_decks.py)."""
        return virtual_deck_entries(self.api.config.get("virtual_decks", []))

    # ──── Network decks ────

    def _network_deck_entries(self):
        """The network decks the config declares (declared_decks.py).

        ``serial`` is recorded automatically after the first connect so a
        deck that moves to a new DHCP address can be found again through
        discovery. Entries are explicit opt-in: the plugin never attaches to
        a deck on the network that has not been added here.
        """
        return network_deck_entries(self.api.config.get("network_decks", []))

    async def _reconcile_network_decks(self, new_decks):
        """Watchdog half of network decks.

        Keeps one DockLink per configured entry, publishes each link's
        status for the editor (``plugin.streamdeck.net.<key>.status``),
        appends deck objects for transports that came up, records the
        serials a deck reported, and looks a known deck up through discovery
        when it stops answering.
        """
        declared = {e["key"]: e for e in self._network_deck_entries()}
        await self._close_undeclared_links(declared)
        unrecorded = False
        for key, entry in declared.items():
            link = self._link_for(key, entry)
            self._add_net_decks(new_decks, await link.ensure(self._loop, self.api.log))
            await self.api.state_set(f"net.{link.state_key}.address", key)
            await self.api.state_set(f"net.{link.state_key}.status", link.status)
            if unrecorded_serials(entry, link.reported_serials()):
                unrecorded = True
            self._look_up_if_lost(key, link, link.answers_to(entry))
        if unrecorded:
            await self._persist_network_serials()

    async def _close_undeclared_links(self, declared):
        """Close the link of every deck the config no longer declares, and say
        so in its status."""
        for key, link in list(self._dock_links.items()):
            if key not in declared:
                link.close()
                del self._dock_links[key]
                await self.api.state_set(f"net.{link.state_key}.status", "removed")

    def _link_for(self, key, entry):
        """A declared deck's link, made on its first tick from the entry's
        address and the serials it recorded."""
        link = self._dock_links.get(key)
        if link is None:
            link = DockLink(entry["host"], entry["port"], self.api.local_address)
            link.remember_serials(entry)
            self._dock_links[key] = link
        return link

    def _add_net_decks(self, new_decks, transports):
        """Add a deck object for each transport that came up and is not open
        yet, of the class the library names for its product id."""
        for transport in transports:
            if transport.path() not in self._sessions:
                cls = net_deck_class(transport.product_id(), StreamDeck)
                if cls is not None:
                    new_decks.append(cls(transport))

    def _look_up_if_lost(self, key, link, serials):
        """Look a deck up by every serial it answers to, once per outage
        (DockLink.claim_look_up, asked last: asking takes the claim), when
        discovery is available."""
        if not serials or not callable(getattr(self.api, "mdns_browse", None)):
            return
        if link.claim_look_up():
            self.api.create_task(
                self._net_reresolve(key, serials),
                name=f"net_reresolve_{link.state_key}",
            )

    async def _persist_network_serials(self):
        """Record each deck's serials on its ``network_decks`` entry
        (declared_decks.record_serials) so discovery can follow the deck if
        its address changes later."""

        def record(entry, address):
            link = self._dock_links.get(address)
            return link is not None and record_serials(entry, link.reported_serials())

        updated, changed = edit_network_decks(self.api.config.get("network_decks"), record)
        if changed:
            await self._save_network_decks(updated)

    async def _net_reresolve(self, key, serials):
        """A configured deck stopped answering: browse discovery for any of
        its known serials (deck or advertised unit) and follow the first
        answer to its new address. An answer at the address it already has
        ends the look-up."""
        try:
            results = await self.api.mdns_browse([NET_MDNS_SERVICE], duration=5.0)
        except Exception as e:
            self.api.log(f"Network deck discovery failed: {e}", level="warning")
            return
        found = next((r for r in results if answer_serial(r) in serials), None)
        if found is None:
            return
        new_host, new_port = answer_address(found)
        if not new_host or f"{new_host}:{new_port}" == key:
            return

        def move(entry, address):
            if address != key:
                return False
            entry["host"] = new_host
            entry["port"] = new_port
            return True

        updated, changed = edit_network_decks(self.api.config.get("network_decks"), move)
        if changed:
            self.api.log(
                f"Network deck {answer_serial(found)} answered at "
                f"{new_host}:{new_port} (was {key}); following it"
            )
            await self._save_network_decks(updated)

    async def _save_network_decks(self, decks):
        """Save the config with ``decks`` as its ``network_decks`` list."""
        config = dict(self.api.config)
        config["network_decks"] = decks
        await self.api.save_config(config)

    def _build_ext_router(self):
        """FastAPI router for the IDE: the live-mirror images, and the Add
        network deck dialog's scan and connection test.

        ``GET /api/plugins/streamdeck/ext/live/{serial}/{item}`` returns the
        most recent rendered image for a key (``key_<n>``), the touchscreen
        strip (``touchscreen``), or the info screen (``screen``).
        """
        from fastapi import APIRouter
        from fastapi.responses import Response

        router = APIRouter()

        @router.get("/live/{serial}/{item}")
        async def live_image(serial: str, item: str):
            blob = self._mirror_blobs.get((serial, item))
            if blob is None:
                return Response(status_code=404)
            data, media_type = blob
            return Response(
                content=data,
                media_type=media_type,
                headers={"Cache-Control": "no-store"},
            )

        @router.post("/network/scan")
        async def network_scan():
            """Find network decks on the LAN. Returns browse_available=False
            where multicast discovery can't run (older cores, Docker bridge
            networks) — the manual add-by-address path always works."""
            return await self._scan_network()

        @router.post("/network/test")
        async def network_test(payload: dict):
            """Try a TCP connection to host:port (the manual-add Test button)."""
            return await self._test_network_address(payload)

        return router

    async def _scan_network(self):
        """The scan route's answer: the decks discovery finds
        (deck_answers.scan_listing), or ``browse_available`` False when it
        cannot browse."""
        entries = self._network_deck_entries()
        browse = getattr(self.api, "mdns_browse", None)
        if not callable(browse):
            return {"browse_available": False, "found": []}
        try:
            results = await browse([NET_MDNS_SERVICE], duration=4.0)
        except Exception as e:
            self.api.log(f"Network deck scan failed: {e}", level="warning")
            return {"browse_available": False, "found": []}
        return {"browse_available": True, "found": scan_listing(results, entries)}

    async def _test_network_address(self, payload):
        """Try a TCP connection to host:port (the manual-add Test button),
        from the adapter Reach devices through names."""
        host = str(payload.get("host", "")).strip()
        try:
            port = int(payload.get("port", NET_DEFAULT_PORT))
        except (TypeError, ValueError):
            return {"success": False, "error": "invalid port"}
        if not host or not (0 < port < 65536):
            return {"success": False, "error": "enter a host or IP address"}
        try:
            ip = self.api.local_address(host)
        except ConnectionError as e:
            # The adapter chosen in Reach devices through has no address;
            # the sentence names it and says where to change it.
            return {"success": False, "error": str(e)}
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    host, port, local_addr=(ip, 0) if ip else None
                ),
                timeout=3.0,
            )
        except Exception as e:
            return {"success": False, "error": classify_net_error(e)}
        writer.close()
        return {"success": True}

    def _mirror_enabled(self, session):
        """Virtual decks always mirror; physical decks only while a Live View
        has turned mirroring on (set_live_mirror context action)."""
        return session.is_virtual or self._mirror_physical

    def _mirror(self, session, item, image):
        """Store a rendered PIL image for the Live View and schedule a bump.

        Captures the pre-native image (the native bytes are model-flipped /
        rotated). Failures never break rendering.
        """
        if not self._mirror_enabled(session) or Image is None:
            return
        try:
            buffer = io.BytesIO()
            image.save(buffer, "PNG")
        except Exception:
            return
        # Soft cap so a pathological config can't grow memory unbounded; a
        # full XL with strips is ~35 entries per deck.
        if len(self._mirror_blobs) > 512:
            self._mirror_blobs.pop(next(iter(self._mirror_blobs)), None)
        self._mirror_blobs[(session.serial, item)] = (buffer.getvalue(), "image/png")
        self._schedule_mirror_bump(session)

    def _drop_mirror_blobs(self, serial):
        for key in [k for k in self._mirror_blobs if k[0] == serial]:
            self._mirror_blobs.pop(key, None)

    def _schedule_mirror_bump(self, session):
        """Debounce render_version so a full-page render bumps state once."""
        if session.mirror_bump_handle is not None:
            session.mirror_bump_handle.cancel()
        loop = asyncio.get_event_loop()
        session.mirror_bump_handle = loop.call_later(
            0.05, lambda: asyncio.ensure_future(self._publish_mirror_version(session))
        )

    async def _publish_mirror_version(self, session):
        session.mirror_bump_handle = None
        if session.device_id not in self._sessions:
            return
        session.render_version += 1
        await self.api.state_set(
            f"{session.serial}.render_version", session.render_version
        )
        for index, color in list(session.touch_key_colors.items()):
            await self.api.state_set(f"{session.serial}.touch_key.{index}", color)

    async def _simulate_input(self, payload):
        """Run a simulated key/dial/touch input on a deck.

        Used by the IDE workbench (clicking a virtual or physical deck's
        image). Runs the exact same handler paths as hardware input. The
        payload (``{serial, type: key|dial_turn|dial_push|touch, ...}``) is
        read by context_actions.simulated_inputs.
        """
        serial = str(payload.get("serial", ""))
        session = next(
            (s for s in self._sessions.values() if s.serial == serial), None
        )
        if session is None:
            self.api.log(
                f"simulate_input: no connected deck with serial '{serial}'",
                level="warning",
            )
            return
        deck = session.deck
        inputs = simulated_inputs(
            payload, lambda: key_total(deck)
        )
        for kind, *args in inputs:
            if kind == "key":
                await self._on_key_change(session, deck, *args)
            elif kind == "dial":
                index, event, value = args
                await self._on_dial_event(
                    session, deck, index, SimpleNamespace(name=event), value
                )
            else:
                event, value = args
                await self._on_touchscreen_event(
                    session, deck, SimpleNamespace(name=event), value
                )

    async def _set_live_mirror(self, payload):
        """Toggle mirroring of physical decks (virtual decks always mirror).
        Turned on, every deck is redrawn so the mirror holds what it shows
        now; turned off, the physical decks' images are dropped."""
        turn_on = bool(payload.get("on"))
        if turn_on == self._mirror_physical:
            return
        self._mirror_physical = turn_on
        for session in list(self._sessions.values()):
            if turn_on:
                await self._render_deck(session)
            elif not session.is_virtual:
                self._drop_mirror_blobs(session.serial)

    # ──── Automation actions (driven by macro event.emit steps) ────

    def _sessions_for(self, serial):
        """Sessions an automation action targets: one serial, or every deck."""
        sessions = list(self._sessions.values())
        if serial:
            return [s for s in sessions if s.serial == serial]
        return sessions

    async def _flash_key(self, session, index, times):
        """Flash one key white to draw attention to it."""
        deck = session.deck
        if not session.drawable or session.overlay_active:
            return
        if not 0 <= index < key_total(deck):
            return
        is_touch = self._is_touch_key(session, index)
        white = None
        if not is_touch and Image is not None:
            white = self._create_button_image(session, plain("#ffffff"))
        for _ in range(times):
            if is_touch:
                self._apply_key_color(session, index, "#ffffff")
            elif white is not None:
                self._apply_key_image(session, index, white)
            await asyncio.sleep(0.18)
            await self._render_button(session, index)
            await asyncio.sleep(0.12)

    async def _show_message(self, session, text, seconds):
        """Splash a message across the whole deck, restoring it afterwards.

        While the overlay is up, normal renders are suppressed and the first
        key/dial/touch input dismisses it without firing any action.
        """
        if session.overlay_handle is not None:
            session.overlay_handle.cancel()
            session.overlay_handle = None
        session.overlay_active = True
        await self._draw_overlay(session, text)
        loop = asyncio.get_event_loop()
        session.overlay_handle = loop.call_later(
            seconds, lambda: asyncio.ensure_future(self._clear_overlay(session))
        )

    async def _clear_overlay(self, session):
        """Drop a show_message overlay and restore the normal rendering."""
        if session.overlay_handle is not None:
            session.overlay_handle.cancel()
            session.overlay_handle = None
        if not session.overlay_active:
            return
        session.overlay_active = False
        await self._render_deck(session)

    async def _draw_overlay(self, session, text):
        """Show ``text`` everywhere a deck can: across the keys (one canvas
        cut into key tiles, the touch keys lit white), then on the touch strip
        and the info screen. A strip or screen send the deck refuses is
        dropped silently; a refused key tile is logged as any key is."""
        deck = session.deck
        if not session.drawable or Image is None:
            return
        key_w, key_h = deck.key_image_format()["size"]
        if not key_w or not key_h:
            return
        self._overlay_keys(session, text, key_w, key_h)
        if deck.is_touch():
            strip = self._overlay_panel(text, deck, self._OVERLAY_ON_STRIP)
            if strip is not None:
                self._mirror(session, "touchscreen", strip)
                self._send_strip_image(deck, strip)
        screen = self._overlay_panel(text, deck, self._OVERLAY_ON_SCREEN)
        if screen is not None:
            self._mirror(session, "screen", screen)
            self._send_screen_image(deck, screen)

    def _overlay_keys(self, session, text, key_w, key_h):
        """The overlay on the keys: ``text`` on one canvas the size of the
        key grid, each LCD key showing its tile, the touch keys white."""
        deck = session.deck
        rows, cols = deck.key_layout()
        canvas = Image.new("RGB", (cols * key_w, rows * key_h), _OVERLAY_BACKGROUND)
        self._paste_label(
            canvas, overlay_keys_slot(text, (rows, cols), (key_w, key_h)), "#ffffff"
        )
        for index in lcd_key_indexes(deck):
            row, col = divmod(index, cols)
            tile = canvas.crop(
                (col * key_w, row * key_h, (col + 1) * key_w, (row + 1) * key_h)
            )
            self._apply_key_image(session, index, tile)
        for index in touch_key_indexes(deck):
            self._apply_key_color(session, index, "#ffffff")

    # Where the overlay writes on the strip and the screen: the deck's format
    # reader for its size, the text's inset (x, y) on each side, and the
    # smallest font it may shrink to.
    _OVERLAY_ON_STRIP = ("touchscreen_image_format", (8, 4), 16)
    _OVERLAY_ON_SCREEN = ("screen_image_format", (4, 2), 14)

    def _overlay_panel(self, text, deck, where):
        """The overlay's ``text`` on the strip or screen ``where`` names
        (``_OVERLAY_ON_STRIP`` or ``_OVERLAY_ON_SCREEN``), sized as the deck
        reports; None when the deck has none or cannot say its size."""
        format_reader, inset, min_font = where
        size = panel_size(deck, format_reader)
        if size is None:
            return None
        panel = Image.new("RGB", size, _OVERLAY_BACKGROUND)
        self._paste_label(
            panel, overlay_panel_slot(text, size, inset, min_font), "#ffffff"
        )
        return panel

    # ──── Key Handling ────

    async def _on_key_change(self, session, deck, key_index, pressed):
        """Handle a physical key press or release.

        In order: the release ends the press, an overlay swallows the input,
        the press is echoed and announced, then the key's entry runs in its
        press mode (``_KEY_MODES``, read by key_press.key_mode).
        """
        await self._note_input(session)
        if not pressed:
            await self._end_press(session, key_index)

        if await self._overlay_swallows_key(session, pressed):
            return
        if pressed:
            await self._publish_input_echo(session, "key", key_index)
        page = session.current_page
        event_type = "press" if pressed else "release"
        await self.api.event_emit(
            f"button.{event_type}",
            {"key": key_index, "page": page, "serial": session.serial},
        )

        assignment = self._get_button_assignment(session, page, key_index)
        if not assignment:
            return
        # A hidden button (visible_when false) is inert, and one that became
        # hidden mid-press must not leak a hold task or fire a stale action.
        if not await self._is_button_visible(assignment):
            self._drop_press(session, key_index)
            return
        if pressed:
            await self._hold_highlight(session, key_index)

        bindings = assignment.get("bindings", {})
        if not press_actions(bindings):
            return
        handler = self._key_mode_handler(key_mode(bindings))
        await getattr(self, handler)(session, key_index, pressed, bindings)

    # What a key's press does, by its mode (key_press.key_mode).
    _KEY_MODES = (
        ("hold_repeat", "_press_hold_repeat"),
        ("toggle", "_press_toggle"),
        ("tap_hold", "_press_tap_hold"),
    )

    @classmethod
    def _key_mode_handler(cls, mode):
        """The method that runs a key in ``mode``; a tap for any other."""
        return next((name for each, name in cls._KEY_MODES if each == mode), "_press_tap")

    async def _overlay_swallows_key(self, session, pressed):
        """True while a show_message overlay is up. The first press dismisses
        it and is swallowed (it must not fire the key's own action), and so is
        the matching release (its press already ended)."""
        if not session.overlay_active:
            return False
        if pressed:
            await self._clear_overlay(session)
        return True

    async def _end_press(self, session, key_index):
        """End a key's press at its release, whatever changed in between (page
        flipped, buttons edited or deleted, overlay appeared, visibility
        changed). Skipping this is how keys get stuck drawn pressed and how a
        hold-repeat task leaks and fires its action forever."""
        self._cancel_hold(session, key_index)
        was_pressed = key_index in session.pressed_keys
        session.pressed_keys.discard(key_index)
        if was_pressed and session.drawable:
            try:
                await self._render_button(session, key_index)
            except Exception:
                pass

    def _cancel_hold(self, session, key_index):
        """Stop a key's hold-repeat task, if it has one."""
        task_id = session.hold_tasks.pop(key_index, None)
        if task_id:
            self.api.cancel_task(task_id)

    def _drop_press(self, session, key_index):
        """Forget everything a key's press has under way: its hold task, its
        tap_hold start time and its press highlight."""
        self._cancel_hold(session, key_index)
        session.press_times.pop(key_index, None)
        session.pressed_keys.discard(key_index)

    async def _hold_highlight(self, session, key_index):
        """Mark a key held and redraw it. The mark lives in the render path,
        so a feedback or toggle redraw keeps the highlight rather than
        fighting it."""
        session.pressed_keys.add(key_index)
        if session.drawable:
            await self._render_button(session, key_index)

    async def _run_key(self, session, key_index, bindings, sent):
        """Run what ``sent`` (key_press.PRESS, TOGGLE_OFF or HOLD) runs on a
        key with these bindings (key_press.runs), in order."""
        await self._execute_actions(session, runs(bindings, sent), f"key {key_index}")

    async def _press_tap(self, session, key_index, pressed, bindings):
        """Tap: every action in order, on the press."""
        if pressed:
            await self._run_key(session, key_index, bindings, PRESS)

    async def _press_hold_repeat(self, session, key_index, pressed, bindings):
        """Hold-repeat: every action in order, every ``hold_repeat_ms`` while
        held (the panel's default when none usable is written:
        press_timing.py). The release's ``_end_press`` stops it."""
        if not pressed:
            return
        self._cancel_hold(session, key_index)
        # The task id is stored before any await, so a release that arrives
        # while the first run is under way finds the task to cancel. The
        # periodic task runs the actions almost at once.
        interval = press_seconds(press_entry(bindings).get("hold_repeat_ms"), "hold_repeat_ms")
        session.hold_tasks[key_index] = self.api.create_periodic_task(
            lambda: self._run_key(session, key_index, bindings, PRESS),
            interval_seconds=interval,
            name=f"hold_repeat_{session.serial}_{key_index}",
        )

    async def _press_toggle(self, session, key_index, pressed, bindings):
        """Toggle: on the press, what its Off runs while the toggle key reads
        on, else every action in order (key_press.runs); a key with on/off
        labels redraws a tenth of a second later, once the state has had time
        to change."""
        if not pressed:
            return
        press = press_entry(bindings)
        is_on = await self._toggle_is_on(press)
        await self._run_key(session, key_index, bindings, TOGGLE_OFF if is_on else PRESS)
        if press.get("on_label", "") or press.get("off_label", ""):
            await asyncio.sleep(0.1)
            await self._render_button(session, key_index)

    async def _press_tap_hold(self, session, key_index, pressed, bindings):
        """Tap or hold: at the release, what a long press runs when the key
        was held ``hold_threshold_ms`` or longer (the panel's default when
        none usable is written: press_timing.py), else every action in order
        (key_press.runs)."""
        threshold = press_seconds(press_entry(bindings).get("hold_threshold_ms"), "hold_threshold_ms")
        if pressed:
            session.press_times[key_index] = asyncio.get_event_loop().time()
            return
        if key_index not in session.press_times:
            # A release with no recorded press (the press was swallowed
            # while the button was hidden) fires nothing.
            return
        held = asyncio.get_event_loop().time() - session.press_times.pop(key_index)
        await self._run_key(session, key_index, bindings, HOLD if held >= threshold else PRESS)

    async def _toggle_is_on(self, press):
        """Whether a toggle key's ``toggle_key`` reads as on (looks.toggle_lit:
        never without one, nor while the device behind it is away)."""
        toggle_key = press.get("toggle_key", "")
        if not toggle_key:
            return False
        value = await self.api.state_get(toggle_key)
        return toggle_lit(press, value, await self._away(toggle_key))

    async def _away(self, key):
        """Whether the device ``key`` reports from is away
        (reading_offline.py), so what it reads is drawn as no reading."""
        return await reading_offline(key, self.api.state_get)

    async def _execute_actions(self, session, actions, source):
        """Execute a list of action bindings sequentially, in order."""
        for action in actions:
            if isinstance(action, dict):
                await self._execute_action(session, action, source)

    async def _execute_action(self, session, action_binding, source):
        """Run one action binding by its type: one runner for each of
        ``ACTION_KINDS`` (``_ACTION_RUNNERS``); any other type does nothing.
        ``source`` only labels log lines (e.g. ``key 3``, ``dial 0``).
        """
        kind = action_binding.get("action", "")
        runner = self._ACTION_RUNNERS.get(kind) if isinstance(kind, str) else None
        if runner is not None:
            await runner(self, session, action_binding, source)

    async def _run_navigate(self, session, action_binding, source):
        """Change the deck's page: one step for the next- or previous-page
        word, else to the page the value names (pages.py); a value that
        names no page does nothing. A failure is logged, never raised."""
        page = action_binding.get("page", "")
        step = page_step(page)
        target = session.current_page + step if step is not None else page_number(page)
        if target is None:
            return
        try:
            await self._change_page(session, target)
        except Exception as e:
            self.api.log(f"Error changing page from {source}: {e}", level="error")

    async def _run_macro(self, session, action_binding, source):
        """Run the binding's macro; a failure is logged, never raised."""
        macro = action_binding.get("macro", "")
        if not macro:
            return
        try:
            await self.api.macro_execute(macro)
            self.api.log(f"Executed macro '{macro}' from {source}", level="debug")
        except Exception as e:
            self.api.log(f"Error executing macro '{macro}': {e}", level="error")

    async def _run_device_command(self, session, action_binding, source):
        """Send a device command, with its ``params`` when they are an object;
        a failure is logged, never raised."""
        device = action_binding.get("device", "")
        command = action_binding.get("command", "")
        if not (device and command):
            return
        params = action_binding.get("params")
        try:
            await self.api.device_command(device, command, params if isinstance(params, dict) else None)
            self.api.log(f"Sent {command} to {device} from {source}", level="debug")
        except Exception as e:
            self.api.log(f"Error sending command: {e}", level="error")

    async def _run_state_set(self, session, action_binding, source):
        """Write the binding's value through the deck's write rule
        (``_apply_state_set``); a failure is logged, never raised."""
        key = action_binding.get("key", "")
        if not key:
            return
        try:
            await self._apply_state_set(key, action_binding.get("value"))
        except Exception as e:
            self.api.log(f"Error setting state '{key}': {e}", level="error")

    # What each action type runs, one runner per ACTION_KINDS entry.
    _ACTION_RUNNERS = {
        "macro": _run_macro,
        "device.command": _run_device_command,
        "state.set": _run_state_set,
        "navigate": _run_navigate,
    }

    async def _apply_state_set(self, key, value):
        """Write a state value through the deck's write rule
        (key_entries.write_door): its own ``plugin.<id>.*`` state via
        ``state_set``, a ``var.*`` user variable via ``variable_set``. Anything
        else is a confused-deputy write, dropped with a warning."""
        door = write_door(key, self.api.plugin_id)
        if door == "state":
            await self.api.state_set(key, value)
        elif door == "variable":
            await self.api.variable_set(variable_name(key), value)
        else:
            self.api.log(
                f"Ignoring state.set to '{key}': a surface button may only write "
                f"its own plugin.{self.api.plugin_id}.* state or a var.* user variable.",
                level="warning",
            )

    # ──── Dials (decks with rotary encoders) ────

    async def _execute_per_detent(self, session, actions, detents, source):
        """Run a turn's action list once per detent moved (capped at 8 per
        event) so a command-per-click mapping tracks fast spins."""
        turn = action_list(actions)
        if not turn:
            return
        for _ in range(min(abs(int(detents)), 8)):
            await self._execute_actions(session, turn, source)

    async def _on_dial_event(self, session, deck, dial, event, value):
        """Handle a dial turn or push (dials.py says what each one runs).

        A ``press``-only dial fires on the push. One with a ``long_press`` or
        a push-and-turn binding waits for the release: a quick release runs
        ``press``, a held one ``long_press``, and a push during which the dial
        turned runs neither (it was a grip, not a click).

        Event kinds are matched by enum name (``TURN``/``PUSH``) so this
        module never needs the StreamDeck enums at import time (they only
        exist after the lazy import, and tests run without the library).
        """
        await self._note_input(session)
        if session.overlay_active:
            await self._clear_overlay(session)
            return  # the input that dismisses an overlay never fires actions
        kind = getattr(event, "name", None)
        entry = dial_entry(self._deck_config(session), dial)
        if kind == "PUSH":
            handler = self._dial_pushed if value else self._dial_released
            await handler(session, dial, entry)
        elif kind == "TURN":
            await self._dial_turned(session, dial, entry, value)

    async def _dial_pushed(self, session, dial, entry):
        """The push: echoed and announced, then ``press`` at once, or the
        push's start noted for its release."""
        await self._publish_input_echo(session, "dial", dial)
        await self.api.event_emit("dial.press", {"dial": dial, "serial": session.serial})
        if push_deferred(entry):
            session.dial_press_times[dial] = asyncio.get_running_loop().time()
            session.dial_turned.discard(dial)
        elif entry:
            await self._execute_actions(
                session, action_list(entry.get("press")), f"dial {dial}"
            )

    async def _dial_released(self, session, dial, entry):
        """The release of a deferred push that did not turn: its click."""
        press_time = session.dial_press_times.pop(dial, None)
        turned = dial in session.dial_turned
        session.dial_turned.discard(dial)
        if press_time is None or turned:
            return  # no deferred push was noted, or it was a grip
        if not push_deferred(entry):
            return  # the dial's binding no longer waits for its release
        held = asyncio.get_running_loop().time() - press_time
        await self._execute_actions(session, release_actions(entry, held), f"dial {dial}")

    async def _dial_turned(self, session, dial, entry, value):
        """A turn of ``value`` detents: echoed whatever the value, announced,
        then its adjust and its turn binding, once per detent. A turn while
        held marks the push a grip."""
        await self._publish_input_echo(session, "dial", dial)
        try:
            detents = int(value)
        except (TypeError, ValueError):
            return
        if detents == 0:
            return
        await self.api.event_emit(
            "dial.turn", {"dial": dial, "amount": detents, "serial": session.serial}
        )
        if not entry:
            return
        held = dial in session.dial_press_times
        if held:
            session.dial_turned.add(dial)
        adjust, actions = turn_route(entry, detents, held)
        if adjust:
            await self._apply_dial_adjust(adjust, detents)
        await self._execute_per_detent(session, actions, detents, f"dial {dial}")

    async def _apply_dial_adjust(self, adjust, detents):
        """Move an adjust's state value by ``detents`` turned
        (dials.turned_value), so spinning a dial fast moves it further.
        Writes go through the same scope rule as state.set actions (own
        ``plugin.<id>.*`` state or ``var.*`` user variables only).
        """
        key = adjust.get("key", "")
        current = await self.api.state_get(key)
        await self._apply_state_set(key, turned_value(adjust, current, detents))

    # ──── Touchscreen strip (decks with a touch strip) ────

    def _touch_zones(self, session):
        """The strip's zones with their pixel bounds (dials.lay_out_zones):
        the declared ``touchscreen.zones``, else one under each dial that
        shows its label and adjust value, so a configured dial gets a live
        readout with no more config."""
        if not session.deck:
            return []
        width = strip_width(session.deck)
        return lay_out_zones(self._deck_config(session), session.deck.dial_count, width)

    def _zone_at(self, session, x):
        """Return the touchscreen zone containing pixel ``x``, or None."""
        for zone in self._touch_zones(session):
            if zone["x"] <= x < zone["x"] + zone["w"]:
                return zone
        return None

    async def _apply_touch_fader(self, drag, zone, x_px):
        """Set a drag_adjust value from where a touch lands on its zone
        (dials.fader_value). True when written; False (with a debug log) when
        the adjust has no usable bounds, so the caller can step instead.
        """
        value = fader_value(drag, zone, x_px)
        if value is None:
            self.api.log(
                "Touch fader needs min and max on its adjust; ignoring touch",
                level="debug",
            )
            return False
        await self._apply_state_set(drag.get("key", ""), value)
        return True

    async def _flash_touch_zone(self, session, zone_index):
        """Brief lighten + border flash on a touched zone.

        The glass always acknowledges a touch, configured or not — the same
        role the momentary press highlight plays on keys.
        """
        if not session.drawable:
            return
        old = session.flash_zones.pop(zone_index, None)
        if old is not None:
            old.cancel()
        session.flash_zones[zone_index] = asyncio.get_running_loop().call_later(
            0.15, self._end_zone_flash, session, zone_index
        )
        await self._render_strip_zone(session, zone_index)

    def _end_zone_flash(self, session, zone_index):
        session.flash_zones.pop(zone_index, None)
        self._schedule_strip_render(session, [zone_index])

    async def _on_touchscreen_event(self, session, deck, event, value):
        """Handle a touchscreen tap, long-press, or drag.

        SHORT runs the zone's ``touch`` actions; LONG runs ``long_touch``
        (falling back to ``touch`` when not configured). DRAG arrives as one
        event carrying start and end x — a horizontal swipe adjusts the
        zone's ``drag_adjust`` value like turning a dial (one detent per
        8 px of travel).
        """
        await self._note_input(session)
        if session.overlay_active:
            await self._clear_overlay(session)
            return  # the input that dismisses an overlay never fires actions
        kind = getattr(event, "name", None)
        if kind not in ("SHORT", "LONG", "DRAG") or not isinstance(value, dict):
            return
        touch_x = value.get("x")
        if isinstance(touch_x, (int, float)):
            await self._publish_input_echo(session, "touch", int(touch_x))
        if kind == "DRAG":
            await self._touch_dragged(session, value)
        elif isinstance(touch_x, (int, float)):
            await self._touch_tapped(session, kind, int(touch_x))

    async def _touch_dragged(self, session, value):
        """A swipe from ``x`` to ``x_out``: the zone it starts in flashes and
        its live ``drag_adjust`` moves, set from where the swipe ends on a
        fader zone, else one step per 8 px of travel."""
        x = value.get("x")
        x_out = value.get("x_out")
        if not isinstance(x, (int, float)) or not isinstance(x_out, (int, float)):
            return
        zone = self._zone_at(session, int(x))
        if zone is None:
            return
        await self._flash_touch_zone(session, zone["index"])
        drag = live_adjust(zone.get("drag_adjust"))
        if drag is None:
            return
        fader = zone_fader(zone)
        if fader is not None and await self._apply_touch_fader(fader, zone, int(x_out)):
            return
        detents = int((x_out - x) / 8)  # truncate toward zero
        if detents:
            await self._apply_dial_adjust(drag, detents)

    async def _touch_tapped(self, session, kind, x):
        """A tap (SHORT) or long touch (LONG) at ``x``: announced, then the
        zone there flashes and runs ``long_touch`` (LONG, when it has one) or
        ``touch``. A tap on a fader zone sets its value from the touch
        position instead."""
        await self.api.event_emit("touchscreen.touch", {"x": x, "serial": session.serial})
        zone = self._zone_at(session, x)
        if zone is None:
            return
        await self._flash_touch_zone(session, zone["index"])
        fader = zone_fader(zone) if kind == "SHORT" else None
        if fader is not None and await self._apply_touch_fader(fader, zone, x):
            return
        actions = zone.get("long_touch") if kind == "LONG" else None
        if not actions:
            actions = zone.get("touch")
        await self._execute_actions(session, action_list(actions), "touchscreen")

    # ──── Display elements (shared by zones, info items, and keys) ────

    async def _live_label(self, element):
        """An element's label: the value its ``label_source`` reads when that
        is set, spelled as a touch panel spells it (``value_words``), else its
        own ``label``, which a reading that has not arrived, or one from a
        device that is away, keeps too."""
        label = element.get("label", "")
        source = element.get("label_source")
        if source:
            live = await self.api.state_get(source)
            if live is not None and not await self._away(source):
                return value_words(live)
        return label

    async def _live_value(self, element):
        """An element's live value and its value line (looks.value_line, at
        its ``display_decimals``: decimals.py), or ``(None, "")`` without a
        ``value_source``. A reading that has not arrived, or one from a device
        that is away, is no value: its line reads ``--``."""
        source = element.get("value_source")
        if not source:
            return None, ""
        raw_value = await self.api.state_get(source)
        if raw_value is not None and await self._away(source):
            raw_value = None
        places = display_decimals(element.get("display_decimals"))
        return raw_value, value_line(raw_value, element.get("unit"), places)

    async def _styled_look(self, feedback, look):
        """``look`` restyled by a feedback config (looks.styled), reading the
        key it watches; without a key it reads nothing and keeps the look, and
        while the device behind the key is away it claims no state."""
        if not (isinstance(feedback, dict) and feedback.get("key")):
            return look
        key = feedback["key"]
        return styled(feedback, await self.api.state_get(key), look, await self._away(key))

    async def _resolve_display(self, element, default_bg, default_fg):
        """What a display element (zone / info item) shows, as a Look.

        Shared schema: ``label`` / ``label_source`` (live override), ``icon``
        (Lucide or asset://), ``value_source`` + ``unit`` (live value text;
        ``value_static`` for fixed text), ``meter`` (bounds defaulting from
        the element's drag_adjust), and ``feedback`` (conditional styling).
        """
        label = await self._live_label(element)
        icon = element.get("icon") or None
        bg = element.get("bg_color") or default_bg
        fg = element.get("text_color") or default_fg
        if element.get("value_static") is not None:
            raw_value, value_text = None, str(element["value_static"])
        else:
            raw_value, value_text = await self._live_value(element)
        label, icon, bg, fg = await self._styled_look(
            element.get("feedback"), (label, icon, bg, fg)
        )
        meter = meter_fill(element.get("meter"), raw_value, element.get("drag_adjust"))
        return Look(label, icon, bg, fg, value_text, meter)

    async def _draw_strip_zone(self, session, img, zone, height):
        """Draw one display element into a strip or screen image at its
        pixel bounds: its background, then its icon, text and meter where
        layouts.zone_layout puts them, its touch flash, and the divider from
        the zone before it."""
        draw = ImageDraw.Draw(img)
        zx, zw = zone["x"], zone["w"]
        bg = self._deck_setting(session, "button_color", "#1a1a2e")
        fg = self._deck_setting(session, "text_color", "#e0e0e0")
        look = await self._resolve_display(zone, bg, fg)
        draw.rectangle([zx, 0, zx + zw - 1, height - 1], fill=look.bg_color)
        icon_img = self._render_icon(look.icon, look.text_color, 72) if look.icon else None
        layout = zone_layout((zx, zw), height, look, icon_img is not None)
        self._paint_layout(img, layout, look.text_color, icon_img)
        if zone.get("index") in session.flash_zones:
            self._lighten_zone(img, zx, zw, height)
        if zx > 0:
            draw.line([(zx, 8), (zx, height - 8)], fill="#3a3a4e", width=1)

    @staticmethod
    def _lighten_zone(img, zx, zw, height):
        """A touched zone's press highlight: its region lightened, inside a
        white border."""
        region = img.crop((zx, 0, zx + zw, height))
        overlay = Image.new("RGB", region.size, (255, 255, 255))
        img.paste(Image.blend(region, overlay, 0.22), (zx, 0))
        ImageDraw.Draw(img).rectangle(
            [zx + 1, 1, zx + zw - 2, height - 2],
            outline=(255, 255, 255), width=2,
        )

    # ──── Idle clock (unconfigured displays are never dead black) ────

    @staticmethod
    def _clock_text():
        """Current time + date strings (12-hour where the locale has an
        AM/PM notion, 24-hour elsewhere)."""
        now = time.localtime()
        ampm = time.strftime("%p", now)
        if ampm:
            hour = now.tm_hour % 12 or 12
            time_str = f"{hour}:{now.tm_min:02d} {ampm}"
        else:
            time_str = time.strftime("%H:%M", now)
        return time_str, time.strftime("%a %b %d", now)

    def _draw_clock(self, img, width, height, fg):
        """Draw the idle clock — proof the glass works, useful in a rack."""
        time_slot, date_slot = clock_slots(width, height, *self._clock_text())
        self._paste_label(img, time_slot, fg)
        self._paste_label(img, date_slot, "#8a8a9a")

    def _strip_idle_mode(self, session):
        """What a deck's idle touch strip shows (screens.strip_idle_mode, read
        from its config view): CLOCK or BLANK, None when not idle."""
        return strip_idle_mode(self._deck_config(session))

    def _info_idle_mode(self, session):
        """What a deck's idle info screen shows (screens.info_idle_mode, read
        from its config view): CLOCK or BLANK, None when not idle."""
        return info_idle_mode(self._deck_config(session).get("info_strip"))

    async def _tick_clock(self, session):
        """Re-render idle clocks when the wall-clock minute changes
        (rides the watchdog tick)."""
        minute = time.localtime().tm_min
        if minute == session.clock_minute:
            return
        session.clock_minute = minute
        if not session.drawable:
            return
        if session.deck.is_touch() and self._strip_idle_mode(session) == CLOCK:
            await self._render_touchscreen(session)
        if self._info_idle_mode(session) == CLOCK:
            await self._render_info_strip(session)

    async def _render_touchscreen(self, session):
        """Render the touchscreen strip: one display element per zone.

        Zones carry the full display schema (live label, icon, value + unit,
        meter bar, conditional feedback styling). With nothing configured
        the strip shows the idle clock (or stays blank when asked). The
        rendered image is cached on the session so a single-zone change can
        redraw partially.
        """
        deck = session.deck
        if not self._strip_ready(session):
            return
        strip = strip_format(deck)
        if strip is None:
            return
        _fmt, width, height = strip
        bg = self._deck_setting(session, "button_color", "#1a1a2e")
        img = await self._strip_body(session, Image.new("RGB", (width, height), bg))
        session.strip_image = img
        self._mirror(session, "touchscreen", img)
        self._send_strip_image(deck, img, failure="Error setting touchscreen image")

    def _strip_ready(self, session):
        """True when the touch strip can be drawn now: an attached deck with a
        screen and a strip, and no show_message overlay owning the display."""
        return session.drawable and session.deck.is_touch() and not session.overlay_active

    async def _strip_body(self, session, img):
        """What the strip shows, drawn on ``img`` (the strip's size, in its
        background): its zones, or with nothing configured the idle content,
        lightened as a whole while a touch flashes. Returns the image to
        send."""
        idle = self._strip_idle_mode(session)
        if not idle:
            for zone in self._touch_zones(session):
                await self._draw_strip_zone(session, img, zone, img.height)
            return img
        self._draw_idle(session, img, idle)
        if not session.flash_zones:
            return img
        return Image.blend(img, Image.new("RGB", img.size, (255, 255, 255)), 0.18)

    def _draw_idle(self, session, img, idle):
        """An idle strip's or info screen's content on ``img``: the clock in
        the deck's text color for CLOCK, else nothing."""
        if idle == CLOCK:
            width, height = img.size
            fg = self._deck_setting(session, "text_color", "#e0e0e0")
            self._draw_clock(img, width, height, fg)

    def _schedule_strip_render(self, session, zones=None):
        """Coalesce strip redraws (~40 ms debounce): collect dirty zones,
        then redraw only those regions when possible, the whole strip when
        not (``zones=None`` means everything)."""
        if zones is None or session.strip_dirty == "all":
            session.strip_dirty = "all"
        else:
            if not isinstance(session.strip_dirty, set):
                session.strip_dirty = set()
            session.strip_dirty.update(zones)
        if session.strip_render_task and not session.strip_render_task.done():
            return
        session.strip_render_task = asyncio.create_task(
            self._flush_strip_render(session)
        )

    async def _flush_strip_render(self, session):
        """The debounced redraw: after each pause, whatever is pending, round
        after round while more arrives; the strip is free for the next
        redraw however this ends."""
        try:
            while session.strip_dirty:
                await asyncio.sleep(0.04)
                dirty = session.strip_dirty
                session.strip_dirty = None
                await self._redraw_strip(session, dirty)
        finally:
            session.strip_render_task = None

    async def _redraw_strip(self, session, dirty):
        """One round of the debounced redraw: the whole strip for ``"all"``
        or with no strip image to draw into, else each dirty zone in index
        order."""
        if dirty == "all" or session.strip_image is None:
            await self._render_touchscreen(session)
            return
        for index in sorted(dirty):
            await self._render_strip_zone(session, index)

    async def _render_strip_zone(self, session, zone_index):
        """Redraw one zone into the cached strip image and ship only that
        region to the deck (the hardware accepts partial-region updates). The
        whole strip redraws instead when a region cannot be sent alone: an
        idle strip (no zone regions; also how the idle touch flash draws and
        clears), a flipped or rotated format (a region would land in the wrong
        place), or a zone the strip no longer has."""
        deck = session.deck
        if not self._strip_ready(session) or session.strip_image is None:
            return
        if self._strip_idle_mode(session):
            await self._render_touchscreen(session)
            return
        strip = strip_format(deck)
        if strip is None:
            return
        fmt, width, height = strip
        if fmt.get("flip", (False, False)) != (False, False) or fmt.get("rotation", 0):
            await self._render_touchscreen(session)
            return
        zones = self._touch_zones(session)
        if not 0 <= zone_index < len(zones):
            await self._render_touchscreen(session)
            return
        await self._redraw_zone_region(session, zones[zone_index], width, height)

    async def _redraw_zone_region(self, session, zone, width, height):
        """Draw ``zone`` into the cached strip image, mirror the whole strip,
        and send the zone's columns clipped to the strip's ``width``; nothing
        is sent for a zone wholly off the strip."""
        img = session.strip_image
        await self._draw_strip_zone(session, img, zone, height)
        self._mirror(session, "touchscreen", img)
        zx = max(0, int(zone["x"]))
        zw = min(int(zone["w"]), width - zx)
        if zw <= 0:
            return
        region = img.crop((zx, 0, zx + zw, height))
        self._send_strip_image(session.deck, region, x=zx, failure="Error setting touchscreen region")

    # ──── Info strip (decks with a secondary info screen) ────

    async def _render_info_strip(self, session):
        """Render the secondary info screen from the ``info_strip`` config.

        The config is a display element (live label, icon, value + unit,
        meter, feedback styling); the legacy ``{"source": "state"|"text",
        "key"/"text", "label"}`` shape still works. Re-rendered when a
        watched key changes.
        """
        deck = session.deck
        if not session.drawable:
            return
        if session.overlay_active:
            return  # a show_message overlay owns the display right now
        size = panel_size(deck, "screen_image_format")
        if size is None:
            return  # this deck has no info screen
        width, height = size

        bg = self._deck_setting(session, "button_color", "#1a1a2e")
        img = Image.new("RGB", (width, height), bg)

        idle = self._info_idle_mode(session)
        if idle is None:
            cfg = self._deck_config(session).get("info_strip")
            for element in info_items(cfg, width):
                await self._draw_strip_zone(session, img, element, height)
        else:
            self._draw_idle(session, img, idle)

        self._mirror(session, "screen", img)
        self._send_screen_image(deck, img, failure="Error setting info strip image")

    # ──── Brightness (auto rules + idle dim) ────

    async def _current_brightness_level(self, session):
        """The level a deck shows now (brightness.py): its first
        ``auto_brightness`` rule whose ``when`` holds, else its unit's own
        base level."""
        rules = self._deck_config(session).get("auto_brightness", [])
        for when, level in rule_levels(rules):
            if await self._eval_condition(when, DECIDE):
                return clamp_level(level)
        return base_level(self.api.config, session.serial)

    def _set_deck_brightness(self, session, level):
        """Apply a brightness level to a deck (best-effort)."""
        if not session.deck:
            return
        try:
            session.deck.set_brightness(level)
        except Exception as e:
            self.api.log(f"Error setting brightness: {e}", level="debug")

    async def _apply_active_brightness(self, session):
        """Re-apply the rule-or-base brightness (used on wake and rule change)."""
        if not session.deck:
            return
        self._set_deck_brightness(session, await self._current_brightness_level(session))

    async def _check_idle_dim(self, session):
        """Dim a deck once no input has arrived for its ``idle_dim`` delay
        (brightness.idle_dim_setting), to its idle level.

        Runs on the watchdog tick. Any key/dial/touch input wakes the deck via
        ``_note_input``.
        """
        if session.idle_dimmed:
            return
        setting = idle_dim_setting(self._deck_config(session).get("idle_dim"))
        if setting is None:
            return
        after, level = setting
        if asyncio.get_event_loop().time() - session.last_input >= after:
            session.idle_dimmed = True
            self._set_deck_brightness(session, clamp_level(level))

    async def _note_input(self, session):
        """Record user input: resets the idle timer and wakes a dimmed deck."""
        was_dimmed = session.idle_dimmed
        self._restart_idle_clock(session)
        if was_dimmed:
            await self._apply_active_brightness(session)

    @staticmethod
    def _restart_idle_clock(session):
        """The deck counts as just used: not dimmed, and its idle delay runs
        from now. The caller applies the brightness it wakes to."""
        session.last_input = asyncio.get_event_loop().time()
        session.idle_dimmed = False

    async def _publish_input_echo(self, session, kind, index):
        """Publish ``<serial>.last_input`` so the IDE can flash the control.

        Format ``"<kind>:<index>:<seq>"`` — the monotonic seq makes repeated
        presses of the same control still produce a state change (the state
        store dedupes writes of an unchanged value).
        """
        session.input_seq += 1
        await self.api.state_set(
            f"{session.serial}.last_input", f"{kind}:{int(index)}:{session.input_seq}"
        )

    # ──── Page Navigation ────

    def _effective_page_count(self, session):
        """How many pages a deck's config view makes: pages exist by being
        used, so there is no page-count setting (pages.py says what counts)."""
        return page_count(self._deck_config(session))

    async def _change_page(self, session, new_page):
        """Switch a deck to a different button page."""
        max_pages = self._effective_page_count(session)
        if new_page < 0:
            new_page = 0
        elif new_page >= max_pages:
            new_page = max_pages - 1

        if new_page == session.current_page:
            return

        session.current_page = new_page
        await self.api.state_set(f"{session.serial}.current_page", new_page)
        if self._primary_session() is session:
            await self.api.state_set("current_page", new_page)
        await self._render_all_buttons(session)
        self.api.log(f"Switched to page {new_page}", level="debug")

    # ──── Button Rendering ────

    async def _render_deck(self, session):
        """Redraw everything a deck shows: its keys on the page showing, then
        its touch strip, then its info screen (each draws nothing on a deck
        without one)."""
        await self._render_all_buttons(session)
        await self._render_touchscreen(session)
        await self._render_info_strip(session)

    async def _render_all_buttons(self, session):
        """Render every key for a deck's current page (LCD keys + touch keys)."""
        if not session.drawable:
            return

        for key_index in range(key_total(session.deck)):
            await self._render_button(session, key_index)

    @staticmethod
    def _is_touch_key(session, key_index):
        """True for the color-only touch keys indexed after the LCD keys
        (deck_profile.is_touch_key); False with no deck."""
        if not session.deck:
            return False
        return is_touch_key(session.deck, key_index)

    async def _render_button(self, session, key_index):
        """Draw one key from its entry and the state it reads: an LCD key's
        image, or a touch key's color."""
        if not session.drawable:
            return
        if session.overlay_active:
            return  # a show_message overlay owns the display right now

        touch_key = self._is_touch_key(session, key_index)
        assignment = self._get_button_assignment(
            session, session.current_page, key_index
        )
        # Touch keys have no LCD: an unassigned one just goes dark.
        if touch_key and not assignment:
            self._apply_key_color(session, key_index, "#000000")
            return
        # Hidden by visible_when: a blank black key, nothing else.
        if assignment and not await self._is_button_visible(assignment):
            self._blank_key(session, key_index, touch_key)
            return

        look = await self._key_look(session, assignment)
        macro_mark = session.macro_mark_showing(key_index)
        nav_active = self._navigates_here(session, assignment)
        held = key_index in session.pressed_keys

        if touch_key:
            color = touch_key_color(look.bg_color, macro_mark, nav_active, held)
            self._apply_key_color(session, key_index, color)
            return
        image = self._create_button_image(session, look)
        self._apply_key_image(
            session, key_index, self._marked_image(image, nav_active, held, macro_mark)
        )

    def _navigates_here(self, session, assignment):
        """True for a key whose press navigates to the page showing: its
        "you are here" treatment makes page-switcher rows read as tabs."""
        target = key_target_page(assignment) if assignment else None
        return target is not None and target == session.current_page

    def _blank_key(self, session, key_index, is_touch_key):
        """A hidden key: a dark touch key, or a black LCD key."""
        if is_touch_key:
            self._apply_key_color(session, key_index, "#000000")
        else:
            self._apply_key_image(
                session, key_index,
                self._create_button_image(session, plain("#000000")),
            )

    async def _key_look(self, session, assignment):
        """What a key shows before any mark: its label, icon and colors, then
        the live label and value, the toggle label and the feedback style, read
        in that order. An unassigned key shows the deck's colors."""
        bg_color = self._deck_setting(session, "button_color", "#1a1a2e")
        text_color = self._deck_setting(session, "text_color", "#e0e0e0")
        if not assignment:
            return Look("", None, bg_color, text_color, "", None)
        label = await self._live_label(assignment)
        icon = assignment.get("icon") or None
        raw_value, value_text = await self._live_value(assignment)
        # Keys have no surrounding adjust, so a key meter draws only when
        # enabled (bounds default to 0..100).
        meter = meter_fill(assignment.get("meter"), raw_value)
        bg_color = assignment.get("bg_color") or bg_color
        text_color = assignment.get("text_color") or text_color
        bindings = assignment.get("bindings", {})
        if not isinstance(bindings, dict):
            return Look(label, icon, bg_color, text_color, value_text, meter)
        label = await self._toggle_label(bindings, label)
        label, icon, bg_color, text_color = await self._styled_look(
            bindings.get("feedback"), (label, icon, bg_color, text_color)
        )
        return Look(label, icon, bg_color, text_color, value_text, meter)

    async def _toggle_label(self, bindings, label):
        """A toggle key's ``on_label`` while its toggle key reads on and its
        ``off_label`` while it does not; ``label`` when the one for that state
        is empty, the key is no toggle with a toggle key, or the device behind
        the toggle key is away (as on a touch panel, a toggle names no state
        it cannot see)."""
        press = press_entry(bindings)
        if press.get("mode") != "toggle":
            return label
        toggle_key = press.get("toggle_key", "")
        if not toggle_key or await self._away(toggle_key):
            return label
        if await self._toggle_is_on(press):
            return press.get("on_label", "") or label
        return press.get("off_label", "") or label

    def _marked_image(self, image, nav_active, held, macro_mark):
        """An LCD key's image with its marks drawn over it in order: "you are
        here", the press highlight, then a macro's run border."""
        if nav_active:
            image = self._apply_nav_active(image)
        if held:
            image = self._apply_press_highlight(image)
        if macro_mark:
            image = self._apply_macro_mark(image, macro_mark)
        return image

    def _apply_nav_active(self, image):
        """Subtle highlight for a page key whose target page is showing."""
        try:
            overlay = Image.new("RGB", image.size, (255, 255, 255))
            out = Image.blend(image, overlay, 0.12)
            draw = ImageDraw.Draw(out)
            w, h = out.size
            draw.rectangle([0, 0, w - 1, h - 1], outline=(138, 180, 147), width=2)
            return out
        except Exception:
            return image

    def _apply_key_color(self, session, key_index, color):
        """Set a touch key's RGB backlight from a hex color (thread-safe)."""
        if self._mirror_enabled(session):
            session.touch_key_colors[key_index] = color
            self._schedule_mirror_bump(session)
        r, g, b = hex_to_rgb(color)
        try:
            with session.deck:
                session.deck.set_key_color(key_index, r, g, b)
        except Exception as e:
            self.api.log(f"Error setting key {key_index} color: {e}", level="debug")

    def _apply_press_highlight(self, image):
        """Return a lightened, inset-bordered variant of a button image.

        Used as brief tactile feedback while a key is physically held. Any
        failure falls back to the original image so a press never blanks a key.
        """
        try:
            overlay = Image.new("RGB", image.size, (255, 255, 255))
            highlighted = Image.blend(image, overlay, 0.25)
            draw = ImageDraw.Draw(highlighted)
            w, h = image.size
            draw.rectangle([1, 1, w - 2, h - 2], outline=(255, 255, 255), width=2)
            return highlighted
        except Exception:
            return image

    def _apply_key_image(self, session, key_index, image):
        """Encode a PIL image and set it on a deck key (thread-safe)."""
        self._mirror(session, f"key_{key_index}", image)
        try:
            native_image = PILHelper.to_native_key_format(session.deck, image)
            with session.deck:
                session.deck.set_key_image(key_index, native_image)
        except Exception as e:
            self.api.log(f"Error setting key {key_index} image: {e}", level="debug")

    def _send_strip_image(self, deck, image, x=0, failure=None):
        """Set ``image`` on the touch strip at ``x``: the whole strip, or one
        zone's region (the strip takes partial updates). Converted to the
        deck's native format and set under its lock; a send the deck refuses
        is logged at debug after ``failure``'s words, or dropped silently
        without them. Unlike ``_apply_key_image`` it takes the deck the
        caller drew for and leaves the Live View mirror to the caller, which
        mirrors the whole strip when it sends one region."""
        width, height = image.size
        try:
            native = PILHelper.to_native_touchscreen_format(deck, image)
            with deck:
                deck.set_touchscreen_image(native, x, 0, width, height)
        except Exception as e:
            if failure:
                self.api.log(f"{failure}: {e}", level="debug")

    def _send_screen_image(self, deck, image, failure=None):
        """Set ``image`` on the info screen, the way ``_send_strip_image``
        sets the strip."""
        try:
            native = PILHelper.to_native_screen_format(deck, image)
            with deck:
                deck.set_screen_image(native)
        except Exception as e:
            if failure:
                self.api.log(f"{failure}: {e}", level="debug")

    def _create_button_image(self, session, look):
        """A key's image of ``look`` (looks.Look): its background, then its
        icon, text and meter bar where layouts.key_layout puts them."""
        image_format = session.deck.key_image_format()
        width = image_format["size"][0]
        height = image_format["size"][1]
        img = Image.new("RGB", (width, height), look.bg_color)
        icon_img = self._render_icon(look.icon, look.text_color, width) if look.icon else None
        layout = key_layout((width, height), look, icon_img is not None)
        self._paint_layout(img, layout, look.text_color, icon_img)
        return img

    def _paint_layout(self, img, layout, text_color, icon_img):
        """Paint a layout (layouts.py) onto ``img``: the rendered icon resized
        into its spot, each text slot in ``text_color``, then the meter."""
        spot = layout.icon
        if spot is not None:
            icon = icon_img.resize((spot.size, spot.size), Image.LANCZOS)
            img.paste(icon, (spot.x, spot.y), icon)
        for slot in layout.texts:
            self._paste_label(img, slot, text_color)
        if layout.meter is not None:
            self._draw_meter_bar(img, *layout.meter)

    @staticmethod
    def _draw_meter_bar(img, bar, meter):
        """A meter's track across ``bar`` (left, top, right, bottom), filled
        from the left by its fraction in its color."""
        left, top, right, bottom = bar
        frac, color = meter
        draw = ImageDraw.Draw(img)
        draw.rectangle([left, top, right, bottom], fill="#2a2a3e")
        fill_w = int((right - left) * frac)
        if fill_w > 0:
            draw.rectangle([left, top, left + fill_w, bottom], fill=color)

    # ──── Text Rendering (bundled font, word-wrap + shrink-to-fit) ────

    def _load_text_font(self):
        """Resolve the bundled text-font path used for button labels.

        ``arial.ttf`` exists only on Windows, so a bundled font keeps labels
        legible on Linux and the Pi. ``_text_font`` falls back to arial.ttf
        then PIL's bitmap default if this file is somehow missing.
        """
        text_ttf = Path(__file__).parent / "fonts" / "DejaVuSans.ttf"
        self._text_font_path = str(text_ttf) if text_ttf.exists() else None
        if self._text_font_path is None:
            self.api.log(
                "Bundled text font not found; labels will use a small default font",
                level="warning",
            )

    def _text_font(self, size):
        """The label font at ``size``, opened once (``_open_text_font``)."""
        font = self._font_cache.get(size)
        if font is None:
            font = self._font_cache[size] = self._open_text_font(size)
        return font

    def _open_text_font(self, size):
        """The bundled font at ``size``, else arial.ttf, else Pillow's
        built-in default; a font file that will not open is passed over."""
        for path in [p for p in (self._text_font_path, "arial.ttf") if p]:
            try:
                return ImageFont.truetype(path, size)
            except (IOError, OSError):
                continue
        return ImageFont.load_default()

    @staticmethod
    def _wrap_greedy(draw, text, font, max_width):
        """Greedy word-wrap: pack words onto lines no wider than ``max_width``.

        A single word longer than ``max_width`` keeps its own (overflowing)
        line — there's nothing to break it on; shrink-to-fit handles the rest.
        """
        words = text.split()
        if not words:
            return []
        lines = []
        current = words[0]
        for word in words[1:]:
            trial = f"{current} {word}"
            if draw.textlength(trial, font=font) <= max_width:
                current = trial
            else:
                lines.append(current)
                current = word
        lines.append(current)
        return lines

    def _paste_label(self, img, slot, color):
        """Draw a text slot (layouts.TextSlot) in ``color``, centered in its
        box, wrapped and shrunk; nothing for no text or an empty box."""
        if not slot.draws:
            return
        layer = self._render_label_layer(slot, color)
        img.paste(layer, (slot.x, slot.y), layer)

    def _render_label_layer(self, slot, color):
        """Render a text slot's text to an RGBA layer the size of its box,
        wrapped and shrunk to fit in at most ``max_lines`` lines. Cached like
        rendered icons."""
        label, w, h = slot.text, slot.w, slot.h
        max_font, max_lines = slot.max_font, slot.max_lines
        cache_key = (label, w, h, color, max_font, max_lines)
        cached = self._label_cache.get(cache_key)
        if cached is not None:
            return cached.copy()

        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)

        # Shrink the font from max_font down to an 8px floor until the wrapped
        # text fits the box in both dimensions and the line count.
        min_font = 8
        font = self._text_font(min_font)
        lines = self._wrap_greedy(draw, label, font, w)
        for size in range(max_font, min_font - 1, -1):
            candidate = self._text_font(size)
            wrapped = self._wrap_greedy(draw, label, candidate, w)
            if len(wrapped) > max_lines:
                continue
            ascent, descent = candidate.getmetrics()
            line_h = ascent + descent
            widest = max((draw.textlength(ln, font=candidate) for ln in wrapped), default=0)
            if line_h * len(wrapped) <= h and widest <= w:
                font, lines = candidate, wrapped
                break

        lines = lines[:max_lines]
        ascent, descent = font.getmetrics()
        line_h = ascent + descent
        total_h = line_h * len(lines)
        y = max(0, (h - total_h) // 2)
        for line in lines:
            line_w = draw.textlength(line, font=font)
            x = max(0, int((w - line_w) // 2))
            draw.text((x, y), line, fill=color, font=font)
            y += line_h

        self._label_cache[cache_key] = layer.copy()
        return layer

    # ──── Icon Rendering ────

    def _load_icon_font(self):
        """Load the bundled Lucide icon font and code point map."""
        fonts_dir = Path(__file__).parent / "fonts"
        ttf_path = fonts_dir / "lucide.ttf"
        info_path = fonts_dir / "lucide-info.json"

        if not ttf_path.exists():
            self.api.log("Lucide icon font not found, icons will not render", level="warning")
            return

        try:
            with open(info_path, "r", encoding="utf-8") as f:
                info = json.load(f)
            # Build name -> unicode char map
            # encodedCode values are like "\e589" — a backslash followed by
            # the full hex code point. Skip only the leading backslash.
            for name, data in info.items():
                encoded = data.get("encodedCode", "")
                if encoded.startswith("\\"):
                    code_point = int(encoded[1:], 16)
                    self._icon_map[name] = chr(code_point)
            self.api.log(f"Loaded {len(self._icon_map)} icon glyphs", level="debug")
        except Exception as e:
            self.api.log(f"Failed to load icon map: {e}", level="warning")

        self._icon_font_path = str(ttf_path)

    def _render_icon(self, icon_name, color, button_size):
        """Render an icon as an RGBA PIL Image.

        Supports:
          - Lucide icon names (rendered from the bundled TTF font)
          - asset:// references (loaded from project assets directory)
          - File paths to PNG/JPG images
        """
        if not icon_name:
            return None

        # Asset reference — load image file
        if icon_name.startswith("asset://"):
            return self._load_asset_icon(icon_name[8:], button_size)

        # Lucide icon — render from font
        return self._render_lucide_icon(icon_name, color, button_size)

    def _render_lucide_icon(self, icon_name, color, button_size):
        """Render a Lucide icon glyph to an RGBA image."""
        if not self._icon_map or not hasattr(self, "_icon_font_path"):
            return None

        char = self._icon_map.get(icon_name)
        if not char:
            return None

        # Check cache
        icon_size = int(button_size * 0.6)
        cache_key = (icon_name, icon_size, color)
        cached = self._icon_cache.get(cache_key)
        if cached is not None:
            return cached.copy()

        try:
            font = ImageFont.truetype(self._icon_font_path, icon_size)
            # Render glyph onto transparent image
            img = Image.new("RGBA", (icon_size, icon_size), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)

            # Measure and center the glyph
            bbox = draw.textbbox((0, 0), char, font=font)
            glyph_w = bbox[2] - bbox[0]
            glyph_h = bbox[3] - bbox[1]
            x = (icon_size - glyph_w) // 2 - bbox[0]
            y = (icon_size - glyph_h) // 2 - bbox[1]
            draw.text((x, y), char, fill=color, font=font)

            self._icon_cache[cache_key] = img.copy()
            return img
        except Exception as e:
            self.api.log(f"Failed to render icon '{icon_name}': {e}", level="debug")
            return None

    def _load_asset_icon(self, filename, button_size):
        """Load a custom icon from the project assets directory."""
        try:
            # Assets are stored relative to the project directory
            # The plugin API provides the project path via config
            assets_dir = Path(self.api.config.get("_project_dir", "")) / "assets"
            icon_path = assets_dir / filename
            if not icon_path.exists():
                return None
            icon = Image.open(icon_path).convert("RGBA")
            return icon
        except Exception as e:
            self.api.log(f"Failed to load asset icon '{filename}': {e}", level="debug")
            return None

    # ──── Conditions, Visibility & Auto-Page ────

    async def _eval_condition(self, cond, mode=DECIDE) -> bool:
        """Whether a visible_when / auto_page / auto_brightness condition
        holds against current state, for a reader in ``mode``: a key's
        visibility shows or hides (SURFACE), a page or brightness rule acts
        (DECIDE). The rule is conditions.py."""
        return await eval_condition(cond, self.api.state_get, self.api.log, mode)

    async def _is_button_visible(self, assignment) -> bool:
        """True unless the button's visible_when condition evaluates false."""
        bindings = assignment.get("bindings", {})
        if not isinstance(bindings, dict):
            return True
        visible_when = bindings.get("visible_when")
        if visible_when is None:
            return True
        return await self._eval_condition(visible_when, SURFACE)

    async def _evaluate_auto_page(self, session):
        """Return the page of the first matching auto_page rule, or None.

        Rules are evaluated in array order; the first whose ``when`` condition
        is true wins. The page index is clamped to the valid range.
        """
        rules = self._deck_config(session).get("auto_page", [])
        if not isinstance(rules, list):
            return None
        max_pages = self._effective_page_count(session)
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            when = rule.get("when")
            page = rule.get("page")
            if when is None or page is None:
                continue
            if await self._eval_condition(when, DECIDE):
                target = page_number(page)
                if target is None:
                    continue
                return max(0, min(target, max_pages - 1))
        return None

    # ──── State Subscriptions ────

    async def _setup_feedback_subscriptions(self, session):
        """Subscribe to every state key that can change a deck's keys, strips,
        brightness or page, and note which keys show which macro's run.

        Each deck subscribes against its own config view; what the view reads,
        and which parts of the deck redraw as a whole on each key, is the
        session's ``watch`` (watch_keys.py). Which keys redraw is asked of the
        config when the state changes.
        """
        session.watch = deck_watch(self._deck_config(session))
        callback = functools.partial(self._on_state_change, session)
        for key in session.watch.keys:
            sub_id = await self.api.state_subscribe(key, callback)
            session.feedback_subs.append(sub_id)

    async def _on_state_change(self, session, key, value, old_value):
        """Redraw what a watched state change touches, in order: an automatic
        page switch (which redraws the whole page and ends here), the strip
        zones, the info strip, the brightness (each when the session's
        ``watch`` says the key is theirs), then the keys on the page showing
        that read it (watch_keys.keys_watching, on the live config)."""
        if not session.drawable:
            return
        watch = session.watch
        # Only an auto_page key can page, so an ordinary feedback or
        # visibility change never overrides paging by hand.
        if key in watch.auto_page and await self._follow_auto_page(session):
            return
        if key in watch.touch_strip:
            self._schedule_strip_render(session, self._zones_watching(session, key))
        if key in watch.info_strip:
            await self._render_info_strip(session)
        if key in watch.brightness:
            await self._follow_auto_brightness(session)
        cfg = self._deck_config(session)
        for key_index in keys_watching(cfg, session.current_page, key):
            await self._render_button(session, key_index)

    def _zones_watching(self, session, key):
        """Indexes of the strip zones whose drawing reads a state key; None,
        the whole strip, when no zone does (a dial's adjust under explicit
        zones)."""
        zones = [
            i for i, zone in enumerate(self._touch_zones(session))
            if zone_watches_key(zone, key)
        ]
        return zones or None

    async def _follow_auto_brightness(self, session):
        """An ``auto_brightness`` key changed: the deck takes its rule-or-base
        level, unless idle dim has lowered it (an input that wakes the deck
        applies the level then)."""
        if not session.idle_dimmed:
            await self._apply_active_brightness(session)

    async def _follow_auto_page(self, session):
        """Switch to the page the auto_page rules choose; True when it did."""
        target = await self._evaluate_auto_page(session)
        if target is None or target == session.current_page:
            return False
        await self._change_page(session, target)
        return True

    # ──── Macro run feedback ────

    async def _on_macro_event(self, event_name, payload):
        """Mark keys whose bindings reference a macro that changed state (the
        mark an event sets is macro_marks.py)."""
        marked = mark_for_event(event_name)
        if marked is not None:
            await self._apply_macro_mark_event(*marked)

    async def _apply_macro_mark_event(self, macro_id, mark):
        """Mark every key whose press runs ``macro_id``, on every deck, and
        redraw the ones showing."""
        seconds = SHOW_SECONDS.get(mark)
        for session in list(self._sessions.values()):
            flash_ended = functools.partial(self._end_macro_flash, session)
            for page, key_index in session.watch.macro_keys.get(macro_id) or ():
                session.mark_macro_run((page, key_index), mark)
                if seconds is not None:
                    session.flash_macro_mark((page, key_index), seconds, flash_ended)
                if session.shows(page):
                    await self._render_button(session, key_index)

    def _end_macro_flash(self, session, page, key_index):
        asyncio.ensure_future(self._clear_macro_mark(session, page, key_index))

    async def _clear_macro_mark(self, session, page, key_index):
        """A result flash is over: its key draws as usual again, unless the
        deck has gone."""
        attached = session.device_id in self._sessions
        if session.end_macro_flash((page, key_index), attached) and session.shows(page):
            await self._render_button(session, key_index)

    def _apply_macro_mark(self, image, mark):
        """Border (+ loader glyph while running) showing a macro's run state."""
        color = MARK_COLORS.get(mark)
        if color is None:
            return image
        try:
            out = image.copy()
            draw = ImageDraw.Draw(out)
            w, h = out.size
            draw.rectangle([0, 0, w - 1, h - 1], outline=color, width=3)
            if mark == RUNNING:
                icon = self._render_icon("loader", color, max(16, w // 3))
                if icon is not None:
                    size = max(10, w // 4)
                    icon = icon.resize((size, size), Image.LANCZOS)
                    out.paste(icon, (w - size - 3, 3), icon)
            return out
        except Exception:
            return image

    # ──── Context Actions ────

    async def _on_context_action(self, event_name, payload):
        """Run the context action an event names (context_actions.py): a
        simulated input, the live mirror switch, or a deck action on the
        deck its payload names (every deck without a serial)."""
        data = payload if isinstance(payload, dict) else {}
        action = action_for(event_name)
        if action == "simulate_input":
            await self._simulate_input(data)
        elif action == "set_live_mirror":
            await self._set_live_mirror(data)
        elif action is not None:
            args = deck_action_args(action, data)
            if args is None:
                return
            for session in self._sessions_for(data.get("serial")):
                await self._run_deck_action(action, session, args)

    async def _run_deck_action(self, action, session, args):
        """One deck action on one deck; a message shows only on a deck with
        a screen."""
        if action == "set_page":
            await self._change_page(session, *args)
        elif action == "set_brightness":
            self._set_deck_brightness(session, *args)
        elif action == "flash_key":
            await self._flash_key(session, *args)
        elif action == "show_message":
            if session.drawable:
                await self._show_message(session, *args)
        elif action == "identify":
            await self._identify_deck(session)

    async def _identify_deck(self, session):
        """Flash every key on a deck white then black three times, so the
        deck can be told apart, then redraw its page. Each key is set through
        the write every key uses, so a Live View shows the flash too."""
        if not session.drawable:
            return

        self.api.log(
            f"Identifying Stream Deck {session.serial} (flashing all buttons)"
        )
        for _ in range(3):
            for color in ("#ffffff", "#000000"):
                self._paint_every_key(session, color)
                await asyncio.sleep(0.3)
        await self._render_all_buttons(session)

    def _paint_every_key(self, session, color):
        """Set every key on a deck to one plain color: its LCD keys, then its
        touch keys."""
        deck = session.deck
        image = self._create_button_image(session, plain(color))
        for k in lcd_key_indexes(deck):
            self._apply_key_image(session, k, image)
        for k in touch_key_indexes(deck):
            self._apply_key_color(session, k, color)

    # ──── Helpers ────

    def _get_button_assignment(self, session, page, key_index):
        """The entry a key runs on a page of this deck (key_entries.py)."""
        return assignment_for(self._deck_config(session), page, key_index)

    @staticmethod
    def _hidapi_error_message() -> str:
        """Return a user-friendly error message for missing HIDAPI library."""
        system = platform_mod.system()
        if system == "Windows":
            return (
                "HIDAPI library not found. It should have been installed automatically. "
                "Check that plugin_repo/.deps/hidapi.dll exists. If not, reinstall "
                "the Stream Deck plugin from the community repository."
            )
        elif system == "Linux":
            return (
                "HIDAPI library not found. Run these commands on the server, "
                "then restart the plugin:\n"
                "  sudo apt-get install -y libhidapi-libusb0\n"
                "  echo 'SUBSYSTEM==\"usb\", ATTRS{idVendor}==\"0fd9\", MODE=\"0666\"' "
                "| sudo tee /etc/udev/rules.d/99-streamdeck.rules\n"
                "  sudo udevadm control --reload-rules && sudo udevadm trigger"
            )
        elif system == "Darwin":
            return (
                "HIDAPI library not found. It should have been installed automatically. "
                "Check that plugin_repo/.deps/libhidapi.dylib exists. If not, reinstall "
                "the Stream Deck plugin from the community repository."
            )
        return "HIDAPI library not found. See the Stream Deck plugin README for install instructions."
