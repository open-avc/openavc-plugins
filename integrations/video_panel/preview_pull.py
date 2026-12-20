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

A connection that never opened is read by the platform first, where it can
(``api.describe_connection_failure``, on OpenAVC releases after 0.42.1): its
sentence for a device it could not reach or one that refused, which carries
what only it knows, such as a 169.254 device the adapter chosen in Reach
devices through has no address to reach. Its other sentences name a
device's settings a stream does not have, so those keep the words here, as
does every failure on an earlier release.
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

# The device card's codes whose sentences fit a tile, and whether each means
# the device was never reached (which a network path can cause).
_PLATFORM_CODES = {"unreachable": True, "connection_refused": False}


class PullFailed(Exception):
    """A preview pull that ended without a picture; ``reason`` says why, and
    ``unreached`` whether the device was never reached at all."""

    def __init__(self, reason, unreached=False):
        super().__init__(reason)
        self.reason = reason
        self.unreached = unreached


def new_client(local_ip):
    """The client for one pull, leaving from ``local_ip`` when one is given.

    httpx ignores a client's own transport settings once it is given a
    transport, so any added to the client go on the transport too; a client
    with a transport also stops reading proxy settings from the environment,
    which is right for a device on the AV network.
    """
    transport = httpx.AsyncHTTPTransport(local_address=local_ip) if local_ip else None
    return httpx.AsyncClient(timeout=httpx.Timeout(CONNECT_TIMEOUT, read=None), transport=transport)


async def open_upstream(client, url, local_ip, api=None):
    """``(response, its raw chunks)`` once the device has answered 200 and
    sent its first picture.

    Raises :class:`PullFailed` with the reason otherwise, having closed
    ``client``. The waits for the status line and the first picture are each
    bounded by ANSWER_TIMEOUT, since the client's read timeout is not.
    ``api`` reads a failed connection as a device card does on releases after
    0.42.1 (``describe_connection_failure``).
    """
    describe = getattr(api, "describe_connection_failure", None)
    try:
        upstream = await asyncio.wait_for(
            client.send(client.build_request("GET", url), stream=True), ANSWER_TIMEOUT
        )
    except asyncio.TimeoutError:
        await client.aclose()
        raise PullFailed(silent_failure(url))
    except httpx.HTTPError as exc:
        await client.aclose()
        raise connect_failure(exc, url, local_ip, describe)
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

    def failed(self, stream_id, name, why, log):
        """``why``: the pull's HTTPException (its reason the detail, the
        PullFailed it came from its cause), or a reason alone."""
        reason, unreached = _reason_of(why)
        if self._reasons.get(stream_id) == reason:
            return
        self._reasons[stream_id] = reason
        line = f"preview '{name}': {reason}"
        if unreached:
            # The plugin's own reasons end bare; the platform's are sentences.
            line += "" if line.endswith(".") else "."
            line += (
                " The OpenAVC server has to be able to reach the device itself; "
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


def _reason_of(why):
    """(the reason, whether the device was never reached) of a failed pull."""
    cause = getattr(why, "__cause__", None)
    if isinstance(cause, PullFailed):
        return cause.reason, cause.unreached
    return getattr(why, "detail", why), False


def endpoint(url):
    """``host:port`` of ``url``, or the host alone on its scheme's own port."""
    parsed = httpx.URL(url)
    host = parsed.host
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{parsed.port}" if parsed.port else host


def connect_failure(exc, url, local_ip=None, describe=None):
    """:class:`PullFailed` for a pull that ended before the device sent a
    status line.

    ``local_ip`` is the address the connection left from when Settings >
    Network > Reach devices through chose one. It is named for a device that
    was never reached, because leaving from the wrong network is a common cause
    of exactly that, and left out of everything else, which proves the device
    was reached. ``describe`` is the platform's reading, asked first.
    """
    said = _platform_reason(exc, url, local_ip, describe)
    if said is not None:
        return said
    where = endpoint(url)
    cause = _cause(exc, (ConnectionRefusedError, ssl.SSLError))
    if isinstance(cause, ConnectionRefusedError):
        return PullFailed(f"connection refused by {where}")
    if isinstance(cause, ssl.SSLCertVerificationError):
        return PullFailed(f"certificate of {where} is not trusted")
    if isinstance(cause, ssl.SSLError):
        return PullFailed(f"secure connection to {where} failed")
    tried = f", tried from {local_ip}" if local_ip else ""
    if isinstance(exc, httpx.ConnectTimeout):
        return PullFailed(f"no answer from {where}{tried}", unreached=True)
    if isinstance(exc, httpx.ConnectError):
        return PullFailed(f"can't reach {where}{tried}", unreached=True)
    return PullFailed(f"no picture from {where}")


def _platform_reason(exc, url, local_ip, describe):
    """The platform's sentence for the pull, when it has one whose words fit
    a tile; else None. A device it could not reach also names the address
    the connection left from, as the plugin's own words do."""
    if describe is None:
        return None
    parsed = httpx.URL(url)
    said = describe(parsed.host, parsed.port, exc)
    code = (said or {}).get("code")
    if code not in _PLATFORM_CODES:
        return None
    reason = said["message"]
    if _PLATFORM_CODES[code] and local_ip:
        reason = f"{reason} Tried from {local_ip}."
    return PullFailed(reason, unreached=_PLATFORM_CODES[code])


def silent_failure(url):
    """The reason for a device that took the connection and sent nothing."""
    return f"{endpoint(url)} accepted the connection and sent nothing"


def status_failure(status, url):
    """The reason for a device that answered with something other than 200."""
    return f"HTTP {status} from {endpoint(url)}"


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
