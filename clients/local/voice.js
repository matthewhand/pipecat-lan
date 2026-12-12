"use strict";

const connectButton = document.querySelector("#connect");
const playButton = document.querySelector("#play");
const statusText = document.querySelector("#status");
const reply = document.querySelector("#reply");
const recordLabel = document.querySelector("#record-option");
const recordOption = document.querySelector("#record-transcript");
const turnNotice = document.querySelector("#turn-notice");
const playbackNotice = document.querySelector("#playback-notice");
let current = null;

function setStatus(state, message) {
  statusText.dataset.state = state;
  statusText.textContent = message;
}

function hidePlayback() {
  if (document.activeElement === playButton) connectButton.focus();
  playButton.hidden = true;
  playbackNotice.textContent = "";
}

function stop(session, message, state = "error") {
  if (session !== current || !session) return;
  current = null;
  turnNotice.textContent = "";
  recordOption.disabled = false;
  recordOption.checked = false;
  session.controller.abort();
  clearTimeout(session.deadline);
  clearInterval(session.ping);
  session.stream?.getTracks().forEach(track => track.stop());
  session.channel?.close();
  session.peer?.close();
  reply.pause();
  reply.srcObject = null;
  connectButton.textContent = "Connect";
  setStatus(state, message);
  hidePlayback();
}

function waitForIce(peer, signal) {
  signal.throwIfAborted();
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    function finish() {
      peer.removeEventListener("icegatheringstatechange", changed);
      signal.removeEventListener("abort", aborted);
    }
    function changed() {
      if (peer.iceGatheringState === "complete") {
        finish();
        resolve();
      }
    }
    function aborted() {
      finish();
      reject(signal.reason);
    }
    peer.addEventListener("icegatheringstatechange", changed);
    signal.addEventListener("abort", aborted, {once: true});
  });
}

async function playReply(session, manual = false) {
  // A replacement track can arrive while the previous play() is pending.
  const attempt = ++session.playbackAttempt;
  try {
    await reply.play();
  } catch {
    if (current !== session || attempt !== session.playbackAttempt) return;
    playButton.hidden = false;
    playbackNotice.textContent = manual
      ? "Audio is still blocked. Check browser playback settings and try again."
      : "Playback is blocked. Select Play reply audio to hear the assistant.";
    return;
  }
  if (current !== session || attempt !== session.playbackAttempt) return;
  hidePlayback();
}

async function connect() {
  if (!navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) {
    recordOption.checked = false;
    setStatus("error", "Voice requires WebRTC and microphone access. Open this page on localhost or HTTPS.");
    return;
  }
  // Freeze consent before the permission dialog or a late configuration response.
  const session = {
    controller: new AbortController(), ready: false, playbackAttempt: 0,
    record: !recordLabel.hidden && recordOption.checked,
  };
  recordOption.disabled = true;
  const signal = session.controller.signal;
  current = session;
  connectButton.textContent = "Disconnect";
  setStatus("connecting", "Waiting for microphone permission…");
  session.deadline = setTimeout(() => stop(session, "Connection timed out. Connect to try again."), 30000);
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true, video: false});
    if (current !== session) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    session.stream = stream;
    const peer = session.peer = new RTCPeerConnection({iceServers: []});
    const channel = session.channel = peer.createDataChannel("data");
    const requestId = crypto.randomUUID();
    for (const track of stream.getAudioTracks()) {
      track.onended = () => stop(session, "Microphone disconnected.");
      peer.addTrack(track, stream);
    }
    peer.ontrack = ({track}) => {
      if (current === session && track.kind === "audio") {
        reply.srcObject = new MediaStream([track]);
        void playReply(session);
      }
    };
    peer.onconnectionstatechange = () => {
      if (current !== session) return;
      if (peer.connectionState === "connected" && !session.ready) {
        setStatus("connecting", "Peer connected. Waiting for the assistant…");
      } else if (["failed", "disconnected", "closed"].includes(peer.connectionState)) {
        stop(session, "Connection lost. Connect to try again.");
      }
    };
    channel.onopen = () => {
      if (current !== session) return;
      channel.send(JSON.stringify({label: "rtvi-ai", type: "client-ready", id: requestId,
        data: {version: "2.2.0", about: {library: "pipecat-lan-browser"}}}));
      session.ping = setInterval(() => {
        if (channel.readyState === "open") channel.send("ping");
      }, 1000);
    };
    channel.onclose = channel.onerror = () => stop(session, "Control connection closed.");
    channel.onmessage = ({data}) => {
      if (current !== session) return;
      let message;
      try { message = JSON.parse(data); } catch { return; }
      if (message?.label !== "rtvi-ai") return;
      if (message.type === "bot-ready" && message.id === requestId) {
        session.ready = true;
        clearTimeout(session.deadline);
        setStatus("ready", "Ready to talk");
      } else if ((message.type === "error" && message.data?.fatal) ||
                 (message.type === "error-response" && message.id === requestId)) {
        stop(session, "The assistant could not continue. Connect to try again.");
      } else if (message.type === "error" && message.data?.fatal === false) {
        turnNotice.textContent = "The assistant could not complete that turn. Wait a moment and try again.";
      } else if (message.type === "bot-started-speaking") {
        turnNotice.textContent = "";
      }
    };
    setStatus("connecting", "Connecting…");
    const offer = await peer.createOffer();
    signal.throwIfAborted();
    await peer.setLocalDescription(offer);
    await waitForIce(peer, signal);
    const response = await fetch(new URL("../api/offer", window.location.href).pathname, {
      method: "POST", mode: "same-origin", redirect: "error", signal,
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        sdp: peer.localDescription.sdp, type: "offer",
        request_data: session.record ? {record_transcript: true} : undefined,
      }),
    });
    if (!response.ok) {
      stop(session, "The server declined the connection (HTTP " + response.status + ").");
      return;
    }
    const answer = await response.json();
    signal.throwIfAborted();
    if (answer?.type !== "answer" || typeof answer.sdp !== "string") {
      stop(session, "The server returned an invalid session description.");
      return;
    }
    await peer.setRemoteDescription({type: answer.type, sdp: answer.sdp});
  } catch (error) {
    const message = error.name === "NotAllowedError" ? "Microphone access was denied. Allow it in your browser, then connect again." :
      error.name === "NotFoundError" ? "No microphone found. Attach one and connect again." :
      "Could not start the voice session. Check the microphone and server, then connect again.";
    stop(session, message);
  }
}

recordOption.checked = false;
fetch(new URL("recordings-config", window.location.href), {
  cache: "no-store", mode: "same-origin", redirect: "error",
})
  .then(response => response.ok ? response.json() : {})
  .then(config => {
    recordOption.checked = false;
    recordLabel.hidden = config.enabled !== true;
  })
  .catch(() => { recordLabel.hidden = true; });

connectButton.addEventListener("click", () => {
  if (current) stop(current, "Disconnected", "idle");
  else void connect();
});
playButton.addEventListener("click", () => { if (current) void playReply(current, true); });
window.addEventListener("pagehide", () => {
  recordOption.checked = false;
  stop(current, "Disconnected", "idle");
});
window.addEventListener("pageshow", () => {
  if (!current) recordOption.checked = false;
});
