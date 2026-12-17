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

import asyncio
import ssl

import httpx

# A pull's connect timeout, and the longest it waits for the device's status
# line (connecting included) and then for its first picture. Its read timeout
# is unbounded, because a preview is one endless body, so without the second a
# device that takes the connection, or answers, and sends nothing would hold a
# tile at "Connecting..." for good. The second is the longer so a device that
# never answers ends at the first and is still worded as no answer.
CONNECT_TIMEOUT = 10.0
ANSWER_TIMEOUT = 15.0

# The two reasons that say the device was never reached, which a network path
# can cause; `unreached` recognises them by these words.
_NO_ANSWER = "no answer from"
_CANT_REACH = "can't reach"


class PullFailed(Exception):
    """A preview pull that ended without a picture; ``reason`` says why."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def new_client(local_ip):
    """The client for one pull, leaving from ``local_ip`` when one is given.

    httpx ignores a client's own transport settings once it is given a
    transport, so any added to the client go on the transport too; a client
    with a transport also stops reading proxy settings from the environment,
    which is right for a device on the AV network.
    """
    transport = httpx.AsyncHTTPTransport(local_address=local_ip) if local_ip else None
    return httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_TIMEOUT, read=None), transport=transport)


async def open_upstream(client, url, local_ip):
    """``(response, its raw chunks)`` once the device has answered 200 and
    sent its first picture.

    Raises :class:`PullFailed` with the reason otherwise, having closed
    ``client``. The waits for the status line and the first picture are each
    bounded by ANSWER_TIMEOUT, since the client's read timeout is not.
    """
    try:
        upstream = await asyncio.wait_for(
            client.send(client.build_request("GET", url), stream=True), ANSWER_TIMEOUT
        )
    except asyncio.TimeoutError:
        await client.aclose()
        raise PullFailed(silent_failure(url))
    except httpx.HTTPError as exc:
        await client.aclose()
        raise PullFailed(connect_failure(exc, url, local_ip))
    if upstream.status_code != 200:
        await upstream.aclose()
        await client.aclose()
        raise PullFailed(status_failure(upstream.status_code, url))
    first, rest = await first_picture(client, upstream, url)
    return upstream, _replay(first, rest)


async def _replay(first, rest):
    yield first
    async for chunk in rest:
        yield chunk


async def first_picture(client, upstream, url):
    """``(first chunk, the rest)`` of an upstream that answered 200.

    The first chunk must come within ANSWER_TIMEOUT. A panel's ``<img>`` sees
    neither a picture nor an error while a body stays open, so a device whose
    web server answers in front of a video pipeline that sends nothing is given
    up on here, before the tile is answered: :class:`PullFailed`, with
    ``upstream`` and ``client`` closed.
    """
    chunks = upstream.aiter_raw()
    try:
        first = await asyncio.wait_for(chunks.__anext__(), ANSWER_TIMEOUT)
    except (asyncio.TimeoutError, StopAsyncIteration):
        await upstream.aclose()
        await client.aclose()
        raise PullFailed(f"{endpoint(url)} sent no picture")
    return first, chunks


class PreviewFaults:
    """Why each MJPEG preview's last pull failed, stream id -> reason, gone
    once a pull is answered; each change is logged once, not every retry."""

    def __init__(self):
        self._reasons = {}

    def failed(self, stream_id, name, reason, log):
        if self._reasons.get(stream_id) == reason:
            return
        self._reasons[stream_id] = reason
        line = f"preview '{name}': {reason}"
        if unreached(reason):
            line += (
                ". The OpenAVC server has to be able to reach the device itself; "
                "the panel never connects to it directly."
            )
        log(line, "warning")

    def answered(self, stream_id, name, log):
        if self._reasons.pop(stream_id, None) is not None:
            log(f"preview '{name}' is sending a picture again")

    def annotate(self, answer):
        """``answer`` (a delivery answer) with its stream's reason added as
        ``fault``, when it is an MJPEG answer and a reason is held."""
        fault = self._reasons.get(answer["stream_id"]) if answer["mode"] == "mjpeg" else None
        if fault:
            answer["fault"] = fault
        return answer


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
