"""Why a preview this plugin pulls itself did not play, in the few words a
tile has room for.

An MJPEG preview is pulled by the plugin straight from the device and handed
to an ``<img>`` on the panel, which learns only that the picture failed,
never why. So the reason is worked out here, from how the connection ended,
and goes back three ways: in the 502 (which the ``<img>`` cannot read), on
the next delivery answer (which the tile does read), and in the log, once
each time it changes.

Only the device's address is shown, host and port, never the URL: a URL can
hold a login or a token, and whatever reaches a panel can be read by anyone
standing at it.
"""

import ssl

import httpx

# The two reasons that say the device was never reached, which a network path
# can cause; `unreached` recognises them by these words.
_NO_ANSWER = "no answer from"
_CANT_REACH = "can't reach"


def endpoint(url):
    """``host:port`` of ``url``, or the host alone on its scheme's own port."""
    parsed = httpx.URL(url)
    host = parsed.host
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{parsed.port}" if parsed.port else host


def connect_failure(exc, url, local_ip=None):
    """The reason for a pull that ended before the device sent a status line.

    ``local_ip`` is the address the connection left from when Settings >
    Network > Reach devices through chose one. It is named for a device that
    was never reached, because leaving from the wrong network is a common cause
    of exactly that, and left out of everything else, which proves the device
    was reached.
    """
    where = endpoint(url)
    cause = _cause(exc, (ConnectionRefusedError, ssl.SSLError))
    if isinstance(cause, ConnectionRefusedError):
        return f"connection refused by {where}"
    if isinstance(cause, ssl.SSLCertVerificationError):
        return f"certificate of {where} is not trusted"
    if isinstance(cause, ssl.SSLError):
        return f"secure connection to {where} failed"
    tried = f", tried from {local_ip}" if local_ip else ""
    if isinstance(exc, httpx.ConnectTimeout):
        return f"{_NO_ANSWER} {where}{tried}"
    if isinstance(exc, httpx.ConnectError):
        return f"{_CANT_REACH} {where}{tried}"
    return f"no picture from {where}"


def silent_failure(url):
    """The reason for a device that took the connection and sent nothing."""
    return f"{endpoint(url)} accepted the connection and sent nothing"


def status_failure(status, url):
    """The reason for a device that answered with something other than 200."""
    return f"HTTP {status} from {endpoint(url)}"


def unreached(reason):
    """Whether ``reason`` says the device was never reached at all."""
    return reason.startswith((_NO_ANSWER, _CANT_REACH))


def _cause(exc, kinds):
    # httpx raises a refusal or a TLS failure as a ConnectError whose own text
    # is only "All connection attempts failed" or the TLS library's; the cause
    # is further down the chain, reached through __cause__ or __context__
    # depending on the layer.
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, kinds):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None
