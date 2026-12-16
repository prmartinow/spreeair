// Optional browser regression. Chromium receives real synthetic speech via a
// MediaStream. Capture, automatic end of speech, recognition and playback run normally.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");

const hosted = process.env.SPREEAIR_TEST_URL;
const base = new URL(hosted || "http://127.0.0.1:18896/");
if (hosted) {
  assert(base.protocol === "https:" && !base.username && !base.password &&
    !base.search && !base.hash && base.pathname.endsWith("/"), "Expected the HTTPS login page URL");
}

async function signIn(page) {
  // Only test an explicitly selected host, with a disposable code supplied on stdin.
  assert.equal(page.url(), base.href);
  const target = new URL("login", base).href;
  const form = page.locator("form");
  assert.equal(await form.evaluate(f => f.action), target);
  assert.equal(await form.evaluate(f => f.method), "post");
  const code = require("node:fs").readFileSync(0, "utf8").replace(/\r?\n$/, "");
  assert(code && !/[\r\n]/.test(code), "Provide one code on standard input");
  await form.locator("input[name=code]").fill(code);
  const submitted = page.waitForResponse(r => r.url() === target && r.request().method() === "POST");
  await form.locator("button").click();
  assert.equal((await submitted).status(), 303);
}

async function exercise(browser) {
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(24000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", r => { if (!r.ok() && !(hosted && r.status() === 303)) errors.push(String(r.status())); });
  await page.addInitScript(() => {
    window.played = 0;
    window.tracks = [];
    document.addEventListener("playing", () => window.played++, true);
    const Native = window.Audio;
    window.Audio = class extends Native {
      constructor() {
        super();
        this.addEventListener("playing", () => window.played++);
      }
    };
    navigator.mediaDevices.getUserMedia = async () => {
      const ctx = new AudioContext({sampleRate:16000});
      const source = ctx.createBufferSource();
      const out = ctx.createMediaStreamDestination();
      const pcm = new Int16Array(Uint8Array.from(atob(window.pcm), c => c.charCodeAt(0)).buffer);
      source.buffer = ctx.createBuffer(1, pcm.length, 16000);
      source.buffer.getChannelData(0).set(Float32Array.from(pcm, n => n / 32768));
      source.connect(out);
      source.start(ctx.currentTime + 0.3);
      window.tracks.push(...out.stream.getTracks());
      window.context = ctx;
      return out.stream;
    };
  });
  await page.goto(base.href);
  if (hosted) await signIn(page);
  await page.waitForSelector("#quick button");
  const check = async (text, expected, speaker = "slt", auto = false) => {
    const pcm = execFileSync("ffmpeg", ["-v","error","-f","lavfi","-i",
      "flite=text='" + text + "':voice=" + speaker,"-af","adelay=300,apad=pad_dur=0.65",
      "-ar","16000","-ac","1","-f","s16le","-"]);
    await page.evaluate(b => { window.pcm = b; }, pcm.toString("base64"));
    const count = await page.evaluate(() => played);
    const resp = page.waitForResponse(r => r.url().endsWith("/turn"));
    if (auto) {
      await page.check("#automatic");
      await page.waitForFunction(() => document.querySelector("#status").textContent === "Listening");
    } else await page.click("#talk");
    const result = await (await resp).json();
    console.log(text, "→", result.history.at(-2).text, result.phase, result.booking.status, result.offer?.id);
    assert.equal(result.phase, expected);
    await page.waitForFunction(n => window.played > n, count + Number(auto));
    assert(await page.evaluate(() => window.tracks.every(t => t.readyState === "ended")));
    await page.evaluate(() => window.context.close());
    return result;
  };
  const book = () => check("my code is four eight two six", "review");
  await book();
  const aside = await check("yes but what about my bags", "review");
  assert.equal(aside.booking.attempts, 0);
  assert.match(aside.reply, /bags/i);
  const interrupted = await check("yes please", "review");
  assert.equal(interrupted.booking.attempts, 0);
  await page.waitForFunction(() => document.querySelector("#status").textContent === "Ready");
  const ticket = await check("yes please", "complete");
  assert.equal(ticket.booking.receipt, "TK-204");
  await page.click("#restart");
  await book();
  await check("can i have a train voucher", "review", "rms");
  await page.waitForFunction(() => document.querySelector("#status").textContent === "Ready");
  const rail = await check("please confirm voucher", "complete");
  assert.equal(rail.booking.receipt, "RV-4826");
  await page.click("#restart");
  const help = await check("I need a human", "referred", "slt", true);
  assert.equal(await page.isChecked("#automatic"), false);
  assert.ok(help.booking.case_id);
  assert.deepEqual(errors, []);
  if (hosted) {
    await page.context().clearCookies();
    const expired = page.waitForResponse(r => r.url() === new URL("api/calls", base).href);
    await page.click("#restart");
    assert.equal((await expired).status(), 401);
    await page.waitForSelector("form input[name=code]");
    assert.equal(page.url(), base.href);
    console.log("Session removal returned the browser to the entry page");
  }
  console.log("Three audio scenarios passed");
}

(async () => {
  const browser = await chromium.launch();
  try { await exercise(browser); } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
