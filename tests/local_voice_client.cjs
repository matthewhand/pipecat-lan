const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("clients/local/voice.js", "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(callback => { resolve = callback; });
  return {promise, resolve};
}

function microphone() {
  const track = {kind: "audio", stopped: false, stop() { this.stopped = true; }};
  return {track, getTracks: () => [track], getAudioTracks: () => [track]};
}

function browser(grant, options = {}) {
  const window = new EventTarget();
  window.location = {href: options.href || "https://voice.invalid/local/"};
  const elements = new Map(["#connect", "#reply", "#play", "#status"].map(name => [name, new EventTarget()]));
  const audio = elements.get("#reply");
  audio.pause = () => {};
  audio.play = async () => { if (options.blockPlayback) throw Error("Blocked"); };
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
      this.channel = {readyState: "open", send: msg => sent.push(msg), close: () => {}};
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
    window, document: {querySelector: selector => elements.get(selector)},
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
      offers.push({url, init});
      return {ok: true, json: async () => ({type: "answer", sdp: "fixture-answer"})};
    },
  });
  return {window, elements, offers, sent, constraints, get peer() {return peer;},
    click: selector => elements.get(selector).dispatchEvent(new Event("click")),
    pendingDeadlines: () => deadlines.size,
    timeout: () => {
      assert.equal(deadlines.size, 1);
      const [id, callback] = deadlines.entries().next().value;
      deadlines.delete(id);
      callback();
    },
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

test("matching RTVI acknowledgement, remote audio and autoplay recovery", async () => {
  const mic = microphone(), options = {blockPlayback: true};
  const ui = browser(async () => mic, options);
  ui.click("#connect");
  await settle();
  ui.peer.connectionState = "connected";
  ui.peer.onconnectionstatechange();
  assert.match(ui.status(), /Waiting for the assistant/);
  ui.peer.channel.onopen();
  const hello = JSON.parse(ui.sent[0]);
  assert.equal(hello.type, "client-ready");
  assert.equal(hello.data.version, "2.2.0");
  const ack = id => ui.peer.channel.onmessage({data: JSON.stringify({type: "bot-ready", label: hello.label, id})});
  ack("old");
  assert.match(ui.status(), /Waiting for the assistant/);
  ack(hello.id);
  assert.equal(ui.status(), "Ready to talk");
  assert.equal(ui.pendingDeadlines(), 0);
  const received = {kind: "audio"};
  ui.peer.ontrack({track: received});
  await settle();
  assert.equal(ui.elements.get("#reply").srcObject.tracks[0], received);
  assert.equal(ui.elements.get("#play").hidden, false);
  options.blockPlayback = false;
  ui.click("#play");
  await settle();
  assert.equal(ui.elements.get("#play").hidden, true);
  ui.peer.channel.onerror();
  assert.equal(ui.elements.get("#reply").srcObject, null);
  assert.equal(mic.track.stopped, true);
  assert.equal(ui.elements.get("#connect").textContent, "Connect");
});
