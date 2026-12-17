// Offline browser test. No server, provider credentials or real microphone needed.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const server = require("node:http").createServer((req, res) => {
  const file = req.url === "/demo/live" ? "live.html" : req.url.slice("/demo/assets/".length);
  const files = ["live.html", "language.js", "live.js", "live.css", "style.css", "dm-sans.woff2", "mark.svg", "processor.js"];
  if (!files.includes(file)) return res.writeHead(404).end();
  const types = {html:"text/html", css:"text/css", js:"text/javascript", svg:"image/svg+xml", woff2:"font/woff2"};
  res.writeHead(200, {
    "Content-Type": types[file.split(".").pop()],
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
  });
  require("node:fs").createReadStream(path.join(__dirname, "../web", file)).pipe(res);
});

async function exercise(browser, viewport) {
  const page = await browser.newPage({viewport});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const root = "http://127.0.0.1:" + server.address().port + "/demo/";
  const calls = [];
  await page.routeWebSocket("**", ws => {
    const call = {ws, frames: [], closed: false};
    calls.push(call);
    ws.onMessage(packet => call.frames.push(packet));
    ws.onClose(() => { call.closed = true; });
  });
  await page.addInitScript(() => {
    window.tracks = [];
    window.audio = [];
    const play = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args) {
      window.audio.push(this);
      return play.apply(this, args);
    };
    navigator.mediaDevices.getUserMedia = async () => {
      if (window.deny) throw new DOMException("Denied", "NotAllowedError");
      const ctx = new AudioContext({sampleRate: 48000});
      const source = ctx.createOscillator();
      const out = ctx.createMediaStreamDestination();
      source.connect(out);
      source.start();
      window.tracks.push(...out.stream.getTracks());
      if (window.delay) await new Promise(resolve => { window.release = resolve; });
      return out.stream;
    };
  });
  await page.goto(root + "live");
  await page.evaluate(() => document.fonts.ready);
  const wait = async test => {
    for (let n = 0; n < 120; n++) {
      if (test()) return;
      await page.waitForTimeout(25);
    }
    assert.fail("Timed out waiting for " + test);
  };
  const send = msg => calls.at(-1).ws.send(JSON.stringify(msg));
  const start = async () => {
    await page.check("#consent");
    await page.click("#start");
  };
  const language = value => page.selectOption("#language", value);
  // Nothing may be clipped or pushed off screen in either language at this width.
  const fits = async () => {
    assert.deepEqual(await page.evaluate(() => {
      const clipped = [];
      if (document.documentElement.scrollWidth > innerWidth) clipped.push("page");
      for (const id of ["language", "welcome", "consent", "start", "chat"]) {
        const box = document.getElementById(id).getBoundingClientRect();
        if (!box.width || box.left < 0 || box.right > innerWidth + 0.5) clipped.push(id);
      }
      for (const node of document.querySelectorAll("#start, #chat")) {
        if (node.scrollWidth > node.clientWidth + 1) clipped.push(node.id + " label");
      }
      return clipped;
    }), []);
    if (process.env.LIVE_SCREENSHOTS) {
      const lang = await page.locator("html").getAttribute("lang");
      await page.screenshot({path: `.browser/live-${lang}-${viewport.width}.png`, fullPage: true});
    }
  };
  // A fresh visit starts in English and names both languages before any interaction.
  assert.equal(await page.inputValue("#language"), "en");
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
  assert.equal(await page.textContent("h1"), "Rebooking hotline");
  assert(await page.isVisible("#welcome"));
  assert.equal(await page.textContent("#welcome"),
    "I’m SpreeAir’s AI assistant. You can speak or type in English or German.");
  assert.match(await page.textContent("#privacy"), /processes and stores/);
  assert.equal(await page.getAttribute("#chatInput", "aria-label"), "Message");
  await fits();
  await language("de");
  assert.equal(await page.textContent("h1"), "Umbuchungs-Hotline");
  assert.match(await page.textContent("#welcome"), /auf Deutsch oder Englisch sprechen oder schreiben/);
  await fits();
  // An explicit German choice survives a reload. So does an explicit return to English.
  await page.reload();
  assert.equal(await page.inputValue("#language"), "de");
  assert.equal(await page.locator("html").getAttribute("lang"), "de");
  await language("en");
  await page.reload();
  assert.equal(await page.inputValue("#language"), "en");
  await language("de");
  assert(await page.isDisabled("#start"));
  assert.equal(await page.evaluate(() => tracks.length), 0);
  assert.equal(calls.length, 0);
  if (process.env.LIVE_SCREENSHOTS && viewport.width > 500) await page.screenshot({path: ".browser/live.png"});
  await start();
  await wait(() => calls.length === 1);
  const first = calls[0];
  assert.equal(first.ws.url(), root.replace("http:", "ws:") + "api/live/de");
  await page.waitForTimeout(150);
  assert.equal(first.frames.length, 0);
  send({type: "ready", sampleRate: 22050, allowWrites: false});
  await wait(() => first.frames.length >= 5);
  assert(first.frames.every(frame => Buffer.isBuffer(frame) && frame.length === 640));
  assert(first.frames.some(frame => frame.some(byte => byte !== 0)));
  assert.match(await page.textContent("#mode"), /Nur Auskunft/);
  await page.click("#mute");
  await language("en");
  assert.equal(await page.textContent("#mute span"), "Unmute");
  assert.match(await page.textContent("#mode"), /Information only/);
  assert.equal(await page.evaluate(() => tracks[0].enabled), false);
  assert.equal(calls.length, 1);
  assert(!first.closed);
  await page.press("#language", "Escape");
  assert(await page.isVisible("#active"));
  assert(await page.isChecked("#consent"));
  await language("de");
  await page.waitForTimeout(60);
  const count = first.frames.length;
  await page.waitForTimeout(150);
  assert.equal(first.frames.length, count);
  await page.click("#mute");
  await wait(() => first.frames.length > count);
  send({type: "state", state: "thinking"});
  send({type: "transcript", role: "user", text: "Mein Flug wurde gestrichen."});
  const tool = (name, status, text, outcome) => send({type: "tool", name, status, text, outcome});
  tool("fluege", "started", "Freie Ersatzflüge");
  tool("suche", "started", "Namenssuche");
  await page.locator(".tool.pending").nth(1).waitFor();
  tool("suche", "error", "Namenssuche", "hotel");
  tool("fluege", "success", "Freie Ersatzflüge", "umbuchung");
  send({type: "transcript", role: "assistant", text: "Gern. <b>Wohin</b> möchten Sie fliegen?"});
  await page.waitForSelector("#transcript .entry:not(.you) p");
  assert.deepEqual(await page.locator(".tool").allTextContents(), ["Freie Ersatzflüge", "Namenssuche · Fehler"]);
  assert.equal(await page.locator(".tool.pending, .tool.verified").count(), 0);
  assert.equal(await page.locator("#transcript b").count(), 0);
  await language("en");
  assert.equal(await page.textContent(".you .name"), "You");
  assert.equal(await page.textContent(".you p"), "Mein Flug wurde gestrichen.");
  assert.deepEqual(await page.locator(".tool").allTextContents(), ["Alternative flights", "Name search · Error"]);
  await language("de");
  assert.match(await page.textContent("#status"), /Moment/);
  const packet = Buffer.alloc(44100);
  packet.writeInt16LE(-8192);
  first.ws.send(packet);
  first.ws.send(packet);
  await page.waitForFunction(() => audio.length === 2);
  assert.deepEqual(await page.evaluate(() => [audio[0].buffer.sampleRate, audio[0].buffer.getChannelData(0)[0]]), [22050, -0.25]);
  assert.match(await page.textContent("#status"), /spricht/);
  send({type: "clear"});
  await page.waitForFunction(() => audio.every(source => source.onended === null));
  assert.match(await page.textContent("#status"), /höre zu/);
  if (process.env.LIVE_SCREENSHOTS && viewport.width > 500) await page.screenshot({path: ".browser/live-active.png"});
  if (process.env.LIVE_SCREENSHOTS && viewport.width < 500) {
    await page.screenshot({path: ".browser/live-mobile.png", fullPage:true});
  }
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.click("#hangup");
  await wait(() => first.closed);
  assert(await page.evaluate(() => tracks[0].readyState === "ended"));
  assert(await page.isDisabled("#start"));
  await start();
  await wait(() => calls.length === 2);
  send({type:"ready", sampleRate:24000, allowWrites:true});
  await page.waitForSelector("#mute:enabled");
  assert.match(await page.textContent("#mode"), /geändert/);
  assert.equal(await page.textContent("#transcript"), "");
  const confirm = (status, outcome) => tool("bestaetigen", status, "Entscheidung zum Vorschlag", outcome);
  confirm("error", "hotel");
  confirm("success");
  confirm("success", "constructor");
  confirm("started", "hotel");
  await page.waitForSelector(".tool.pending");
  assert.equal(await page.locator(".verified").count(), 0);
  confirm("success", "hotel");
  for (const outcome of ["umbuchung", "bahn-gutschein", "rueckruf"]) {
    confirm("started");
    confirm("success", outcome);
  }
  await page.locator(".verified").nth(3).waitFor();
  assert.equal(await page.locator(".tool").count(), 7);
  assert.deepEqual(await page.locator(".verified").allTextContents(), [
    "✓ Hotelgutschein ausgestellt", "✓ Flug umgebucht", "✓ Bahn-Gutschein ausgestellt", "✓ Rückruf angefordert",
  ]);
  confirm("started", "lounge");
  await page.waitForSelector(".tool.pending");
  assert.equal(await page.locator(".verified").count(), 4);
  confirm("success", "lounge");
  await page.locator(".verified").nth(4).waitFor();
  assert.equal(await page.locator(".verified").last().textContent(), "✓ Lounge-Zugang bestätigt");
  await language("en");
  assert.deepEqual(await page.locator(".verified").allTextContents(), [
    "✓ Hotel voucher issued", "✓ Flight rebooked", "✓ Train voucher issued", "✓ Callback requested",
    "✓ Lounge access confirmed",
  ]);
  assert.equal(await page.locator(".tool").count(), 8);
  confirm("started");
  tool("bestaetigen", "processing", "In Bearbeitung · Bestätigung steht noch aus");
  await page.getByText("Processing · Awaiting final confirmation", {exact:true}).waitFor();
  assert.equal(await page.locator(".tool").last().getAttribute("class"), "tool");
  assert.equal(await page.locator(".verified").count(), 5);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await language("de");
  assert.equal(await page.locator(".tool").last().textContent(), "In Bearbeitung · Bestätigung steht noch aus");
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  confirm("success", "umbuchung");
  await page.locator(".verified").nth(5).waitFor();
  assert.equal(await page.locator(".tool").count(), 9);
  assert.equal(await page.locator(".tool").last().textContent(), "✓ Flug umgebucht");
  assert.equal(await page.getByText("In Bearbeitung · Bestätigung steht noch aus").count(), 0);
  calls[1].ws.send(Buffer.alloc(4800));
  send({type:"end"});
  await page.waitForSelector("#setup");
  assert(await page.evaluate(() => audio.at(-1).buffer.sampleRate === 24000));
  await start();
  await wait(() => calls.length === 3);
  send({type:"error", message:"Alle Leitungen sind belegt. Bitte gleich erneut versuchen."});
  await page.waitForSelector("#fault:not(:empty)");
  assert.match(await page.textContent("#fault"), /belegt/);
  await language("en");
  assert.match(await page.textContent("#fault"), /All lines are busy/);
  assert.equal(await page.textContent("#status"), "Disconnected");
  await language("de");
  await page.evaluate(() => { window.deny = true; });
  await start();
  await page.waitForSelector("#fault:not(:empty)");
  assert.match(await page.textContent("#fault"), /Mikrofon/);
  await page.evaluate(() => { window.deny = false; window.delay = true; });
  await start();
  await page.waitForFunction(() => !!window.release);
  await page.click("#hangup");
  await page.evaluate(() => window.release());
  await page.waitForFunction(() => tracks.every(t => t.readyState === "ended"));
  assert.equal(calls.length, 3);
  const before = await page.evaluate(() => tracks.length);
  assert(await page.isDisabled("#chat"));
  await page.check("#consent");
  await page.click("#chat");
  await wait(() => calls.length === 4);
  const chat = calls.at(-1);
  const messages = () => chat.frames.map(frame => JSON.parse(frame)).filter(m => !m.typing);
  assert.equal(chat.ws.url(), root.replace("http:", "ws:") + "api/chat/de");
  assert(await page.isDisabled("#chatInput"));
  assert(await page.isHidden("#mute"));
  send({type:"ready", allowWrites:true});
  await page.waitForSelector("#chatInput:enabled");
  await page.fill("#chatInput", "Was ist am BER los?");
  await page.press("#chatInput", "Enter");
  await wait(() => messages().length === 1);
  assert.deepEqual(messages()[0], {text:"Was ist am BER los?", replyTo:""});
  send({type:"transcript", role:"user", text:"Was ist am BER los?"});
  tool("lage", "success", "Meldungen vom BER");
  send({type:"transcript", role:"assistant", id:"answer", text:"Wie kann ich Ihnen helfen?"});
  await page.waitForSelector("#transcript .entry:not(.you)");
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.equal(await page.evaluate(() => tracks.length), before);
  tool("suche", "paused", "SpreeAir ausgelastet. Suche pausiert");
  await page.getByText("SpreeAir ausgelastet. Suche pausiert", {exact: true}).waitFor();
  assert.equal(await page.locator(".tool.failed, .tool.verified").count(), 0);
  await page.fill("#chatInput", "Welche Flüge gibt es?");
  await language("en");
  assert.equal(await page.locator(".tool").last().textContent(), "SpreeAir is busy. Search paused");
  assert.equal(await page.inputValue("#chatInput"), "Welche Flüge gibt es?");
  assert.equal(await page.textContent("#hangup span"), "End chat");
  assert.equal(await page.textContent("#status"), "Chat active");
  assert(await page.isChecked("#consent"));
  assert(!chat.closed);
  assert.equal(calls.length, 4);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.click("#sendChat");
  await wait(() => messages().length === 2);
  assert.deepEqual(messages()[1], {text:"Welche Flüge gibt es?", replyTo:"answer"});
  assert(await page.isDisabled("#sendChat"));
  confirm("started");
  tool("bestaetigen", "processing", "In Bearbeitung · Bestätigung steht noch aus");
  send({type:"transcript", role:"assistant", interim:true, text:"Your booking is being processed. One moment, please."});
  await page.getByText("Your booking is being processed. One moment, please.", {exact:true}).waitFor();
  assert.equal(await page.locator(".tool").last().textContent(), "Processing · Awaiting final confirmation");
  assert.equal(await page.textContent("#status"), "One moment");
  const countBefore = await page.locator(".tool").count();
  tool("bestaetigen", "unconfirmed", "Noch unbestätigt · Prüfung durch Mitarbeiter möglich");
  await page.getByText("Still unconfirmed · Human review available", {exact:true}).waitFor();
  assert.equal(await page.locator(".tool").count(), countBefore);
  assert.equal(await page.locator(".failed, .verified").count(), 0);
  assert.equal(messages().length, 2);
  await page.fill("#chatInput", "Keep this draft");
  send({type: "idle"});
  await page.waitForSelector("#resume");
  await wait(() => chat.closed);
  assert.equal(await page.textContent("#status"), "Paused");
  assert.equal(await page.inputValue("#chatInput"), "Keep this draft");
  await page.click("#resume");
  await wait(() => calls.length === 5);
  assert.match(calls.at(-1).ws.url(), /\/api\/chat\/en\/resume$/);
  send({type: "error", message: "Alle Leitungen sind belegt. Bitte gleich erneut versuchen."});
  await page.waitForSelector("#resume");
  assert.equal(await page.inputValue("#chatInput"), "Keep this draft");
  assert.match(await page.textContent("#fault"), /All lines are busy/);
  assert.equal(calls.at(-1).frames.length, 0);
  await page.click("#hangup");
  await wait(() => chat.closed);
  assert.equal(await page.textContent("#status"), "Chat ended");
  await language("de");
  assert.equal(await page.textContent("#status"), "Chat beendet");
  assert(await page.isHidden("#chatForm"));
  assert(await page.isDisabled("#chat"));
  assert.equal(await page.evaluate(() => tracks.length), before);
  console.log("Chat passed without microphone access");
  await page.close();
  assert.deepEqual(errors, []);
  console.log("Live call passed: consent, synthetic audio, mute, transcript, verified outcomes, interruption, hangup and errors");
}

// English is the default even when the browser refuses storage. Switching language
// is interface only: it keeps the draft and the session and sends nothing.
async function englishWithoutStorage(browser) {
  const page = await browser.newPage({viewport: {width: 420, height: 800}});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const root = "http://127.0.0.1:" + server.address().port + "/demo/";
  const calls = [];
  await page.routeWebSocket("**", ws => {
    const call = {ws, frames: [], closed: false};
    calls.push(call);
    ws.onMessage(packet => call.frames.push(packet));
    ws.onClose(() => { call.closed = true; });
  });
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      get() { throw new DOMException("Storage is disabled", "SecurityError"); },
    });
  });
  await page.goto(root + "live");
  assert.equal(await page.inputValue("#language"), "en");
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
  assert.match(await page.textContent("#welcome"), /English or German/);
  await page.selectOption("#language", "de");
  assert.equal(await page.textContent("h1"), "Umbuchungs-Hotline");
  await page.reload();
  assert.equal(await page.inputValue("#language"), "en");

  await page.check("#consent");
  await page.click("#chat");
  for (let n = 0; n < 120 && !calls.length; n++) await page.waitForTimeout(25);
  const chat = calls[0];
  assert.equal(chat.ws.url(), root.replace("http:", "ws:") + "api/chat/en");
  chat.ws.send(JSON.stringify({type: "ready", allowWrites: true}));
  const welcome = "I’m SpreeAir’s AI assistant. You can type in English or German. How can I help?";
  chat.ws.send(JSON.stringify({type: "transcript", role: "assistant", text: welcome}));
  await page.getByText(welcome, {exact: true}).waitFor();
  await page.waitForSelector("#chatInput:enabled");
  await page.fill("#chatInput", "Yes, please");
  await page.selectOption("#language", "de");
  assert.equal(await page.inputValue("#chatInput"), "Yes, please");
  assert.equal(await page.textContent("#status"), "Chat aktiv");
  assert(await page.isVisible("#language"));
  await page.getByText(welcome, {exact: true}).waitFor();
  await page.selectOption("#language", "en");
  await page.waitForTimeout(100);
  assert.deepEqual(chat.frames.map(frame => JSON.parse(frame)), [{typing: true}]);
  assert(!chat.closed);
  assert.equal(calls.length, 1);
  await page.close();
  assert.deepEqual(errors, []);
  console.log("English default without storage passed: greeting route, draft and session kept");
}

// The status panel mirrors hotline progress. Only a verified outcome earns a check mark.
async function bookingStatus(browser, width) {
  const page = await browser.newPage({viewport: {width, height: 820}});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  const calls = [];
  await page.routeWebSocket("**", ws => { calls.push(ws); });
  await page.goto("http://127.0.0.1:" + server.address().port + "/demo/live");
  assert(await page.isHidden("#booking"));
  await page.check("#consent");
  await page.click("#chat");
  for (let n = 0; n < 120 && !calls.length; n++) await page.waitForTimeout(25);
  const send = msg => calls[0].send(JSON.stringify(msg));
  const tool = (name, status, text, outcome) => send({type: "tool", name, status, text, outcome});
  const row = id => page.textContent("#" + id);
  const settled = async (id, text) => {
    await page.waitForFunction(([i, t]) => document.getElementById(i).textContent === t, [id, text]);
  };
  send({type: "ready", allowWrites: true});
  await page.waitForSelector("#booking:not([hidden])");
  assert.deepEqual(await page.$$eval("#booking dd", nodes => nodes.map(n => n.textContent)), ["–", "–", "–", "–"]);
  tool("suche", "started", "Namenssuche");
  await settled("bookIdentity", "Checking");
  tool("suche", "success", "Geburtsjahr benötigt");
  await settled("bookIdentity", "Detail needed");
  tool("verifiziere", "success", "Wohnort zur Prüfung benötigt");
  await page.waitForTimeout(50);
  assert.equal(await row("bookIdentity"), "Detail needed");
  tool("verifiziere", "success", "Identitätsprüfung abgeschlossen");
  await settled("bookIdentity", "✓ Verified");
  tool("fluege", "success", "Freie Ersatzflüge abgeschlossen");
  await settled("bookFlights", "Checked");
  tool("vorbereiten", "success", "Zustimmung ausstehend");
  await settled("bookOffer", "Waiting for your yes");
  assert.equal(await row("bookResult"), "–");
  tool("bestaetigen", "input", "Nicht bestätigt");
  await settled("bookOffer", "Not confirmed");
  await settled("bookResult", "No change");
  assert.equal(await page.locator("#booking [data-tone=verified]").count(), 1);
  tool("vorbereiten", "success", "Zustimmung ausstehend");
  await settled("bookOffer", "Waiting for your yes");
  tool("bestaetigen", "processing", "In Bearbeitung · Bestätigung steht noch aus");
  await settled("bookResult", "Processing");
  assert.equal(await page.locator("#booking [data-tone=verified]").count(), 1);
  tool("bestaetigen", "unconfirmed", "Noch unbestätigt · Prüfung durch Mitarbeiter möglich");
  await settled("bookResult", "Still unconfirmed");
  tool("bestaetigen", "success", "Änderung von SpreeAir bestätigt", "bahn-gutschein");
  await settled("bookResult", "✓ Train voucher issued");
  await page.selectOption("#language", "de");
  assert.equal(await row("bookResult"), "✓ Bahn-Gutschein ausgestellt");
  assert.equal(await row("bookIdentity"), "✓ Verifiziert");
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.env.LIVE_SCREENSHOTS) await page.screenshot({path: `.browser/booking-${width}.png`, fullPage: true});
  await page.click("#hangup");
  await page.check("#consent");
  await page.click("#chat");
  for (let n = 0; n < 120 && calls.length < 2; n++) await page.waitForTimeout(25);
  assert.deepEqual(await page.$$eval("#booking dd", nodes => nodes.map(n => n.textContent)), ["–", "–", "–", "–"]);
  await page.close();
  assert.deepEqual(errors, []);
  console.log("Booking status passed at", width, "px");
}

(async () => {
  const browser = await chromium.launch();
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    await englishWithoutStorage(browser);
    for (const width of [1280, 360]) await bookingStatus(browser, width);
    for (const viewport of [{width:1280, height:840}, {width:420, height:800},
                            {width:360, height:780}, {width:320, height:700}]) {
      console.log("Checking both languages at", viewport.width, "px");
      await exercise(browser, viewport);
    }
  } finally { server.close(); await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
