"""
With one adapter chosen under Settings > Network > Accept connections from,
Present's and Video Panel's media ports for the network listen on that adapter,
and the address they give browsers and guests is that adapter's.

The platform answers `api.listen_address()`: "0.0.0.0" for Any network, the
chosen adapter's address for one adapter, "127.0.0.1" when nothing on the
network can connect. Any network, This computer only (a browser on this
computer reaches the media at its network address) and an OpenAVC without it
leave every adapter, as before. Present's RTSP port is on every address
whatever the choice: its own encoders publish to it at 127.0.0.1.

Run from the openavc-plugins root: pytest tests/test_media_listen_address.py -v
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_PLUGINS_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGINS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGINS_ROOT))

try:
    import yaml

    from integrations.present.present_plugin import PresentPlugin
    from integrations.video_panel.video_panel_plugin import VideoPanelPlugin

    _PLUGINS_IMPORTABLE = True
except Exception:  # fastapi/httpx/yaml not installed in this environment
    _PLUGINS_IMPORTABLE = False

pytestmark = pytest.mark.skipif(
    not _PLUGINS_IMPORTABLE, reason="fastapi/httpx/yaml not available"
)

DETECTED = "192.0.2.10"  # the adapter holding the default route
ADAPTER = "10.20.30.5"   # the adapter Accept connections from names


def _api(answer):
    api = SimpleNamespace(config={}, log=lambda *a, **k: None)
    if answer is not None:
        api.listen_address = lambda: answer
    return api


def _present(answer):
    plugin = PresentPlugin()
    plugin._auth_pass = "a1b2c3d4e5f6"
    plugin._join_address.detect_local_ip = lambda: DETECTED
    plugin.api = _api(answer)
    return plugin


def _video_panel(answer):
    plugin = VideoPanelPlugin()
    plugin._auth_pass = "a1b2c3d4e5f6"
    plugin._detect_local_ip = lambda: DETECTED
    plugin.api = _api(answer)
    return plugin


# (what the platform answers, where the media ports listen, the host given out)
CASES = [
    (None, "", DETECTED),           # an OpenAVC from before listen_address
    ("0.0.0.0", "", DETECTED),      # Any network
    (ADAPTER, ADAPTER, ADAPTER),    # one adapter
    ("127.0.0.1", "", DETECTED),    # This computer only, or the adapter unplugged
]


@pytest.mark.parametrize(("answer", "bound", "given"), CASES)
def test_present_listens_and_sends_guests_where_the_choice_allows(answer, bound, given):
    plugin = _present(answer)
    config = yaml.safe_load(plugin._render_config())
    for key in ("srtAddress", "webrtcLocalUDPAddress"):
        assert config[key].rsplit(":", 1)[0] == bound, key
    assert config["webrtcAdditionalHosts"] == [given]
    assert plugin._join_host() == given


@pytest.mark.parametrize(("answer", "bound", "given"), CASES)
def test_present_keeps_rtsp_on_every_address_for_its_own_encoders(answer, bound, given):
    """The stream-display encoders and the ingest publish to
    rtsp://127.0.0.1:8554, which a port on the adapter's address alone
    would refuse."""
    plugin = _present(answer)
    config = yaml.safe_load(plugin._render_config())
    assert config["rtspAddress"] == ":8554"
    publisher = next(u for u in config["authInternalUsers"] if u["user"] == "any" and u.get("ips"))
    assert "127.0.0.1" in publisher["ips"]


def test_present_keeps_a_join_address_someone_typed():
    plugin = _present(ADAPTER)
    plugin.api.config["join_address"] = "present.example.org"
    assert plugin._join_host() == "present.example.org"


@pytest.mark.parametrize(("answer", "bound", "given"), CASES)
def test_video_panel_listens_and_advertises_where_the_choice_allows(answer, bound, given):
    plugin = _video_panel(answer)
    config = yaml.safe_load(plugin._render_config())
    assert config["webrtcLocalUDPAddress"].rsplit(":", 1)[0] == bound
    assert config["webrtcAdditionalHosts"] == [given]


def test_video_panel_does_not_restart_its_sidecar_for_a_chosen_adapter():
    """The address check compares what the config was written with, so a
    chosen adapter's address never reads as a change."""
    plugin = _video_panel(ADAPTER)
    plugin._render_config()
    plugin._supervisor = SimpleNamespace(running=True)
    assert asyncio.run(plugin._maybe_apply_address_change()) is False
