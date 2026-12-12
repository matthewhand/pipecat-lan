const test = require.main === module ? require("node:test") : () => {};
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("clients/local/voice.js", "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve, reject;
  const promise = new Promise((callback, rejectCallback) => { resolve = callback; reject = rejectCallback; });
  return {promise, resolve, reject};
}

function microphone() {
  const track = {kind: "audio", stopped: false, stop() { this.stopped = true; }};
  return {track, getTracks: () => [track], getAudioTracks: () => [track]};
}

function browser(grant, options = {}) {
  const window = new EventTarget();
  window.location = {href: options.href || "https://voice.invalid/local/"};
  const elements = new Map(["#connect", "#reply", "#play", "#status", "#record-option", "#record-transcript", "#turn-notice", "#playback-notice"].map(name => [name, new EventTarget()]));
  const document = {querySelector: selector => elements.get(selector), activeElement: null};
  for (const el of elements.values()) el.focus = () => { document.activeElement = el; };
  elements.get("#status").dataset = {state: "idle"};
  elements.get("#record-option").hidden = true;
  const audio = elements.get("#reply");
  audio.pause = () => {};
  audio.play = async () => {
    if (options.blockPlayback) throw Error("Blocked");
    if (options.holdPlayback) {
      const hold = deferred();
      options.holdPlayback.push(hold);
      await hold.promise;
    }
  };
  const recordOption = elements.get("#record-transcript");
  recordOption.disabled = false;
  recordOption.checked = false;
  elements.get("#play").hidden = true;
  let peer, nextTimer = 1;
  const deadlines = new Map();
  const offers = [], sent = [], constraints = [];
  class MockPeer extends EventTarget {
    constructor() {
      super();
      peer = this;
      this.iceGatheringState = options.ice || "complete";
    }
    createDataChannel() {
      this.channel = {
        readyState: "open", send: msg => sent.push(msg),
        close() { this.readyState = "closed"; },
      };
      return this.channel;
    }
    addTrack() {}
    createOffer() { return Promise.resolve({type: "offer", sdp: "fixture-offer"}); }
    setLocalDescription(offer) { this.localDescription = offer; }
    setRemoteDescription(answer) { this.answer = answer; }
    close() { this.closed = true; }
  }
  window.RTCPeerConnection = MockPeer;
  vm.runInNewContext(source, {
    window, document,
    navigator: {mediaDevices: {getUserMedia: constraint => { constraints.push(constraint); return grant(); }}},
    RTCPeerConnection: MockPeer, AbortController, URL,
    MediaStream: class {constructor(tracks) { this.tracks = tracks; }},
    crypto: {randomUUID: () => "session-id"},
    setTimeout: callback => {
      const id = nextTimer++;
      deadlines.set(id, callback);
      return id;
    },
    clearTimeout: id => deadlines.delete(id),
    setInterval: () => 1, clearInterval: () => {},
    fetch: async (url, init) => {
      if (String(url).endsWith("recordings-config")) {
        if (options.configFailure) throw Error("Config unavailable");
        if (options.configPending) return options.configPending.promise;
        return {ok: true, json: async () => ({enabled: options.recordingsEnabled === true})};
      }
      const status = options.offerStatuses?.[offers.length] ?? 200;
      offers.push({url, init});
      if (status !== 200) return {ok: false, status};
      return {ok: true, json: async () => options.offerAnswer ?? {type: "answer", sdp: "fixture-answer"}};
    },
  });
  return {window, document, elements, offers, sent, constraints, get peer() {return peer;},
    click: selector => elements.get(selector).dispatchEvent(new Event("click")),
    pendingDeadlines: () => deadlines.size,
    timeout: () => {
      assert.equal(deadlines.size, 1);
      const [id, callback] = deadlines.entries().next().value;
      deadlines.delete(id);
      callback();
    },
    state: () => elements.get("#status").dataset.state,
    status: () => elements.get("#status").textContent};
}

test("late microphone permission is released without disturbing a subsequent session", async () => {
  const old = deferred(), first = microphone(), second = microphone();
  let attempts = 0;
  const ui = browser(() => ++attempts === 1 ? old.promise : Promise.resolve(second));
  ui.window.dispatchEvent(new Event("pagehide"));
  assert.equal(attempts, 0);
  assert.equal(ui.pendingDeadlines(), 0);
  ui.click("#connect");
  assert.equal(ui.pendingDeadlines(), 1);
  ui.click("#connect");
  assert.equal(ui.pendingDeadlines(), 0);
  ui.click("#connect");
  assert.equal(ui.pendingDeadlines(), 1);
  await settle();
  old.resolve(first);
  await settle();
  assert.equal(first.track.stopped, true);
  assert.equal(second.track.stopped, false);
  assert.equal(ui.offers.length, 1);
  assert.equal(ui.offers[0].url, "/api/offer");
  assert.equal(ui.offers[0].init.mode, "same-origin");
  assert.deepEqual(JSON.parse(ui.offers[0].init.body), {type: "offer", sdp: "fixture-offer"});
  assert.ok(ui.constraints.every(c => c.audio && !c.video));
  ui.window.dispatchEvent(new Event("pagehide"));
  assert.equal(second.track.stopped, true);
  assert.equal(ui.pendingDeadlines(), 0);
  assert.equal(ui.peer.closed, true);
});

test("microphone permission denial sends no offer and allows a clean retry", async () => {
  const mic = microphone();
  let attempts = 0;
  const ui = browser(async () => {
    if (++attempts === 1) throw new DOMException("Permission denied", "NotAllowedError");
    return mic;
  });
  const connect = ui.elements.get("#connect");
  ui.click("#connect");
  await settle();
  assert.match(ui.status(), /^Microphone access was denied\./);
  assert.equal(ui.state(), "error");
  assert.equal(connect.textContent, "Connect");
  assert.equal(ui.offers.length, 0);
  assert.equal(ui.peer, undefined);
  assert.equal(ui.pendingDeadlines(), 0);

  ui.click("#connect");
  await settle();
  assert.equal(attempts, 2);
  assert.equal(ui.offers.length, 1);
  const {url, init} = ui.offers[0];
  assert.equal(url, "/api/offer");
  assert.equal(init.method, "POST");
  ui.peer.channel.onopen();
  const {label, id, type} = JSON.parse(ui.sent[0]);
  assert.equal(type, "client-ready");
  ui.peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label, id})});
  assert.equal(ui.status(), "Ready to talk");
  assert.equal(mic.track.stopped, false);

  ui.click("#connect");
  assert.equal(ui.status(), "Disconnected");
  assert.equal(connect.textContent, "Connect");
  assert.equal(mic.track.stopped, true);
  assert.equal(ui.peer.closed, true);
  assert.equal(ui.peer.channel.readyState, "closed");
  assert.equal(init.signal.aborted, true);
  assert.equal(ui.pendingDeadlines(), 0);
});

test("missing microphone shows how to recover without sending an offer", async () => {
  const ui = browser(async () => { throw new DOMException("Device not found", "NotFoundError"); });
  ui.click("#connect");
  assert.equal(ui.pendingDeadlines(), 1);
  await settle();

  assert.equal(ui.status(), "No microphone found. Attach one and connect again.");
  assert.equal(ui.elements.get("#connect").textContent, "Connect");
  assert.equal(ui.pendingDeadlines(), 0);
  assert.equal(ui.peer, undefined);
  assert.equal(ui.offers.length, 0);
});

test("rejected WebRTC offer cleans up and allows a fresh connection", async () => {
  const first = microphone(), second = microphone();
  const inputs = [first, second];
  const ui = browser(async () => inputs.shift(), {offerStatuses: [503, 200]});
  const connect = ui.elements.get("#connect");

  ui.click("#connect");
  await settle();
  assert.equal(ui.offers.length, 1);
  const rejected = ui.offers[0];
  assert.equal(rejected.url, "/api/offer");
  assert.equal(rejected.init.method, "POST");
  assert.equal(ui.status(), "The server declined the connection (HTTP 503).");
  assert.equal(connect.textContent, "Connect");
  const rejectedPeer = ui.peer;
  assert.equal(rejectedPeer.answer, undefined);
  assert.equal(rejectedPeer.closed, true);
  assert.equal(rejectedPeer.channel.readyState, "closed");
  assert.equal(first.track.stopped, true);
  assert.equal(rejected.init.signal.aborted, true);
  assert.equal(ui.pendingDeadlines(), 0);

  ui.click("#connect");
  await settle();
  assert.equal(ui.offers.length, 2);
  assert.equal(ui.offers[1].url, "/api/offer");
  assert.notEqual(ui.peer, rejectedPeer);
  assert.equal(ui.peer.answer.type, "answer");
  assert.equal(second.track.stopped, false);
  assert.equal(connect.textContent, "Disconnect");
  ui.peer.channel.onopen();
  const {label, id, type} = JSON.parse(ui.sent[0]);
  assert.equal(type, "client-ready");
  ui.peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label, id})});
  assert.equal(ui.status(), "Ready to talk");

  ui.click("#connect");
  assert.equal(second.track.stopped, true);
  assert.equal(ui.peer.closed, true);
  assert.equal(ui.pendingDeadlines(), 0);
});

for (const [label, offerAnswer] of [
  ["wrong type", {type: "offer", sdp: "fixture-answer"}],
  ["missing SDP", {type: "answer"}],
]) {
  test(`malformed WebRTC answer (${label}) is rejected and cleaned up`, async () => {
    const mic = microphone(), ui = browser(async () => mic, {offerAnswer});
    ui.click("#connect");
    await settle();

    assert.equal(ui.offers.length, 1);
    assert.equal(ui.status(), "The server returned an invalid session description.");
    assert.equal(ui.elements.get("#connect").textContent, "Connect");
    assert.equal(ui.peer.answer, undefined);
    assert.equal(ui.peer.closed, true);
    assert.equal(ui.peer.channel.readyState, "closed");
    assert.equal(mic.track.stopped, true);
    assert.equal(ui.offers[0].init.signal.aborted, true);
    assert.equal(ui.pendingDeadlines(), 0);
  });
}

test("ICE timeout releases the microphone and prevents a late offer", async () => {
  const mic = microphone(), ui = browser(async () => mic, {ice: "gathering"});
  ui.click("#connect");
  await settle();
  ui.timeout();
  ui.peer.iceGatheringState = "complete";
  ui.peer.dispatchEvent(new Event("icegatheringstatechange"));
  await settle();
  assert.equal(ui.offers.length, 0);
  assert.equal(ui.peer.closed, true);
  assert.equal(mic.track.stopped, true);
  assert.match(ui.status(), /timed out/);
});

test("connected peer times out without a matching bot-ready acknowledgement", async () => {
  const mic = microphone(), ui = browser(async () => mic);
  ui.click("#connect");
  await settle();

  assert.equal(ui.offers.length, 1);
  const {init} = ui.offers[0];
  const peer = ui.peer;
  assert.equal(peer.answer.type, "answer");
  peer.connectionState = "connected";
  peer.onconnectionstatechange();
  peer.channel.onopen();
  const {type, label, id} = JSON.parse(ui.sent[0]);
  assert.equal(type, "client-ready");
  peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label, id: `${id}-stale`})});
  assert.equal(ui.status(), "Peer connected. Waiting for the assistant…");
  assert.equal(ui.pendingDeadlines(), 1);
  assert.equal(init.signal.aborted, false);

  ui.timeout();
  assert.equal(ui.status(), "Connection timed out. Connect to try again.");
  assert.equal(ui.elements.get("#connect").textContent, "Connect");
  assert.equal(peer.closed, true);
  assert.equal(peer.channel.readyState, "closed");
  assert.equal(mic.track.stopped, true);
  assert.equal(init.signal.aborted, true);
  assert.equal(ui.pendingDeadlines(), 0);
});

test("signalling stays under the served root or proxy prefix", async () => {
  for (const [href, expected] of [
    ["https://voice.invalid/local/", "/api/offer"],
    ["https://voice.invalid/ming/local/", "/ming/api/offer"],
    ["https://voice.invalid/ming/local/?mode=voice", "/ming/api/offer"],
  ]) {
    const mic = microphone(), ui = browser(async () => mic, {href});
    ui.click("#connect");
    await settle();
    assert.equal(ui.offers.length, 1);
    assert.equal(ui.offers[0].url, expected);
    assert.equal(ui.offers[0].init.mode, "same-origin");
    ui.window.dispatchEvent(new Event("pagehide"));
    assert.equal(mic.track.stopped, true);
  }
});

async function firstRun(disconnect) {
  const mic = microphone(), options = {blockPlayback: true};
  const permission = deferred();
  const ui = browser(() => permission.promise, options);
  const statuses = [];
  assert.equal(ui.state(), "idle");
  ui.click("#connect");
  assert.equal(ui.state(), "connecting");
  statuses.push(ui.status());
  permission.resolve(mic);
  await settle();
  statuses.push(ui.status());
  assert.equal(ui.offers.length, 1);
  const {url, init} = ui.offers[0];
  assert.equal(url, "/api/offer");
  assert.equal(init.method, "POST");
  assert.equal(init.mode, "same-origin");
  ui.peer.connectionState = "connected";
  ui.peer.onconnectionstatechange();
  assert.match(ui.status(), /Waiting for the assistant/);
  ui.peer.channel.onopen();
  const hello = JSON.parse(ui.sent[0]);
  assert.equal(hello.type, "client-ready");
  assert.equal(hello.data.version, "2.2.0");
  const ack = id => ui.peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label: hello.label, id})});
  ack("old");
  assert.equal(ui.state(), "connecting");
  assert.match(ui.status(), /Waiting for the assistant/);
  ack(hello.id);
  assert.equal(ui.state(), "ready");
  statuses.push(ui.status());
  assert.deepEqual(statuses, ["Waiting for microphone permission…", "Connecting…", "Ready to talk"]);
  assert.equal(ui.pendingDeadlines(), 0);
  const received = {kind: "audio"};
  ui.peer.ontrack({track: received});
  await settle();
  assert.equal(ui.elements.get("#reply").srcObject.tracks[0], received);
  assert.equal(ui.elements.get("#play").hidden, false);
  options.blockPlayback = false;
  ui.elements.get("#play").focus();
  ui.click("#play");
  await settle();
  assert.equal(ui.elements.get("#play").hidden, true);
  assert.equal(ui.document.activeElement, ui.elements.get("#connect"));
  disconnect(ui, mic.track);
  const teardown = {
    microphone_stopped: mic.track.stopped,
    peer_closed: ui.peer.closed,
    control_channel_closed: ui.peer.channel.readyState === "closed",
    reply_cleared: ui.elements.get("#reply").srcObject === null,
    offer_signal_aborted: init.signal.aborted,
    connect_reset: ui.elements.get("#connect").textContent === "Connect",
  };
  for (const [check, result] of Object.entries(teardown)) assert.equal(result, true, check);
  return {
    statuses,
    offer: {method: init.method, path: url},
    rtvi: {client: hello.type, server: "bot-ready", matching_id_required: true},
    remote_audio_track_attached: true,
    autoplay_recovered_via: "#play",
    teardown,
  };
}

async function firstRunReceipt() {
  return {
    evidence: "synthetic_fake_microphone",
    harness: "Node VM with mocked DOM, microphone, peer, and fetch; no Chromium, sockets, or media packets",
    disconnect: await firstRun(ui => {
      ui.click("#connect");
      assert.equal(ui.state(), "idle");
    }),
    pagehide: await firstRun(ui => {
      ui.window.dispatchEvent(new Event("pagehide"));
      assert.equal(ui.state(), "idle");
    }),
  };
}

module.exports = {firstRunReceipt};

test("matching RTVI acknowledgement, remote audio and autoplay recovery", async () => {
  await firstRunReceipt();
  await firstRun(ui => ui.peer.channel.onerror());
});

test("microphone ending after ready shows disconnection and tears down the session", async () => {
  await firstRun((ui, track) => {
    assert.equal(ui.status(), "Ready to talk");
    assert.equal(track.stopped, false);
    track.onended();
    assert.equal(ui.status(), "Microphone disconnected.");
    assert.equal(ui.pendingDeadlines(), 0);
  });
});

test("peer failure after ready shows connection loss and tears down the session", async () => {
  await firstRun(ui => {
    assert.equal(ui.status(), "Ready to talk");
    assert.equal(ui.peer.connectionState, "connected");
    ui.peer.connectionState = "failed";
    ui.peer.onconnectionstatechange();
    assert.equal(ui.state(), "error");
    assert.equal(ui.status(), "Connection lost. Connect to try again.");
  });
});

test("fatal assistant error after ready shows retry guidance and tears down the session", async () => {
  await firstRun(ui => {
    assert.equal(ui.status(), "Ready to talk");
    const {label} = JSON.parse(ui.sent[0]);
    ui.peer.channel.onmessage({data: JSON.stringify({label, type: "error", data: {fatal: true}})});
    assert.equal(ui.status(), "The assistant could not continue. Connect to try again.");
  });
});

test("nonfatal assistant error leaves the ready session active until disconnect", async () => {
  await firstRun((ui, track) => {
    const {label} = JSON.parse(ui.sent[0]);
    const reply = ui.elements.get("#reply");
    const stream = reply.srcObject;
    ui.peer.channel.onmessage({data: JSON.stringify({label, type: "error", data: {fatal: false}})});

    assert.equal(ui.status(), "Ready to talk");
    assert.equal(ui.elements.get("#connect").textContent, "Disconnect");
    assert.equal(track.stopped, false);
    assert.notEqual(ui.peer.closed, true);
    assert.equal(ui.peer.connectionState, "connected");
    assert.equal(ui.peer.channel.readyState, "open");
    assert.equal(reply.srcObject, stream);
    assert.equal(ui.state(), "ready");
    const notice = ui.elements.get("#turn-notice");
    assert.match(notice.textContent, /try again/i);
    ui.peer.channel.onmessage({data: JSON.stringify({label, type: "bot-started-speaking"})});
    assert.equal(notice.textContent, "");
    assert.equal(ui.offers[0].init.signal.aborted, false);

    ui.click("#connect");
    assert.equal(ui.status(), "Disconnected");
  });
});

test("stale autoplay rejection after teardown keeps the play control hidden and reply cleared", async () => {
  const mic = microphone(), holds = [];
  const ui = browser(() => Promise.resolve(mic), {holdPlayback: holds});
  ui.click("#connect");
  await settle();
  ui.peer.connectionState = "connected";
  ui.peer.onconnectionstatechange();
  ui.peer.channel.onopen();
  const hello = JSON.parse(ui.sent[0]);
  ui.peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label: hello.label, id: hello.id})});
  ui.peer.ontrack({track: {kind: "audio"}});
  await settle();
  assert.equal(holds.length, 1);
  assert.equal(ui.status(), "Ready to talk");
  assert.equal(ui.elements.get("#play").hidden, true);

  ui.click("#connect");
  assert.equal(ui.status(), "Disconnected");
  assert.equal(mic.track.stopped, true);
  assert.equal(ui.peer.closed, true);
  assert.equal(ui.peer.channel.readyState, "closed");
  assert.equal(ui.elements.get("#reply").srcObject, null);
  assert.equal(ui.elements.get("#play").hidden, true);

  holds[0].reject(Error("Stale autoplay rejection after teardown"));
  await settle();
  assert.equal(ui.elements.get("#play").hidden, true);
  assert.equal(ui.elements.get("#reply").srcObject, null);
  assert.equal(ui.status(), "Disconnected");
  assert.equal(ui.pendingDeadlines(), 0);
});

test("opt-in recording option appears only when recordings are enabled and joins the offer", async () => {
  const mic = microphone();
  const enabled = browser(() => Promise.resolve(mic), {recordingsEnabled: true});
  await settle();
  assert.equal(enabled.elements.get("#record-option").hidden, false);
  enabled.elements.get("#record-transcript").checked = true;
  enabled.click("#connect");
  await settle();
  await settle();
  assert.equal(enabled.offers.length, 1);
  assert.deepEqual(JSON.parse(enabled.offers[0].init.body).request_data, {record_transcript: true});
  enabled.click("#connect");
  assert.equal(enabled.elements.get("#record-transcript").checked, false);

  const plain = browser(() => Promise.resolve(microphone()));
  await settle();
  assert.equal(plain.elements.get("#record-option").hidden, true);
  plain.click("#connect");
  await settle();
  await settle();
  assert.equal(plain.offers.length, 1);
  assert.deepEqual(JSON.parse(plain.offers[0].init.body), {type: "offer", sdp: "fixture-offer"});
  plain.click("#connect");
});

test("restoring an idle page clears the previous microphone recording choice", async () => {
  const ui = browser(async () => microphone(), {recordingsEnabled: true});
  await settle();
  const box = ui.elements.get("#record-transcript");
  box.checked = true;
  ui.window.dispatchEvent(new Event("pagehide"));
  assert.equal(box.checked, false);
  box.checked = true; // Browser form restoration on back/forward navigation.
  ui.window.dispatchEvent(new Event("pageshow"));
  assert.equal(box.checked, false);
  ui.click("#connect");
  await settle();
  assert.equal(JSON.parse(ui.offers[0].init.body).request_data, undefined);
  ui.click("#connect");
});

test("hidden or late recording configuration cannot opt a connection in", async () => {
  for (const options of [{}, {configFailure: true}, {configPending: deferred()}]) {
    const grant = deferred();
    const ui = browser(() => grant.promise, options);
    await settle();
    const box = ui.elements.get("#record-transcript");
    box.checked = true;
    ui.click("#connect");
    options.configPending?.resolve({ok: true, json: async () => ({enabled: true})});
    await settle();
    assert.equal(box.disabled, true);
    grant.resolve(microphone());
    await settle();
    assert.equal(JSON.parse(ui.offers[0].init.body).request_data, undefined);
    ui.click("#connect");
  }
});

test("the recording choice is fixed at Connect and resets on a failed offer", async () => {
  const grant = deferred();
  const ui = browser(() => grant.promise, {recordingsEnabled: true, offerStatuses: [503, 200]});
  await settle();
  const box = ui.elements.get("#record-transcript");
  box.checked = true;
  ui.click("#connect");
  assert.equal(box.disabled, true);
  box.checked = false;
  grant.resolve(microphone());
  await settle();
  assert.equal(JSON.parse(ui.offers[0].init.body).request_data.record_transcript, true);
  assert.equal(box.checked, false);
  assert.equal(box.disabled, false);
  ui.click("#connect");
  await settle();
  assert.equal(JSON.parse(ui.offers[1].init.body).request_data, undefined);
  ui.click("#connect");
});

test("only the newest reply track controls playback recovery", async () => {
  for (const blocked of [true, false]) {
    const holds = [];
    const ui = browser(async () => microphone(), {holdPlayback: holds});
    ui.click("#connect");
    await settle();
    ui.peer.ontrack({track: {kind: "audio"}});
    ui.peer.ontrack({track: {kind: "audio"}});
    if (blocked) {
      holds[1].reject(Error("blocked"));
      await settle();
      holds[0].resolve();
    } else {
      holds[1].resolve();
      await settle();
      holds[0].reject(Error("obsolete track"));
    }
    await settle();
    assert.equal(ui.elements.get("#play").hidden, !blocked);
    const notice = ui.elements.get("#playback-notice");
    assert.equal(Boolean(notice.textContent), blocked);
    if (blocked) {
      ui.click("#play");
      holds[2].reject(Error("still blocked"));
      await settle();
      assert.match(notice.textContent, /try again/i);
    }
    ui.click("#connect");
    assert.equal(notice.textContent, "");
  }
});

test("a browser without WebRTC clears recording consent before a retry", async () => {
  const ui = browser(async () => microphone(), {recordingsEnabled: true});
  await settle();
  const box = ui.elements.get("#record-transcript");
  box.checked = true;
  ui.window.RTCPeerConnection = undefined;
  ui.click("#connect");
  assert.equal(box.checked, false);
  assert.equal(ui.offers.length, 0);
  assert.match(ui.status(), /WebRTC/);
});

test("connection loss returns focus from the blocked playback control", async () => {
  const ui = browser(async () => microphone(), {blockPlayback: true});
  ui.click("#connect");
  await settle();
  ui.peer.ontrack({track: {kind: "audio"}});
  await settle();
  const play = ui.elements.get("#play");
  assert.equal(play.hidden, false);
  play.focus();
  ui.peer.channel.onerror();
  assert.equal(ui.state(), "error");
  assert.equal(play.hidden, true);
  assert.equal(ui.document.activeElement, ui.elements.get("#connect"));
});
