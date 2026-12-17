'use strict';

// Video Stream panel element — plays one stream over WHEP/WebRTC.
//
// The OpenAVC panel runtime hosts this file in a sandboxed same-origin iframe
// and sends an `openavc:init` message (config + theme + state snapshot +
// ext_token) once the iframe loads, then `openavc:state` messages as plugin
// state changes and `openavc:theme` when the panel's theme does. We never carry the operator's credentials, so when the
// instance has auth configured the panel mints a plugin-scoped token and we
// present it on every /ext/* call via the X-OpenAVC-Plugin-Token header.
//
// This is a focused WHEP client (no third-party lib): create a recvonly
// PeerConnection, POST the SDP offer to the plugin's reverse-proxied WHEP
// route, set the answer, trickle ICE candidates by PATCH, and DELETE on
// teardown. MediaMTX is the upstream; its flow is mirrored from the server's
// own reference reader, plus low-latency tuning and reconnect logic the panel
// needs and the reference lacks.
//
// HOW to play is not ours to decide. WebRTC's media is UDP straight to a LAN
// address, so it reaches a panel in the room and never reaches somebody on the
// far side of the cloud tunnel -- who gets HLS instead, over plain HTTP the
// tunnel already relays. That answer is per viewer, and the stream list is one
// value for everybody, so it cannot live there: we ask /ext/delivery on every
// playback and dispatch on what comes back. hls.js is fetched only if that
// answer is 'hls', so a panel in the room never pays for 385 KB it will not
// use.

(() => {
  const videoEl = document.getElementById('video');
  const imgEl = document.getElementById('mjpeg');
  const labelEl = document.getElementById('label');
  const overlayEl = document.getElementById('status');
  const spinnerEl = document.getElementById('spinner');
  const statusTextEl = document.getElementById('statusText');
  const retryEl = document.getElementById('retry');

  const STATE_PREFIX = 'plugin.video_panel.';
  const LIST_KEY = STATE_PREFIX + 'stream_ids';
  const RECONNECT_BASE_MS = 1000;
  const RECONNECT_CAP_MS = 10000;
  // Said only when a source is unplayable and nobody supplied a sentence. Every
  // driver that uses the status convention supplies one, so this is the floor
  // rather than the norm.
  const NO_STREAM_TEXT = 'This source has no stream right now.';
  const SOURCE_GONE_TEXT = 'This source is no longer available.';
  const NO_SOURCE_TEXT = 'No stream selected';
  const PLAYOUT_DELAY_HINT = 0.1; // seconds; small jitter buffer for LAN latency
  // The peer connection states that end a session.
  const PEER_LOST = ['failed', 'closed', 'disconnected'];

  // The iframe is served at <base>/api/plugins/video_panel/panel/video_stream.html.
  // The plugin's HTTP routes live at the sibling .../ext/. Deriving the base
  // from our own location keeps the WHEP calls correct under any path prefix.
  const EXT_BASE = location.pathname.replace(/\/panel\/[^/]*$/, '/ext');

  let config = {};
  let token; // undefined on an open instance
  // The token value we have already asked the host to replace. An ext token
  // has a TTL and a wall panel outlives it by design, so every /ext/ call
  // starts returning 401 partway through a shift and the tile reconnects
  // forever against a credential that will never work again. Asking the host
  // for a fresh one costs a postMessage; asking repeatedly for the SAME one is
  // a loop, so each token is only ever asked about once.
  let tokenRefreshAsked = '';
  let streamId = '';
  let streamLabel = '';
  // Set from the server's delivery answer at each start, never guessed here.
  let streamMode = '';
  // The kind the stream list last advertised. NOT what we dispatch on -- only a
  // change-detector, so a source that changes format under a stable id still
  // restarts onto the right path.
  let listedKind = '';
  let hlsPlayer = null;
  let hlsLibPromise = null;
  // When the element is bound to a channel it follows the plugin-namespaced
  // selection key instead of its static stream_id, so a macro/script/API can
  // switch the source at runtime. streamListRaw caches the last stream list so
  // a switch can re-resolve the new source's label + render mode.
  let channel = '';
  let selectionKey = ''; // plugin.video_panel.selection.<channel>, '' when unbound
  let streamListRaw = null;
  // Why our source cannot be played, as the stream list last said it -- or null
  // when it can. A source that has lost its stream is not a connection failure
  // and must not be retried like one: the driver has already said what is
  // missing and what to do about it, and a spinner throws that away.
  let blockReason = null;
  // Whether our id has ever appeared in a published list. Until it has, a list
  // that does not mention it is "we haven't been told yet", not "it is gone" --
  // the plugin publishes the configured streams a moment before the discovered
  // ones, so a panel connecting in that gap must not draw a verdict from it.
  let seenRow = false;
  // The plugin's own state key for our stream was deleted. Deliberately NOT
  // folded into blockReason at the point it happens: the same teardown deletes
  // the stream list, and a readList with no list to read clears blockReason.
  // The two nulls arrive in one batch in whichever order a Python set iterates,
  // so the fact has to survive a pass that has nothing to read.
  let stateGone = false;

  let pc = null;
  let resourceUrl = null; // the WHEP session resource (PATCH/DELETE target)
  let offerData = null; // parsed ice-ufrag/pwd + media lines, for trickle frags
  let queuedCandidates = [];
  // The start in progress or playing: a token of its own, which teardown drops.
  // An answer that lands after a switch, a stop or a restart finds a different
  // one and writes nothing.
  let attempt = null;
  let active = false; // we want a live connection (false while paused/stopped)
  let pausedByVisibility = false;
  let reconnectAttempts = 0;
  let reconnectTimer = null;
  // Why the tile last failed, shown beside "Reconnecting…" for as long as it
  // keeps trying. Gone with a picture, a new source or a block, each of which
  // is a newer account than this one.
  let lastReason = '';
  // Why the server's last pull of an MJPEG preview failed, from the latest
  // delivery answer. An <img> reports a failure without a reason, so this is
  // the only way the tile learns that the device never answered.
  let sourceFault = '';

  // ──── Panel host messaging ────

  window.addEventListener('message', (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'openavc:init') onInit(msg);
    else if (msg.type === 'openavc:state') onState(msg.key, msg.value);
    // The panel's theme changed while the tile is open: the colours follow,
    // and the stream plays on.
    else if (msg.type === 'openavc:theme') applyTheme(msg.theme || {});
  });

  // Ask the panel to re-send openavc:init with a freshly minted ext token.
  // The host built 'openavc:request-init' for exactly this and answers it by
  // re-running its own sendInit, so onInit below picks the new token up and
  // restarts playback -- no reload, and nobody has to be standing there.
  //
  // Returns whether anything was asked, so a caller can say so. Silent on an
  // open instance: with no token a 401 is not about this, and asking would
  // hide the real fault behind a refresh loop.
  function requestFreshToken() {
    if (!token || tokenRefreshAsked === token) return false;
    tokenRefreshAsked = token;
    window.parent.postMessage({ type: 'openavc:request-init' }, '*');
    return true;
  }

  function onInit(msg) {
    config = msg.config || {};
    token = msg.ext_token || undefined;
    // A fresh init supersedes any retry already on the clock: it ends by
    // calling start() itself, and a timer left running would start a second
    // session on top of it.
    cancelRetry();
    applyTheme(msg.theme || {});
    applyFit();
    followChannel();

    const snapshot = msg.state || {};
    if (snapshot[LIST_KEY]) streamListRaw = snapshot[LIST_KEY];
    const newId = initialStream(snapshot);
    if (newId !== streamId) switchSource(newId);
    streamMode = readList();
    playOrSayWhy();
  }

  function onState(key, value) {
    if (key === LIST_KEY) {
      onStreamList(value);
    } else if (selectionKey && key === selectionKey) {
      // A macro / script / API changed this channel's selection. An empty value
      // falls back to the element's configured stream_id (or "no stream").
      selectStream(selectedStream(value) || configuredStream());
    } else if (isOwnKey(key) && value === null) {
      onOwnKeyGone();
    }
  }

  // Our stream's state key went away. That is a stream deleted from the
  // project -- and it is EVERY plugin restart too, because stopping a plugin
  // deletes every key it set, and a plugin update, a settings save or a
  // crash-restart all stop it. The two are the same null here, and nothing in
  // the message tells them apart, so this must be a block and not a verdict:
  // no backoff, no spinner, Retry offered, and the tile comes back on its own
  // the moment the list is republished. Reading it as a deletion is what left a
  // whole panel of tiles saying "Stream removed" after an update, with nothing
  // but a page reload to fix it. A stream that really was deleted is not
  // republished, so the block stands and readList says so in its own words.
  function onOwnKeyGone() {
    stateGone = true;
    blockReason = NO_STREAM_TEXT;
    blockPlayback();
  }

  function isOwnKey(key) {
    return Boolean(streamId) && key === STATE_PREFIX + 'streams.' + streamId;
  }

  function applyTheme(theme) {
    const root = document.documentElement;
    for (const [k, v] of Object.entries(theme)) {
      if (v) root.style.setProperty(k, v);
    }
  }

  function applyFit() {
    const cover = config.fit === 'cover';
    videoEl.classList.toggle('fit-cover', cover);
    imgEl.classList.toggle('fit-cover', cover);
  }

  function followChannel() {
    channel = (config.channel || '').trim();
    selectionKey = channel ? STATE_PREFIX + 'selection.' + channel : '';
  }

  // ──── Which source, and what the list says about it ────

  function configuredStream() {
    return (config.stream_id || '').trim();
  }

  // A channel's selection names a source only when it is non-blank text;
  // anything else is '' and the configured stream shows instead.
  function selectedStream(value) {
    return typeof value === 'string' && value.trim() ? value.trim() : '';
  }

  // The source an init shows: its channel's selection in the snapshot, else
  // the configured stream. The configured one is read first, so a stream_id
  // that is not text fails the init whatever the selection says.
  function initialStream(snapshot) {
    const configured = configuredStream();
    return (selectionKey && selectedStream(snapshot[selectionKey])) || configured;
  }

  // Our source's row in the cached list: the entry object, `null` when the list
  // arrived and does not mention us, `undefined` when there is no usable list.
  //
  // Matched on `id` as well as `value`, because a source that cannot be played
  // is published WITHOUT a `value` -- that is how the plugin keeps it out of
  // pickers while still saying it exists. Matching on `value` alone is exactly
  // why a tile whose source went away had nothing to read.
  function listRow() {
    if (!streamListRaw) return undefined;
    let list;
    try {
      list = JSON.parse(streamListRaw);
    } catch {
      return undefined;
    }
    if (!Array.isArray(list)) return undefined;
    return list.find((e) => e && (e.value === streamId || e.id === streamId)) || null;
  }

  // Read the cached list for our source: its label (put on screen), and
  // blockReason from what the list says about it. Returns the kind the list
  // advertises, which is used only to notice that something changed — the
  // delivery route decides how we actually play.
  function readList() {
    let kind = listedKind;
    const row = listRow();
    if (row) {
      seenRow = true;
      if (row.mode) kind = row.mode;
    }
    streamLabel = (row && row.label) || streamId;
    blockReason = listVerdict(row);
    // Survives the verdict above, which has no list to read and so cannot know.
    if (stateGone && !blockReason) blockReason = NO_STREAM_TEXT;
    showLabel();
    return kind;
  }

  // What the list says about playing our source: null when nothing stands in
  // the way, else the sentence that says what does. A list that does not name
  // us is a verdict only once one has.
  function listVerdict(row) {
    if (row) return rowBlockReason(row);
    return row === null && seenRow ? SOURCE_GONE_TEXT : null;
  }

  // No `value` means there is no stream behind the row. A status means the
  // source is offline, half-configured, or switched off. Either way it cannot
  // be drawn, and the row carries the sentence that says why.
  function rowBlockReason(row) {
    if (rowPlayable(row)) return null;
    return (typeof row.detail === 'string' && row.detail.trim()) || NO_STREAM_TEXT;
  }

  function rowPlayable(row) {
    const status = typeof row.status === 'string' ? row.status.trim() : '';
    const hasStream = row.value !== undefined && row.value !== null;
    return hasStream && (status === '' || status === 'ready');
  }

  function showLabel() {
    labelEl.textContent = streamLabel || '';
    labelEl.hidden = !(config.show_label && streamLabel);
  }

  // Stop playing and say why. Not a failure state: no backoff, no retry timer,
  // and `active` goes false so nothing schedules one. The list is republished
  // on every change, so when the missing piece is supplied the tile comes back
  // on its own without anyone touching the panel.
  function blockPlayback() {
    teardown();
    active = false;
    lastReason = '';
    showBlock();
  }

  // The plugin published its stream list.
  function onStreamList(raw) {
    streamListRaw = raw;
    const wasBlocked = blockReason;
    // Cleared HERE rather than in readList, which also runs off the cached
    // list: only a list that has just been published can say the plugin is
    // back, and it is the same plugin that will set our state key again.
    if (stateGone && listRow()) stateGone = false;
    const nextKind = readList();
    const kindChanged = nextKind !== listedKind;
    listedKind = nextKind;
    followList(wasBlocked, kindChanged);
  }

  // What a newly published list means for playback, given what the tile was
  // doing before it: block on a new reason, come back once nothing stands in
  // the way, or restart on a changed kind.
  function followList(wasBlocked, kindChanged) {
    if (blockReason) {
      if (blockReason !== wasBlocked || active) blockPlayback();
    } else if (wasBlocked && streamId) {
      // Whatever was missing has been supplied. Come back by ourselves.
      play();
    } else if (kindChanged && wantsPicture()) {
      // The source changed kind under a stable id (a driver republished it
      // with a different preview format). We'd be playing the wrong way, so
      // restart and let the server say how.
      play();
    }
  }

  // Switch to a different source at runtime (the channel selection changed).
  // Tears down the current playback, re-resolves the new source's label + mode,
  // and starts it — or shows "no stream" when the selection is cleared.
  function selectStream(newId) {
    newId = (newId || '').trim();
    if (newId === streamId) return;
    switchSource(newId);
    listedKind = readList();
    streamMode = '';
    playOrSayWhy();
  }

  // ──── Playing, and saying why not ────

  // From here on the tile shows `id`: the one place streamId changes.
  // Whatever was playing stops, and the facts gathered about the last source
  // (seenRow, stateGone) go with it. What each caller then reads from the list
  // is its own: an init takes the list's kind into streamMode, a channel switch
  // into listedKind.
  function switchSource(id) {
    stop();
    streamId = id;
    seenRow = false;
    stateGone = false;
    lastReason = '';
    sourceFault = '';
  }

  // With the source and its verdict settled: play it, or say why not. Nothing
  // to show leaves `active` as it is, since only a source can make it true.
  function playOrSayWhy() {
    if (!streamId) {
      showOverlay({ spinner: false, text: NO_SOURCE_TEXT });
      return;
    }
    if (blockReason) {
      blockPlayback();
      return;
    }
    play();
  }

  // The tile is meant to be playing, and has a source to play.
  function wantsPicture() {
    return active && Boolean(streamId);
  }

  // Start playing from the first attempt, and from nothing: whatever is up or
  // on its way up ends first, so there is one session at a time. Every path
  // that decides the tile should be playing again comes through here. Behind a
  // hidden page it waits, paused, for the page to be shown.
  function play() {
    teardown();
    if (document.hidden) {
      holdWhileHidden();
      return;
    }
    active = true;
    reconnectAttempts = 0;
    start();
  }

  // The source cannot be played, and the list said why. Retry stays on offer.
  function showBlock() {
    showOverlay({ spinner: false, text: blockReason, retry: true });
  }

  function cancelRetry() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  // ──── Playback dispatch ────

  function deliveryUrl() {
    return EXT_BASE + '/delivery/' + encodeURIComponent(streamId);
  }

  // A request refused for its credential asks the host for a new token. The
  // tile's own requests and hls.js's say so with a 401. An <img> cannot say,
  // so an MJPEG tile learns it from the delivery call that starts each attempt.
  function askIfRefused(status) {
    if (status === 401) requestFreshToken();
  }

  // No teardown (a switch, a stop, a restart, a reconnect) has ended the start
  // `mine` since it began. An answer that lands after one is dropped.
  function current(mine) {
    return attempt === mine;
  }

  function showConnecting() {
    const text = reconnectAttempts > 0 ? 'Reconnecting…' : 'Connecting…';
    showOverlay({ spinner: true, text: lastReason ? text + ' (' + lastReason + ')' : text });
  }

  // Which surface the picture is on: the <video> for WebRTC and HLS, the
  // <img> for MJPEG.
  function showSurface(el) {
    videoEl.hidden = el !== videoEl;
    imgEl.hidden = el !== imgEl;
  }

  function playVideo() {
    videoEl.play().catch(() => { /* autoplay policy; muted should allow it */ });
  }

  // Ask the server how THIS viewer should play THIS stream, then dispatch.
  // Asked on every start, not cached: an entitlement can be revoked mid-session
  // and a reconnect is exactly when we should find out.
  async function start() {
    if (!wantsPicture()) return;
    const mine = {};
    attempt = mine;
    showConnecting();

    let delivery;
    try {
      const res = await fetch(deliveryUrl(), { headers: authHeaders() });
      askIfRefused(res.status);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      delivery = await res.json();
    } catch (err) {
      // We could not even ask. That is a connection problem like any other and
      // takes the normal backoff -- but it names the call, because a delivery
      // fault and a stream fault wear the same spinner, and telling them apart
      // otherwise needs a debugger attached at the moment it happens.
      if (current(mine)) scheduleReconnect('delivery ' + err.message);
      return;
    }
    // The source was switched, or we were stopped, while that was in flight.
    if (current(mine)) playAs(delivery, mine);
  }

  // Play the way the delivery answer says: MJPEG, HLS, a plan that does not
  // include it, or WebRTC for anything else, an answer with no mode included.
  function playAs(delivery, mine) {
    streamMode = delivery && delivery.mode ? delivery.mode : 'webrtc';
    sourceFault = faultIn(delivery);
    if (streamMode === 'blocked') showPlanBlocked(delivery);
    else if (streamMode === 'mjpeg') startMjpeg();
    else if (streamMode === 'hls') startHls(mine);
    else startWhep(mine);
  }

  // The server's reason for its last failed pull of an MJPEG preview, or ''.
  function faultIn(delivery) {
    return (delivery && typeof delivery.fault === 'string' && delivery.fault) || '';
  }

  // Not a failure and not a retry storm: the plan does not include remote
  // video. Say so, stop the spinner, and leave Retry there for the case where
  // it gets bought while the panel is open.
  function showPlanBlocked(delivery) {
    teardown();
    showOverlay({
      spinner: false,
      text: (delivery && delivery.detail) || 'Remote video is not included in this plan.',
      retry: true,
    });
  }

  // ──── MJPEG client (<img> multipart over HTTP) ────

  function mjpegUrl() {
    let url = EXT_BASE + '/mjpeg/' + encodeURIComponent(streamId);
    // An <img> can't set headers, so the plugin token rides the query string;
    // the platform's ext-auth accepts it there.
    if (token) url += '?_plugin_token=' + encodeURIComponent(token);
    return url;
  }

  function startMjpeg() {
    if (!wantsPicture()) return;
    showSurface(imgEl);
    // The server's reason replaces the tile's own "no frame from source" once
    // this tile has failed. Before that it may be from a pull long ago, and
    // the picture may be about to arrive.
    if (lastReason && sourceFault) lastReason = sourceFault;
    showConnecting();
    // Setting src opens the multipart connection; `load` fires on the first
    // frame, `error` if the encoder or the AV LAN is unreachable.
    imgEl.src = mjpegUrl();
  }

  // ──── HLS client (tunnelled viewers) ────

  // Only Safari plays HLS in a bare <video>; Chrome, Edge and the Android
  // WebView need Media Source Extensions driven by a library. hls.js is loaded
  // from our own panel folder rather than a CDN, because the rooms this runs in
  // routinely have no route to the internet.
  //
  // WHICH of those a browser is cannot be asked with canPlayType. Chrome, Edge
  // and Firefox all answer 'maybe' for the HLS MIME types and then cannot play
  // one -- so trusting it sent every desktop browser down the native path,
  // where it fetched playlists and segments, decoded nothing, and left a
  // spinner up forever. Media Source Extensions are the honest test: where they
  // exist, hls.js works, and where they do not the browser is an iPhone or iPad,
  // which plays HLS natively and better. Checked before the library is fetched
  // so a phone never downloads 385 KB to be told it cannot use it.
  function mseAvailable() {
    return typeof window.MediaSource !== 'undefined'
      && typeof window.MediaSource.isTypeSupported === 'function';
  }

  function loadHlsLib() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (hlsLibPromise) return hlsLibPromise;
    hlsLibPromise = new Promise((resolve, reject) => {
      const tag = document.createElement('script');
      tag.src = 'hls.light.min.js';
      tag.onload = () => (window.Hls ? resolve(window.Hls) : reject(new Error('hls.js did not define Hls')));
      tag.onerror = () => reject(new Error('hls.js failed to load'));
      document.head.appendChild(tag);
    });
    // A failed load must not be cached as a permanent no: the next reconnect
    // should be free to try again.
    hlsLibPromise.catch(() => { hlsLibPromise = null; });
    return hlsLibPromise;
  }

  function hlsUrl() {
    let url = EXT_BASE + '/hls/' + encodeURIComponent(streamId) + '/index.m3u8';
    // hls.js sets its own headers, but the segment requests it derives from the
    // playlist inherit only the query string, so the token rides there for both.
    if (token) url += '?_plugin_token=' + encodeURIComponent(token);
    return url;
  }

  async function startHls(mine) {
    showSurface(videoEl);
    try {
      // No Media Source Extensions: an iPhone or iPad, where the native player
      // is both the only option and the better one — lower power, hardware
      // pipeline.
      if (!mseAvailable()) {
        playNativeHls();
        return;
      }
      const Hls = await loadHlsLib();
      if (current(mine)) playThroughHlsJs(Hls);
    } catch (err) {
      if (current(mine)) scheduleReconnect('HLS ' + err.message);
    }
  }

  function playNativeHls() {
    if (videoEl.canPlayType('application/vnd.apple.mpegurl')) {
      videoEl.src = hlsUrl();
      playVideo();
    } else {
      showCannotPlayRemote();
    }
  }

  function playThroughHlsJs(Hls) {
    if (!Hls.isSupported()) {
      showCannotPlayRemote();
      return;
    }
    const player = new Hls({
      lowLatencyMode: true,
      // The tunnel is a relay, not a pipe: it is worth waiting a moment
      // longer for a part than tearing the session down over one late fetch.
      manifestLoadingTimeOut: 20000,
      fragLoadingTimeOut: 20000,
      backBufferLength: 10,
    });
    hlsPlayer = player;
    player.on(Hls.Events.ERROR, (_evt, data) => onHlsError(player, data));
    player.loadSource(hlsUrl());
    player.attachMedia(videoEl);
    playVideo();
  }

  // Only a fatal error from the player still on screen reconnects.
  function onHlsError(player, data) {
    if (hlsPlayer !== player || !isFatal(data)) return;
    // hls.js fetches playlists and segments itself, so its error event is
    // the only place a 401 on those is visible out here.
    if (data.response) askIfRefused(data.response.code);
    if (active) scheduleReconnect('HLS ' + (data.details || data.type || 'fatal error'));
  }

  function isFatal(data) {
    return Boolean(data) && Boolean(data.fatal);
  }

  function showCannotPlayRemote() {
    showOverlay({ spinner: false, text: 'This browser cannot play remote video.', retry: false });
  }

  // ──── WHEP client ────

  // Built from the stream the session is for, which is not always the one on
  // screen by the time its answer lands.
  function whepUrl(id, secret) {
    const url = EXT_BASE + '/whep/' + encodeURIComponent(id);
    return secret ? url + '/' + encodeURIComponent(secret) : url;
  }

  function authHeaders(base) {
    const headers = base || {};
    if (token) headers['X-OpenAVC-Plugin-Token'] = token;
    return headers;
  }

  async function startWhep(mine) {
    showSurface(videoEl);
    showConnecting();

    const wanted = streamId;
    const peer = newWhepPeer();
    try {
      const offer = await peer.createOffer();
      if (!current(mine)) return;
      offerData = parseOffer(offer.sdp);
      await peer.setLocalDescription(offer);
      if (!current(mine)) return;

      const res = await fetch(whepUrl(wanted), {
        method: 'POST',
        body: offer.sdp,
        headers: authHeaders({ 'Content-Type': 'application/sdp' }),
      });
      const session = whepUrl(wanted, sessionFrom(res));
      // Superseded while the offer was out: its session is deleted under the
      // stream it was made for, since teardown never knew it.
      if (!current(mine)) {
        endWhepSession(null, session);
        return;
      }
      resourceUrl = session;

      const answer = await res.text();
      if (!current(mine)) return; // superseded while reading the answer
      await peer.setRemoteDescription({ type: 'answer', sdp: answer });
      flushQueuedCandidates();
    } catch (err) {
      if (current(mine)) scheduleReconnect(err.message);
    }
  }

  // A recvonly peer for one session, which becomes the tile's session at once.
  // MediaMTX's reference client opens a data channel; mirror it so the
  // negotiated session matches what the server expects.
  function newWhepPeer() {
    const peer = new RTCPeerConnection({ iceServers: [] });
    pc = peer;
    resourceUrl = null;
    queuedCandidates = [];

    peer.addTransceiver('video', { direction: 'recvonly' });
    peer.addTransceiver('audio', { direction: 'recvonly' });
    peer.createDataChannel('');

    peer.onicecandidate = onLocalCandidate;
    peer.ontrack = onRemoteTrack;
    peer.onconnectionstatechange = () => onPeerState(peer);
    return peer;
  }

  // The session id from the answer to our offer: a 201 whose Location names
  // it. Anchored to our own ext base by the caller; only the last path segment
  // is taken, so a path prefix on the proxy side can't desync the follow-up
  // PATCH/DELETE.
  function sessionFrom(res) {
    askIfRefused(res.status);
    if (res.status !== 201) throw new Error('WHEP POST returned ' + res.status);
    const location = res.headers.get('location');
    if (!location) throw new Error('WHEP response missing Location header');
    return location.split('?')[0].replace(/\/+$/, '').split('/').pop();
  }

  // Candidates gathered before the session exists wait for it; after, each
  // goes out as it arrives.
  function onLocalCandidate(evt) {
    if (!evt.candidate) return;
    if (!resourceUrl) queuedCandidates.push(evt.candidate);
    else sendCandidates([evt.candidate]);
  }

  function flushQueuedCandidates() {
    if (queuedCandidates.length) {
      sendCandidates(queuedCandidates);
      queuedCandidates = [];
    }
  }

  function onRemoteTrack(evt) {
    if (evt.track.kind === 'video') setPlayoutDelay(evt.receiver);
    const stream = evt.streams && evt.streams[0];
    if (stream && videoEl.srcObject !== stream) {
      videoEl.srcObject = stream;
      playVideo();
    }
  }

  function setPlayoutDelay(receiver) {
    try { receiver.playoutDelayHint = PLAYOUT_DELAY_HINT; } catch { /* unsupported (e.g. Firefox) */ }
  }

  function onPeerState(peer) {
    if (pc !== peer) return; // a newer attempt superseded this one
    const s = peer.connectionState;
    if (s === 'connected') showPicture();
    else if (PEER_LOST.includes(s) && active) scheduleReconnect('connection ' + s);
  }

  async function sendCandidates(candidates) {
    if (!resourceUrl) return;
    try {
      await fetch(resourceUrl, {
        method: 'PATCH',
        body: generateSdpFragment(offerData, candidates),
        headers: authHeaders({
          'Content-Type': 'application/trickle-ice-sdpfrag',
          'If-Match': '*',
        }),
      });
    } catch {
      // Trickle is best-effort; ICE can still complete with the candidates
      // already exchanged in the offer/answer.
    }
  }

  // The tile's own account of why there is no picture. Every failure above
  // funnels through scheduleReconnect, so this is the one place that knows --
  // and the tile is usually the only witness, because by the time anyone comes
  // to look the panel has been reloaded and the console went with it. Posting
  // it puts the reason in plugin state, where it outlives the reload.
  let reportedReason = '';

  function reportFailure(reason) {
    // Only the first of a burst: the backoff re-fires the same fault every few
    // seconds and a state key does not need to hear it twice.
    if (reason === reportedReason) return;
    reportedReason = reason;
    fetch(EXT_BASE + '/report', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ stream_id: streamId, reason: reason }),
    }).catch(() => { /* best effort: reporting a fault must never cause one */ });
  }

  function scheduleReconnect(reason) {
    teardown();
    if (!active || reconnectTimer) return;
    const exp = Math.min(RECONNECT_CAP_MS, RECONNECT_BASE_MS * 2 ** reconnectAttempts);
    // Full jitter in [exp/2, exp] so repeated failures across many panels don't
    // hammer the server in lockstep.
    const delay = exp / 2 + Math.random() * (exp / 2);
    reconnectAttempts += 1;
    if (reason) {
      lastReason = reason;
      reportFailure(reason);
    }
    showOverlay({
      spinner: true,
      text: lastReason ? 'Reconnecting… (' + lastReason + ')' : 'Reconnecting…',
      retry: true,
    });
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      start();
    }, delay);
  }

  function teardown() {
    cancelRetry();
    attempt = null;
    const peer = pc;
    const url = resourceUrl;
    pc = null;
    resourceUrl = null;
    if (videoEl.srcObject) videoEl.srcObject = null;
    stopHls();
    stopMjpeg();
    endWhepSession(peer, url);
  }

  // HLS: destroy() stops the playlist polling and the segment fetches. Left
  // running it keeps pulling video across the tunnel with nothing on screen,
  // which is the one leak that costs money rather than memory. The native-HLS
  // path (Safari) sets src rather than srcObject.
  function stopHls() {
    if (hlsPlayer) {
      const player = hlsPlayer;
      hlsPlayer = null;
      try { player.destroy(); } catch { /* already destroyed */ }
    }
    if (videoEl.getAttribute('src')) {
      videoEl.removeAttribute('src');
      try { videoEl.load(); } catch { /* nothing loaded */ }
    }
  }

  // MJPEG: drop the src to close the multipart connection. removeAttribute
  // (not src = '') so the browser doesn't refetch the iframe's own URL.
  function stopMjpeg() {
    if (imgEl.getAttribute('src')) imgEl.removeAttribute('src');
    imgEl.hidden = true;
  }

  // Close the peer, and delete its session best-effort; the server also cleans
  // up when the peer connection drops, so failure here is harmless.
  function endWhepSession(peer, url) {
    if (peer) {
      try { peer.close(); } catch { /* already closed */ }
    }
    if (url) fetch(url, { method: 'DELETE', headers: authHeaders() }).catch(() => {});
  }

  function stop() {
    active = false;
    teardown();
  }

  // ──── SDP helpers (offer parse + trickle fragment) ────

  function parseOffer(sdp) {
    const out = { iceUfrag: '', icePwd: '', medias: [] };
    for (const line of sdp.split('\r\n')) {
      if (line.startsWith('m=')) out.medias.push(line.slice(2));
      else if (!out.iceUfrag && line.startsWith('a=ice-ufrag:')) out.iceUfrag = line.slice('a=ice-ufrag:'.length);
      else if (!out.icePwd && line.startsWith('a=ice-pwd:')) out.icePwd = line.slice('a=ice-pwd:'.length);
    }
    return out;
  }

  function generateSdpFragment(od, candidates) {
    const byMedia = {};
    for (const candidate of candidates) {
      const mid = candidate.sdpMLineIndex;
      (byMedia[mid] = byMedia[mid] || []).push(candidate);
    }
    let frag = 'a=ice-ufrag:' + od.iceUfrag + '\r\n' + 'a=ice-pwd:' + od.icePwd + '\r\n';
    let mid = 0;
    for (const media of od.medias) {
      if (byMedia[mid]) {
        frag += 'm=' + media + '\r\n' + 'a=mid:' + mid + '\r\n';
        for (const candidate of byMedia[mid]) frag += 'a=' + candidate.candidate + '\r\n';
      }
      mid += 1;
    }
    return frag;
  }

  // ──── Overlay UI ────

  function showOverlay({ spinner = false, text = '', retry = false } = {}) {
    overlayEl.hidden = false;
    spinnerEl.hidden = !spinner;
    statusTextEl.textContent = text;
    retryEl.hidden = !retry;
  }

  // A picture is on screen: the backoff starts over and the overlay goes. A
  // picture is the only proof the last fault ended, so the next one is worth
  // posting again even if it reads identically.
  function showPicture() {
    reconnectAttempts = 0;
    overlayEl.hidden = true;
    reportedReason = '';
    lastReason = '';
    sourceFault = '';
  }

  // A surface's events are ours only while the tile plays in its mode.
  function playingAs(mode) {
    return streamMode === mode && active;
  }

  retryEl.addEventListener('click', () => {
    if (!streamId) return;
    cancelRetry();
    // Re-read the list first. A source that is still missing its stream should
    // say so again rather than spin, so the button never becomes a lie.
    readList();
    if (blockReason) {
      showBlock();
      return;
    }
    pausedByVisibility = false;
    play();
  });

  // MJPEG playback feedback: the first frame clears the overlay; a load error
  // (encoder offline / no route to the AV LAN) drives the same reconnect path
  // as WebRTC. The src-present guard ignores the error a teardown clear emits.
  imgEl.addEventListener('load', () => {
    if (playingAs('mjpeg')) showPicture();
  });
  imgEl.addEventListener('error', () => {
    if (playingAs('mjpeg') && imgEl.getAttribute('src')) {
      // An <img> reports no status, so an expired token and an unplugged
      // encoder arrive here as the same event, and no token is asked for here.
      // The delivery call that starts the next attempt carries the same token
      // in a header and does see a 401 (askIfRefused). The host mints a new
      // token on every ask, so asking here restarted a dead camera's tile from
      // nothing at each failure and its backoff never ran.
      scheduleReconnect(sourceFault || 'no frame from source');
    }
  });

  // HLS playback feedback. WebRTC clears its overlay off the peer connection
  // state and MJPEG off the first frame; HLS has neither, so the <video>
  // element's own events are the signal. `playing` rather than `loadeddata`:
  // through the tunnel the first segment can arrive well before it decodes,
  // and clearing the overlay early shows a black rectangle.
  videoEl.addEventListener('playing', () => {
    if (playingAs('hls')) showPicture();
  });
  videoEl.addEventListener('error', () => {
    // Only the native-HLS path reports here; hls.js swallows media errors and
    // reports them on its own ERROR event, handled at the player.
    if (playingAs('hls') && videoEl.getAttribute('src')) {
      scheduleReconnect('HLS media error' + (videoEl.error ? ' ' + videoEl.error.code : ''));
    }
  });

  // ──── Visibility: free the decoder when hidden, resume when shown ────

  function pauseWhileHidden() {
    if (!active) return;
    stop();
    holdWhileHidden();
  }

  // Not playing until the page is shown again, which plays (resumeWhenShown).
  function holdWhileHidden() {
    pausedByVisibility = true;
    showOverlay({ spinner: false, text: 'Paused' });
  }

  // Shown again after pauseWhileHidden: play again, unless the source was
  // blocked meanwhile or the tile is set not to reconnect by itself, in which
  // case Retry does it.
  function resumeWhenShown() {
    pausedByVisibility = false;
    if (blockReason) showBlock();
    else if (config.reconnect_on_idle !== false) play();
    else showOverlay({ spinner: false, text: 'Paused', retry: true });
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) pauseWhileHidden();
    else if (pausedByVisibility && streamId) resumeWhenShown();
  });

  window.addEventListener('pagehide', stop);
})();
