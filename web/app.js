import { Voice } from "./voice.js";

const el = id => document.getElementById(id);
function tag(name, text, cls = "") {
  const node = document.createElement(name);
  if (text) node.textContent = text;
  node.className = cls;
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

const wave = el("wave");
const ctx = wave.getContext("2d");
const quiet = matchMedia("(prefers-reduced-motion: reduce)");
let level = 0;
let pulse = 0;
function paint(time) {
  const width = wave.clientWidth * devicePixelRatio;
  const height = wave.clientHeight * devicePixelRatio;
  if (wave.width !== Math.round(width) || wave.height !== Math.round(height)) {
    wave.width = width;
    wave.height = height;
  }
  ctx.clearRect(0, 0, width, height);
  const count = Math.floor(width / devicePixelRatio / 5);
  const active = voice.state === "speaking" || voice.recording;
  const t = active && !quiet.matches ? time * .004 : 0;
  pulse += (level - pulse) * .3;
  for (let i=0; i<count; i++) {
    const x = i / count;
    const a = .55 + .22 * Math.sin(i * .49 + t) + .2 * Math.cos(i * .88 - t * 1.8);
    const amp = voice.recording ? Math.min(1, pulse * 2.8 + .08) : active ? .96 : .55;
    const h = Math.max(2.5 * devicePixelRatio, height * amp * a * Math.sin(x * Math.PI));
    ctx.fillStyle = voice.recording ? "#96edd0" : "#ff8452";
    ctx.beginPath();
    ctx.roundRect(x * width, (height - h) / 2, 2.7 * devicePixelRatio, h, devicePixelRatio * 2);
    ctx.fill();
  }
  if (active && !quiet.matches) frame = requestAnimationFrame(paint);
}
let frame;
function redraw() {
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(paint);
}
new ResizeObserver(redraw).observe(wave);

let state, sound = true, busy = "", generation = 0;
const automatic = el("automatic");
function invalidateInterruptedOffer() {
  if (state && voice.state === "speaking") state.decision = "";
}
function disarm() {
  invalidateInterruptedOffer();
  automatic.checked = false;
  voice.cancel();
}
function listenNext() {
  if (automatic.checked && !document.hidden && state && !busy && !ended()) voice.start();
}
const voice = new Voice({
  onFinished: listenNext,
  onState: () => { redraw(); controls(); },
  onClip: transcribe,
  onError: message => { disarm(); el("fault").textContent = message; controls(); },
  onLevel: n => { level = n; if (quiet.matches) redraw(); },
});
const path = () => "./api/calls/" + state.id;
const ended = () => state && ["complete", "stopped", "referred"].includes(state.phase);

function play() {
  if (!state || busy) return;
  if (voice.state === "speaking") return disarm();
  sound = true;
  voice.speak(state.reply, state.playback ? path() + "/audio/" + state.version : null);
}
function controls() {
  const mic = voice.recording;
  const requesting = voice.state === "requesting";
  const stop = mic || requesting;
  const disabled = !!busy || !state;
  const finished = ended();
  if (finished) automatic.checked = false;
  automatic.parentElement.hidden = !!finished || !state?.speech;
  automatic.disabled = disabled || (stop && !automatic.checked);
  el("sound").setAttribute("aria-label", sound ? "Mute voice" : "Enable voice and hear reply");
  el("sound").title = el("sound").getAttribute("aria-label");
  el("sound").setAttribute("aria-pressed", sound);
  el("sound").replaceChildren(icon(sound ? "speaker" : "muted"));
  el("status").textContent = busy || (mic ? "Listening" : requesting ? "Waiting for microphone" :
    voice.state === "speaking" ? "Speaking" : finished ? "Call ended" : state ? "Ready" : "Offline");
  el("talk").disabled = disabled || !state?.speech;
  el("talk").classList.toggle("recording", stop);
  el("talk").replaceChildren(icon(stop ? "stop" : "mic"), tag("span", mic ? "Send" : requesting ? "Cancel" : "Talk"));
  el("message").disabled = disabled || stop;
  el("sendMessage").disabled = disabled || stop || !el("message").value.trim();
  el("code").disabled = disabled || stop || state?.phase !== "identify";
  el("form").hidden = !!finished;
  for (const b of el("quick").children) b.disabled = disabled || stop;
  el("hint").textContent = finished ? "This rehearsal has ended." :
    !state?.speech ? "Use the text field to reply." :
    mic ? "Pause to send. Escape to stop." :
    automatic.checked ? "I’ll listen after each reply. Tap Talk to interrupt." :
    voice.state === "speaking" ? "Tap Talk to interrupt the assistant." :
    "Tap Talk to speak. Pause to send your reply.";
}

let expiryTimer;
async function refreshExpired(current, version) {
  if (state !== current || state.version !== version) return;
  if (voice.state === "speaking") voice.cancel();
  // Disable the old action immediately, even if the network is unavailable.
  state.decision = "";
  el("quick").replaceChildren();
  el("result").textContent = "Refreshing departures…";
  try {
    const latest = await api(path());
    if (state !== current || state.version !== version) return;
    Object.assign(state, latest);
    render();
  } catch {
    if (state === current && state.version === version)
      el("fault").textContent = "Offer expired. Ask for the latest departures.";
  }
}

function render() {
  clearTimeout(expiryTimer);
  if (state.expires_in != null) {
    expiryTimer = setTimeout(refreshExpired, Math.min(2147483647, state.expires_in * 1000 + 25),
      state, state.version);
  }
  const transcript = el("transcript");
  transcript.replaceChildren();
  state.history.forEach(({role, text}, i) => {
    const agent = role === "agent";
    const line = tag("div", "", agent ? "entry" : "entry you");
    const name = tag("div", agent ? "SpreeAir" : "You", "name");
    if (agent) {
      const logo = new Image();
      logo.alt = "";
      logo.src = "./assets/mark.svg";
      name.prepend(logo);
    }
    if (agent && i === state.history.length-1) {
      const button = tag("button", "", "listen");
      button.title = "Play or stop reply";
      button.setAttribute("aria-label", button.title);
      button.append(icon("speaker"));
      button.onclick = play;
      name.append(button);
    }
    line.append(name, tag("p", text));
    transcript.append(line);
  });
  const quick = el("quick");
  quick.replaceChildren();
  for (const text of ended() ? ["Start a new call"] : state.choices) {
    const btn = tag("button", text === "4826" ? "Use code 4826" : text);
    if (/^Confirm|^Start|^4826/.test(text)) btn.classList.add("primary");
    btn.onclick = () => ended() ? restart() : send(text);
    quick.append(btn);
  }

  const b = state.booking;
  const o = state.offer;
  const labels = {identify:"Unverified", choose:"Verified", review:"Offered", waiting:"Pending",
    complete:"Confirmed", stopped:"Closed", referred:"Case open"};
  el("state").textContent = labels[state.phase];
  el("state").className = b.case_id || b.receipt ? "ok" : b.status === "pending" ? "pending" : "";
  const result = el("result");
  let title = "", detail = "";
  if (b.case_id) {
    title = "Service case · " + b.case_id;
    detail = b.summary || "A service desk case is open. Verification still required.";
  } else if (b.status === "pending") {
    title = "Waiting for the airline";
    detail = "No further changes until the airline verifies this request.";
  } else if (o) {
    title = o.kind === "rail" ? "Rail voucher · 2 travellers" : o.number + " · " + o.departure + " → " + o.arrival;
    detail = b.receipt ? "Receipt " + b.receipt + " · One change verified." :
      o.kind === "rail" ? "Free instead of flying. No seat or departure guaranteed." :
      o.date + (o.date === o.arrival_date ? "" : " → " + o.arrival_date) + " · Both travellers · No extra charge";
    if (state.deadline && !b.receipt) detail += " · Arrival target " + state.deadline;
  } else if (state.phase === "identify") {
    detail = "Enter the demo code to check your flight and see each action the airline takes.";
  } else {
    detail = state.phase === "stopped" ? "No booking change was made." : "No replacement selected.";
  }
  result.replaceChildren(...(title ? [tag("strong",title)] : []), document.createTextNode(detail));
  const events = state.activity.slice(-5);
  if (!events.length) events.push("Waiting for booking code");
  el("events").replaceChildren(...events.map(text => tag("li", text)));
  controls();
  requestAnimationFrame(() => { transcript.scrollTop = transcript.scrollHeight; });
}

async function api(url, data) {
  const pcm = data instanceof ArrayBuffer;
  const request = data === undefined ? {} : {
    method:"POST", headers:{"Content-Type": pcm ? "application/octet-stream" : "application/json"},
    body:pcm ? data : JSON.stringify(data),
  };
  const res = await fetch(url, request);
  if (res.status === 401) {
    ++generation;
    disarm();
    location.replace("./");
    throw new Error("Please sign in again.");
  }
  const payload = await res.json();
  if (!res.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Please try again.");
  return payload;
}

async function restart() {
  const run = ++generation;
  disarm();
  busy = "Connecting…";
  state = null;
  el("message").value = "";
  el("fault").textContent = "";
  controls();
  try {
    const fresh = await api("./api/calls", {scenario:el("scenario").value});
    if (run !== generation) return;
    state = fresh;
    busy = "";
    render();
  } catch {
    if (run !== generation) return;
    busy = "";
    el("fault").textContent = "Couldn’t start a call. Check the server and select New call.";
    controls();
  }
}

async function send(text) {
  const run = generation;
  if (!state || busy || ended() || !text.trim()) return;
  invalidateInterruptedOffer();
  voice.cancel();
  el("fault").textContent = "";
  el("message").value = "";
  busy = "Checking…";
  controls();
  try {
    const next = await api(path() + "/turn", {version:state.version, decision:state.decision, utterance:text});
    if (run !== generation) return;
    Object.assign(state, next);
    busy = "";
    render();
    if (sound) play();
  } catch {
    if (run === generation) automatic.checked = false;
    // A lost HTTP response may hide a successful change. Never resubmit automatically.
    if (run !== generation) return;
    try {
      const latest = await api(path());
      if (run !== generation) return;
      Object.assign(state, latest);
      busy = "";
      render();
      el("fault").textContent = "Connection interrupted. Check the refreshed record before continuing.";
    } catch {
      if (run !== generation) return;
      state = null;
      busy = "";
      el("fault").textContent = "Call unavailable. No request was retried. Start a new rehearsal.";
      controls();
    }
  }
}

async function transcribe(pcm) {
  const run = generation;
  busy = "Transcribing…";
  controls();
  try {
    const {text} = await api("./api/transcribe", pcm);
    if (run !== generation) return;
    busy = "";
    controls();
    if (text.trim()) await send(text);
    else {
      disarm();
      el("fault").textContent = "I didn’t hear a reply. Try again or type your answer.";
    }
  } catch {
    if (run !== generation) return;
    busy = "";
    disarm();
    el("fault").textContent = "Couldn’t recognise that. Try again or type your answer.";
    controls();
  }
}

automatic.onchange = () => {
  el("fault").textContent = "";
  if (automatic.checked) {
    sound = true;
    if (voice.state !== "speaking") play();
  } else disarm();
  controls();
};
el("restart").onclick = restart;
el("scenario").onchange = restart;
el("sound").onclick = () => {
  sound = !sound;
  if (!sound) disarm();
  else if (sound && voice.state === "idle") play();
  controls();
};
el("code").onclick = () => send("4826");
el("message").oninput = controls;
el("form").onsubmit = event => {
  event.preventDefault();
  send(el("message").value);
};
el("talk").onclick = () => {
  el("fault").textContent = "";
  if (voice.recording) voice.stop();
  else if (voice.state === "requesting") disarm();
  else {
    invalidateInterruptedOffer();
    voice.start();
  }
};
document.addEventListener("keydown", event => { if (event.key === "Escape") disarm(); });
window.addEventListener("pagehide", disarm);
document.addEventListener("visibilitychange", () => { if (document.hidden) disarm(); });
restart();
