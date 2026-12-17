const $ = id => document.getElementById(id);
const transcript = $("transcript");
const consent = $("consent");
const mute = $("mute");
const resume = $("resume");
const chatInput = $("chatInput");
const sendChat = $("sendChat");
const wave = $("wave");
const pen = wave.getContext("2d");
const labels = {
  connecting: ["Verbindung wird aufgebaut", "Bitte warte einen Moment."],
  listening: ["Ich höre zu", "Sprich einfach los."],
  thinking: ["Einen Moment bitte", "Dein Anliegen wird bearbeitet."],
  speaking: ["SpreeAir spricht", "Du kannst mich unterbrechen."],
};
let current;

// Translate only interface copy. Never interpret or rewrite conversation text.
const english = new Map([
  ["Verbindung wird aufgebaut", "Connecting"],
  ["Bitte warte einen Moment.", "Please wait a moment."],
  ["Ich höre zu", "Listening"],
  ["Sprich einfach los.", "Go ahead and speak."],
  ["Einen Moment bitte", "One moment"],
  ["Dein Anliegen wird bearbeitet.", "We’re checking your request."],
  ["SpreeAir spricht", "SpreeAir is speaking"],
  ["Du kannst mich unterbrechen.", "You can interrupt me."],
  ["SpreeAir bearbeitet deine Nachricht.", "SpreeAir is working on your message."],
  ["Chat aktiv", "Chat active"],
  ["Pausiert", "Paused"],
  ["Keine Verbindung aktiv.", "Connection closed."],
  ["Nach 10 Sekunden pausiert. Identität und Angebote werden erneut geprüft.",
    "Paused after 10 seconds. Identity and offers need to be checked again."],
  ["Du kannst auf Deutsch oder Englisch schreiben.", "You can write in German or English."],
  ["Mikrofon aus", "Microphone off"],
  ["Du bist stummgeschaltet.", "You’re muted."],
  ["Mikrofon an", "Unmute"],
  ["Stummschalten", "Mute"],
  ["Chat beenden", "End chat"],
  ["Auflegen", "Hang up"],
  ["Du", "You"],
  ["Verbindung getrennt", "Disconnected"],
  ["Chat beendet", "Chat ended"],
  ["Anruf beendet", "Call ended"],
  ["Das Mikrofon ist ausgeschaltet.", "Your microphone is off."],
  ["Bestätigte Buchungen werden direkt geändert.", "Confirmed changes take effect immediately."],
  ["Nur Auskunft · Buchungen bleiben unverändert.", "Information only · Bookings will stay unchanged."],
  ["Das Mikrofon bleibt aus.", "Your microphone stays off."],
  ["Bitte erlaube den Mikrofonzugriff im Browser.", "Allow microphone access in your browser."],
  ["Die Assistenz meldet sich gleich.", "The assistant will be with you shortly."],
  ["Der Chat ist nicht verfügbar.", "Chat is unavailable."],
  ["Mikrofon nicht verfügbar. Bitte prüfe Gerät und Browserfreigabe.", "Check your microphone and browser permissions."],
  ["Die Verbindung ist fehlgeschlagen.", "Couldn’t connect."],
  ["Verbindung verloren. Bitte lade die Seite neu und versuche es erneut.", "Connection lost. Reload the page and try again."],
  ["Die Antwort konnte nicht wiedergegeben werden.", "Couldn’t play the response."],
  ["Alle Leitungen sind belegt. Bitte gleich erneut versuchen.", "All lines are busy. Please try again shortly."],
  ["Zu viele Anrufe. Bitte in einer Minute erneut versuchen.", "Too many sessions. Please try again in a minute."],
  ["Die Verbindung ist zu langsam. Bitte ruf erneut an.", "Your connection is too slow. Please try again."],
  ["Der Sprachdienst ist gerade nicht verfügbar. Bitte versuche es erneut.", "The service is unavailable. Please try again."],
  ["Der Aufbau hat zu lange gedauert. Bitte versuche es erneut.", "Connection timed out. Please try again."],
  ["Das Zeitlimit des Gesprächs ist erreicht.", "This conversation reached its time limit."],
  ["Die Verbindung ist fehlgeschlagen. Bitte versuche es erneut.", "Couldn’t connect. Please try again."],
  ["Ergebnis ungeklärt", "Outcome uncertain"],
  ["Noch unbestätigt · Prüfung durch Mitarbeiter möglich", "Still unconfirmed · Human review available"],
  ["In Bearbeitung · Bestätigung steht noch aus", "Processing · Awaiting final confirmation"],
  ["Nur Auskunft möglich", "Information only"],
  ["Namenssuche derzeit nicht verfügbar", "Name search temporarily unavailable"],
  ["Vor- und Nachname benötigt", "First and last names needed"],
  ["Vor- und Nachnamen wie auf der Buchung prüfen", "Check first and last names against the booking"],
  ["SpreeAir ausgelastet. Suche pausiert", "SpreeAir is busy. Search paused"],
  ["SpreeAir ausgelastet. Identitätsprüfung pausiert", "SpreeAir is busy. Identity check paused"],
  ["Geburtsjahr benötigt", "Year of birth needed"],
  ["Wohnort zur Prüfung benötigt", "City needed for verification"],
  ["Ursprüngliche Flugnummer benötigt", "Original flight number needed"],
  ["Zustimmung ausstehend", "Awaiting confirmation"],
  ["Vorschlag verworfen", "Offer declined"],
  ["Änderung von SpreeAir bestätigt", "Change confirmed by SpreeAir"],
  ["Flug umgebucht", "Flight rebooked"],
  ["Hotelgutschein ausgestellt", "Hotel voucher issued"],
  ["Bahn-Gutschein ausgestellt", "Train voucher issued"],
  ["Rückruf angefordert", "Callback requested"],
  ["Lounge-Zugang bestätigt", "Lounge access confirmed"],
  ["Wird geprüft", "Checking"],
  ["Angabe benötigt", "Detail needed"],
  ["Verifiziert", "Verified"],
  ["Pausiert", "Paused"],
  ["Nicht bestätigt", "Not confirmed"],
  ["Geprüft", "Checked"],
  ["Nicht verfügbar", "Unavailable"],
  ["Wartet auf dein Ja", "Waiting for your yes"],
  ["Abgelehnt", "Declined"],
  ["In Bearbeitung", "Processing"],
  ["Noch unbestätigt", "Still unconfirmed"],
  ["Ungeklärt", "Uncertain"],
  ["Keine Änderung", "No change"],
]);
for (const [label, translation] of [
  ["Namenssuche", "Name search"], ["Identitätsprüfung", "Identity check"],
  ["Buchungsstand", "Booking status"], ["Aktuelle Streikregeln", "Current strike rules"],
  ["Meldungen vom BER", "BER updates"], ["Freie Ersatzflüge", "Alternative flights"],
  ["Flugdetails", "Flight details"], ["Vorschlag zur Bestätigung", "Offer for confirmation"],
  ["Entscheidung zum Vorschlag", "Decision on offer"],
]) {
  english.set(label, translation);
  english.set(label + " abgeschlossen", translation + " complete");
  english.set(label + " fehlgeschlagen", translation + " failed");
}

function copy(node, de, en = english.get(de) ?? de) {
  node.dataset.enOriginal = de;
  node.dataset.en = en;
  node.textContent = document.documentElement.lang === "en" ? en : de;
}

function status(title, hint) {
  copy($("status"), title);
  copy($("hint"), hint);
}

function refresh(call) {
  if (call.chat) {
    if (!call.ready) status(...labels.connecting);
    else if (call.waiting) status("Einen Moment bitte", "SpreeAir bearbeitet deine Nachricht.");
    else status("Chat aktiv", "Du kannst auf Deutsch oder Englisch schreiben.");
    return;
  }
  const phase = call.sources.size ? "speaking" : call.state;
  const [title, hint] = labels[phase];
  const muted = call.muted;
  status(muted && phase === "listening" ? "Mikrofon aus" : title,
    muted ? "Du bist stummgeschaltet." : hint);
  mute.setAttribute("aria-pressed", String(muted));
  copy(mute.querySelector("span"), muted ? "Mikrofon an" : "Stummschalten");
}

// Both meters use the audio actually flowing through the browser graph.
const samples = new Float32Array(512);
function volume(meter) {
  if (!meter) return 0;
  meter.getFloatTimeDomainData(samples);
  let energy = 0;
  for (const sample of samples) energy += sample * sample;
  return Math.min(1, Math.sqrt(energy / samples.length) * 7);
}

function draw(time = 0) {
  const {clientWidth: width, clientHeight: height} = wave;
  const scale = window.devicePixelRatio || 1;
  if (wave.width !== Math.round(width * scale) || wave.height !== Math.round(height * scale)) {
    wave.width = Math.round(width * scale);
    wave.height = Math.round(height * scale);
  }
  pen.setTransform(scale, 0, 0, scale, 0, 0);
  pen.clearRect(0, 0, width, height);
  const call = current?.paused ? null : current;
  const mic = call?.muted ? 0 : volume(call?.input);
  const agent = volume(call?.output);
  const intensity = Math.max(mic, agent);
  const count = Math.floor(width / 7);
  const step = width / count;
  pen.lineWidth = 3.6;
  pen.lineCap = "round";
  for (let i = 0; i < count; i++) {
    const x = step * (i + 0.5);
    const envelope = Math.sin(Math.PI * x / width) ** 2;
    const pulse = Math.abs(Math.sin(i * 0.21 + time * 0.005) * Math.cos(i * 0.73 - time * 0.003));
    const level = call && !call.chat ? 0.05 + intensity * 0.9 : 0.55;
    const bar = height * 0.48 * envelope * level * (0.25 + 0.75 * pulse);
    pen.strokeStyle = agent > mic ? "#80e3ce" : "#ff996b";
    pen.globalAlpha = 0.35 + 0.65 * envelope;
    pen.beginPath();
    pen.moveTo(x, height / 2 - bar);
    pen.lineTo(x, height / 2 + bar);
    pen.stroke();
  }
  if (call && !call.chat) call.animation = requestAnimationFrame(draw);
}

new ResizeObserver(() => { if (!current || current.paused) draw(); }).observe(wave);

const outcomes = new Map([
  ["umbuchung", "Flug umgebucht"],
  ["hotel", "Hotelgutschein ausgestellt"],
  ["bahn-gutschein", "Bahn-Gutschein ausgestellt"],
  ["rueckruf", "Rückruf angefordert"],
  ["lounge", "Lounge-Zugang bestätigt"],
]);

function toolEntry(pending, message) {
  const {name, status, text, outcome} = message;
  const entry = pending.get(name) || document.createElement("div");
  entry.className = "tool";
  const translation = english.get(text) ?? text;
  if (status === "started") {
    pending.set(name, entry);
    entry.classList.add("pending");
    copy(entry, text + " …", translation + " …");
  } else {
    if (status === "processing") pending.set(name, entry);
    else pending.delete(name);
    if (status === "error") {
      entry.classList.add("failed");
      copy(entry, text + " · Fehler", translation + " · Error");
    } else if (name === "bestaetigen" && status === "success" && outcomes.has(outcome)) {
      entry.classList.add("verified");
      const receipt = outcomes.get(outcome);
      copy(entry, "✓ " + receipt, "✓ " + english.get(receipt));
    } else {
      copy(entry, text);
    }
  }
  return entry;
}

// Live booking status. It reads only the labels and states the hotline already sends,
// so no passenger detail reaches the page. A check mark needs a verified outcome.
function setBooking(id, text, tone = "") {
  const node = $(id);
  node.dataset.tone = tone;
  copy(node, text, (tone === "verified" ? "✓ " : "") + (english.get(text.replace("✓ ", "")) ?? text));
}

function resetBooking() {
  for (const id of ["bookIdentity", "bookFlights", "bookOffer", "bookResult"]) setBooking(id, "–");
  $("booking").hidden = false;
}

function updateBooking({name, status, text, outcome}) {
  const busy = status === "started";
  if (name === "suche" || name === "verifiziere") {
    if (busy) setBooking("bookIdentity", "Wird geprüft", "pending");
    else if (status === "paused") setBooking("bookIdentity", "Pausiert", "pending");
    else if (status === "error") setBooking("bookIdentity", "Nicht bestätigt", "failed");
    else if (name === "verifiziere" && status === "success" && text === "Identitätsprüfung abgeschlossen") {
      setBooking("bookIdentity", "✓ Verifiziert", "verified");
    } else setBooking("bookIdentity", "Angabe benötigt", "pending");
  } else if (name === "fluege") {
    if (busy) setBooking("bookFlights", "Wird geprüft", "pending");
    else if (status === "success") setBooking("bookFlights", "Geprüft");
    else setBooking("bookFlights", "Nicht verfügbar", "failed");
  } else if (name === "vorbereiten" && !busy) {
    if (text === "Zustimmung ausstehend") setBooking("bookOffer", "Wartet auf dein Ja", "pending");
    else if (status === "error") setBooking("bookOffer", "Nicht verfügbar", "failed");
  } else if (name === "bestaetigen" && !busy) {
    if (status === "success" && outcomes.has(outcome)) {
      setBooking("bookOffer", "–");
      setBooking("bookResult", "✓ " + outcomes.get(outcome), "verified");
    } else if (status === "input") {
      setBooking("bookOffer", "Nicht bestätigt");
      setBooking("bookResult", "Keine Änderung");
    } else if (text === "Vorschlag verworfen") {
      setBooking("bookOffer", "Abgelehnt");
      setBooking("bookResult", "Keine Änderung");
    } else if (status === "processing") setBooking("bookResult", "In Bearbeitung", "pending");
    else if (status === "unconfirmed") setBooking("bookResult", "Noch unbestätigt", "pending");
    else if (status === "error") setBooking("bookResult", "Ungeklärt", "failed");
  }
}

function append(call, message) {
  if (!message.text?.trim()) return;
  if (message.type === "tool") updateBooking(message);
  const follow = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 60;
  let entry;
  if (message.type === "tool") {
    entry = toolEntry(call.pending, message);
  } else {
    entry = document.createElement("div");
    const user = message.role === "user";
    entry.className = user ? "entry you" : "entry";
    const name = document.createElement("span");
    name.className = "name";
    copy(name, user ? "Du" : "SpreeAir");
    const line = document.createElement("p");
    line.textContent = message.text;
    entry.append(name, line);
  }
  $("empty").hidden = true;
  transcript.hidden = false;
  if (!entry.isConnected) transcript.append(entry);
  if (follow) transcript.scrollTop = transcript.scrollHeight;
}

function clearAudio(call) {
  for (const source of call.sources) {
    source.onended = null;
    source.stop();
    source.disconnect();
  }
  call.sources.clear();
  call.next = 0;
}

function playback(call, packet) {
  const {ctx, rate} = call;
  const view = new DataView(packet);
  const buffer = ctx.createBuffer(1, packet.byteLength / 2, rate);
  const channel = buffer.getChannelData(0);
  for (let i = 0; i < channel.length; i++) channel[i] = view.getInt16(i * 2, true) / 32768;
  const source = ctx.createBufferSource();
  source.buffer = buffer;
  source.connect(call.output);
  source.onended = () => {
    source.disconnect();
    call.sources.delete(source);
    if (!call.sources.size) {
      if (call.ending) finish(call);
      else refresh(call);
    }
  };
  if (call.next <= ctx.currentTime) call.next = ctx.currentTime + 0.04;
  source.start(call.next);
  call.next += buffer.duration;
  call.sources.add(source);
  if (call.sources.size === 1) refresh(call);
}

function disconnect(call) {
  if (call.paused) return;
  clearTimeout(call.timeout);
  clearInterval(call.clock);
  clearTimeout(call.typingTimer);
  cancelAnimationFrame(call.animation);
  call.socket?.close();
  call.stream?.getTracks().forEach(track => track.stop());
  call.capture?.port.close();
  clearAudio(call);
  call.ctx?.close().catch(() => {});
}

// Keep the visible history, draft and optional question handle in this tab.
// No live socket, mic, provider session or approval survives.
function pause(call, error = "") {
  if (call !== current || call.paused) return;
  current = {paused: true, chat: call.chat, muted: call.muted, questionId: call.questionId};
  disconnect(call);
  copy($("fault"), error);
  mute.hidden = mute.disabled = true;
  resume.hidden = false;
  $("booking").hidden = true;
  if (call.unacknowledged && !chatInput.value) chatInput.value = call.unacknowledged;
  chatInput.disabled = sendChat.disabled = true;
  status("Pausiert", "Keine Verbindung aktiv.");
  copy($("mode"), "Nach 10 Sekunden pausiert. Identität und Angebote werden erneut geprüft.");
  draw();
}

function finish(call, error = "") {
  if (!call || call !== current) return;
  if (error && call.resuming && !call.ready) return pause(call, error);
  current = null;
  disconnect(call);
  resume.hidden = true;
  $("active").hidden = true;
  $("setup").hidden = false;
  copy($("fault"), error);
  consent.checked = false;
  $("start").disabled = $("chat").disabled = true;
  $("chatForm").hidden = true;
  chatInput.disabled = sendChat.disabled = true;
  chatInput.value = "";
  document.body.classList.remove("chatting");
  mute.disabled = true;
  status(error ? "Verbindung getrennt" : call.chat ? "Chat beendet" : "Anruf beendet",
    "Das Mikrofon ist ausgeschaltet.");
  draw();
}

function receive(call, data) {
  if (call !== current || call.ending) return;
  if (data instanceof ArrayBuffer) {
    if (!call.chat && data.byteLength && !(data.byteLength % 2)) playback(call, data);
    return;
  }
  const msg = JSON.parse(data);
  switch (msg.type) {
    case "ready": {
      clearTimeout(call.timeout);
      call.rate = msg.sampleRate || 24000;
      call.state = "listening";
      call.ready = true;
      copy($("mode"), msg.allowWrites
        ? "Bestätigte Buchungen werden direkt geändert."
        : "Nur Auskunft · Buchungen bleiben unverändert.");
      if (call.chat) {
        chatInput.disabled = false;
        sendChat.disabled = !chatInput.value.trim();
        chatInput.focus();
      } else {
        mute.disabled = false;
      }
      const start = performance.now();
      call.clock = setInterval(() => {
        const seconds = Math.floor((performance.now() - start) / 1000);
        const pad = n => String(n).padStart(2, "0");
        $("timer").textContent = pad(Math.floor(seconds / 60)) + ":" + pad(seconds % 60);
      }, 500);
      break;
    }
    case "state":
      if (Object.hasOwn(labels, msg.state)) call.state = msg.state;
      break;
    case "transcript":
      if (call.chat && msg.role === "user" && msg.text === call.unacknowledged) {
        call.unacknowledged = "";
      }
      if (call.chat && msg.role === "assistant" && !msg.interim) {
        call.replyTo = msg.id || "";
        call.waiting = false;
        refresh(call);
      }
      return append(call, msg);
    case "tool":
      return append(call, msg);
    case "clear":
      clearAudio(call);
      call.state = "listening";
      break;
    case "error":
      return finish(call, msg.message || "Die Verbindung ist fehlgeschlagen.");
    case "idle":
      call.questionId = msg.questionId || "";
      return pause(call);
    case "end":
      // Let the last spoken sentence finish, even if the socket closes first.
      call.ending = true;
      call.stream?.getTracks().forEach(track => track.stop());
      mute.disabled = true;
      if (!call.sources.size) finish(call);
      return;
  }
  refresh(call);
}

function connect(call) {
  // The opening greeting follows the picker. Later switches only change this page.
  const language = document.documentElement.lang === "de" ? "de" : "en";
  const route = (call.chat ? "./api/chat/" : "./api/live/") + language;
  const url = new URL(route + (call.resuming ? "/resume" : ""), location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = call.socket = new WebSocket(url);
  socket.binaryType = "arraybuffer";
  if (call.resuming && !call.chat) {
    // Voice sends the one-use question handle before the microphone starts.
    socket.onopen = () => socket.send(call.questionId);
  }
  const failed = () => {
    if (!call.ending) finish(call, "Verbindung verloren. Bitte lade die Seite neu und versuche es erneut.");
  };
  socket.onclose = socket.onerror = failed;
  socket.onmessage = event => {
    try { receive(call, event.data); }
    catch { finish(call, "Die Antwort konnte nicht wiedergegeben werden."); }
  };
  call.timeout = setTimeout(failed, 30000);
  if (call.chat) return;
  call.capture.port.onmessage = ({ data }) => {
    if (call !== current || !call.ready || call.ending || call.muted || socket.readyState !== WebSocket.OPEN) return;
    if (socket.bufferedAmount > 64000) return failed();
    const pcm = new DataView(new ArrayBuffer(data.length * 2));
    for (let i = 0; i < data.length; i++) {
      const value = Math.max(-32768, Math.min(32767, Math.round(data[i] * 32768)));
      pcm.setInt16(i * 2, value, true);
    }
    socket.send(pcm.buffer);
  };
}

async function start(event) {
  event.preventDefault();
  const previous = current;
  const resuming = event.currentTarget === resume;
  if (!consent.checked || (resuming ? !previous?.paused : !!previous)) return;
  resume.hidden = true;
  const call = current = {
    chat: resuming ? previous.chat : event.submitter === $("chat"), replyTo: "", waiting: false,
    sources: new Set(), pending: new Map(), next: 0, rate: 24000, state: "connecting",
    resuming, muted: resuming && previous.muted, lastTyping: -Infinity,
    questionId: resuming ? previous.questionId : "",
  };
  copy($("fault"), "");
  $("setup").hidden = true;
  $("active").hidden = false;
  $("timer").textContent = "00:00";
  document.body.classList.toggle("chatting", call.chat);
  mute.hidden = call.chat;
  copy($("hangup").querySelector("span"), call.chat ? "Chat beenden" : "Auflegen");
  $("chatForm").hidden = !call.chat;
  copy($("mode"), call.chat ? "Das Mikrofon bleibt aus." : "Bitte erlaube den Mikrofonzugriff im Browser.");
  if (!resuming) {
    transcript.replaceChildren();
    transcript.hidden = true;
    $("empty").hidden = false;
  }
  resetBooking();
  refresh(call);
  draw();
  if (call.chat) {
    try { connect(call); }
    catch { finish(call, "Der Chat ist nicht verfügbar."); }
    return;
  }
  const unavailable = () => finish(call, "Mikrofon nicht verfügbar. Bitte prüfe Gerät und Browserfreigabe.");
  try {
    const ctx = call.ctx = new AudioContext({ sampleRate: 16000 });
    const permission = navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true},
    }).then(stream => {
      if (call !== current) return stream.getTracks().forEach(track => track.stop());
      call.stream = stream;
      if (call.muted) stream.getAudioTracks()[0].enabled = false;
      stream.getAudioTracks()[0].onended = unavailable;
    });
    await Promise.all([permission, ctx.resume(), ctx.audioWorklet.addModule(new URL("./processor.js", import.meta.url))]);
    if (call !== current) return;
    const node = call.capture = new AudioWorkletNode(ctx, "spreeair-capture");
    node.onprocessorerror = unavailable;
    call.input = ctx.createAnalyser();
    call.output = ctx.createAnalyser();
    call.input.fftSize = call.output.fftSize = samples.length;
    ctx.createMediaStreamSource(call.stream).connect(call.input).connect(node).connect(ctx.destination);
    call.output.connect(ctx.destination);
    copy($("mode"), resuming ? "Verbindung wird aufgebaut" : "Die Assistenz meldet sich gleich.");
    connect(call);
  } catch {
    unavailable();
  }
}

chatInput.oninput = () => {
  const call = current;
  if (!call?.chat || !call.ready || call.socket.readyState !== WebSocket.OPEN) return;
  sendChat.disabled = !chatInput.value.trim();
  // Signal actual edits only. Never send draft text or a periodic keepalive.
  const typing = () => {
    if (call !== current || call.socket.readyState !== WebSocket.OPEN) return;
    call.socket.send(JSON.stringify({typing: true}));
    call.lastTyping = performance.now();
  };
  clearTimeout(call.typingTimer);
  const remaining = call.lastTyping + 1000 - performance.now();
  if (remaining > 0) call.typingTimer = setTimeout(typing, remaining);
  else typing();
};
$("chatForm").onsubmit = event => {
  event.preventDefault();
  const text = chatInput.value.trim();
  const call = current;
  if (!call?.chat || !call.ready || call.ending || !text || call.socket.readyState !== WebSocket.OPEN) return;
  clearTimeout(call.typingTimer);
  call.socket.send(JSON.stringify({text, replyTo: call.replyTo}));
  call.unacknowledged = text;
  call.replyTo = "";
  call.waiting = true;
  chatInput.value = "";
  sendChat.disabled = true;
  chatInput.focus();
  refresh(call);
};
consent.onchange = () => { $("start").disabled = $("chat").disabled = !consent.checked; };
$("setup").onsubmit = start;
resume.onclick = start;
$("hangup").onclick = () => finish(current);
mute.onclick = () => {
  current.muted = !current.muted;
  current.stream.getAudioTracks()[0].enabled = !current.muted;
  refresh(current);
};
window.addEventListener("pagehide", () => finish(current));
window.addEventListener("keydown", event => {
  if (event.key === "Escape" && event.target !== $("language")) finish(current);
});
