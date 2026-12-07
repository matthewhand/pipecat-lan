"use strict";

const connectButton = document.querySelector("#connect");
const playButton = document.querySelector("#play");
const statusText = document.querySelector("#status");
const reply = document.querySelector("#reply");
let current = null;

function stop(session, message) {
  if (session !== current || !session) return;
  current = null;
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
  playButton.hidden = true;
  connectButton.textContent = "Connect";
  statusText.textContent = message;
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

async function playReply(session) {
  try {
    await reply.play();
    if (current === session) playButton.hidden = true;
  } catch {
    if (current === session) playButton.hidden = false;
  }
}

async function connect() {
  if (!navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) {
    statusText.textContent = "Voice requires WebRTC and microphone access. Open this page on localhost or HTTPS.";
    return;
  }
  const session = {controller: new AbortController(), ready: false};
  recordOption.disabled = true;
  const signal = session.controller.signal;
  current = session;
  connectButton.textContent = "Disconnect";
  statusText.textContent = "Waiting for microphone permission…";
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
        statusText.textContent = "Peer connected. Waiting for the assistant…";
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
        statusText.textContent = "Ready to talk";
      } else if ((message.type === "error" && message.data?.fatal) ||
                 (message.type === "error-response" && message.id === requestId)) {
        stop(session, "The assistant could not continue. Connect to try again.");
      }
    };
    statusText.textContent = "Connecting…";
    const offer = await peer.createOffer();
    signal.throwIfAborted();
    await peer.setLocalDescription(offer);
    await waitForIce(peer, signal);
    const response = await fetch(new URL("../api/offer", window.location.href).pathname, {
      method: "POST", mode: "same-origin", redirect: "error", signal,
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        sdp: peer.localDescription.sdp, type: "offer",
        request_data: recordOption.checked ? {record_transcript: true} : undefined,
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

const recordOption = document.querySelector("#record-transcript");
fetch(new URL("recordings-config", window.location.href), {cache: "no-store"})
  .then((response) => response.ok ? response.json() : {})
  .then((config) => { document.querySelector("#record-option").hidden = config.enabled !== true; })
  .catch(() => {});

connectButton.addEventListener("click", () => {
  if (current) stop(current, "Disconnected");
  else void connect();
});
playButton.addEventListener("click", () => { if (current) void playReply(current); });
window.addEventListener("pagehide", () => stop(current, "Disconnected"));
