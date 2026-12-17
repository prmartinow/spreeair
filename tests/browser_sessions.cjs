// The only server is a temporary local test fixture. No external accounts.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const root = "https://hotline.test/live/";

async function signIn(page, lang, disabled = false) {
  page.setDefaultTimeout(6000);
  if (disabled) await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      get() { throw new DOMException("Storage disabled", "SecurityError"); },
    });
  });
  const response = await page.goto(root);
  assert.match(response.headers()["content-security-policy"], /frame-ancestors 'none'/);
  assert.equal(await page.inputValue("#language"), "en");
  if (!disabled) await page.selectOption("#language", lang);
  const width = page.viewportSize().width;
  const fits = async selectors => {
    const clipped = await page.evaluate(list => list.filter(selector => {
      const node = document.querySelector(selector);
      const box = node.getBoundingClientRect();
      return !box.width || box.left < 0 || box.right > innerWidth + 1 ||
        document.documentElement.scrollWidth > innerWidth;
    }), selectors);
    assert.deepEqual(clipped, []);
  };
  await fits(["#language", "#code", "form button"]);
  if (process.env.LIVE_SCREENSHOTS && !disabled) {
    await page.screenshot({path: `.browser/login-${lang}-${width}.png`, fullPage: true});
  }
  await page.fill("#code", process.env.FIXTURE_CODE);
  await Promise.all([page.waitForNavigation({waitUntil: "load"}), page.click("form button")]);
  await page.waitForSelector("#welcome");
  assert.equal(await page.inputValue("#language"), lang);
  await page.reload();
  await page.waitForSelector("#welcome");
  assert.equal(await page.inputValue("#language"), lang);
  await fits(["#language", "#welcome", "#start", "#chat", "#consent"]);
}

async function languages(browser) {
  for (const width of [320, 360, 420, 1280]) {
    for (const lang of ["en", "de"]) {
      const page = await browser.newPage({viewport: {width, height: 800}});
      await signIn(page, lang);
      await page.close();
    }
  }
  const page = await browser.newPage();
  await signIn(page, "en", true);
  await page.close();
}

(async () => {
  const port = Number(process.argv[2]);
  assert(Number.isInteger(port) && port > 0 && port < 65536);
  const browser = await chromium.launch({args: [
    "--no-proxy-server", "--ignore-certificate-errors",
    `--host-resolver-rules=MAP hotline.test 127.0.0.1:${port}, MAP * ~NOTFOUND`,
  ]});
  try {
    if (process.argv[3] === "language") await languages(browser);
    else await simultaneous(browser, process.argv[3]);
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });


async function caller(browser, chat) {
  const page = await browser.newPage({viewport: {width: 360, height: 800}});
  await page.addInitScript(() => {
    window.played = 0;
    const play = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args) {
      window.played++;
      return play.apply(this, args);
    };
    navigator.mediaDevices.getUserMedia = async () => {
      const ctx = new AudioContext({sampleRate: 16000});
      const stream = ctx.createMediaStreamDestination();
      const mic = window.mic = ctx.createConstantSource();
      mic.offset.value = 0;
      mic.connect(stream);
      mic.start();
      window.track = stream.stream.getAudioTracks()[0];
      return stream.stream;
    };
  });
  await signIn(page, "en");
  await page.check("#consent");
  await page.click(chat ? "#chat" : "#start");
  await page.waitForSelector(chat ? "#chatInput:enabled" : "#mute:enabled");
  const history = () => page.innerText("#transcript");
  const hear = async reply => {
    try {
      await page.locator("#transcript").getByText(reply, {exact: true}).first().waitFor();
    } catch (error) {
      console.error("Expected", reply, "received", await history(), await page.innerText("#fault"));
      throw error;
    }
  };
  const say = async text => {
    if (chat) {
      await page.fill("#chatInput", text);
      await page.click("#sendChat");
    } else {
      const inputs = ["Klara Müller", "1971", "Leipzig", "Bremen", "Train please", "Yes, please", "SPR 21", "Help"];
      const marker = inputs.indexOf(text) + 1;
      assert(marker);
      await page.evaluate(n => { mic.offset.value = n / 16; }, marker);
    }
  };
  const turn = async (input, response) => {
    await say(input);
    await hear(response);
    await page.waitForTimeout(300);
  };
  return {page, say, hear, turn, history};
}

async function simultaneous(browser, scenario) {
  const a = await caller(browser, false);
  const b = await caller(browser, !["voices", "question"].includes(scenario));
  const both = (fn) => Promise.all([fn(a), fn(b)]);
  if (scenario === "question") {
    // One caller is mid-conversation. The other only heard the opening greeting.
    await a.turn("Help", "I can look into that. What is your full name?");
    await a.page.evaluate(() => { mic.offset.value = 0; });
    await both(c => c.page.waitForSelector("#resume:visible", {timeout: 12500}));
    await both(c => c.page.click("#resume"));
    await both(c => c.page.waitForSelector("#mute:enabled"));
    await both(c => c.turn("Klara Müller", "Birth year?"));
    await both(c => c.page.click("#hangup"));
    return;
  }
  await both(c => c.turn("Klara Müller", "Birth year?"));
  await both(c => c.turn("1971", "Your town?"));
  await both(async c => assert.doesNotMatch(await c.history(), /Leipzig|Bremen|SPR 21|P-[12]/));
  if (scenario === "tie") {
    await both(c => c.turn("Leipzig", "Original flight?"));
    await both(c => c.turn("SPR 21", "Human review available"));
    await both(async c => assert.doesNotMatch(await c.history(), /Verified passenger|B-\d/));
    return;
  }
  await b.turn(scenario === "pending" ? "Leipzig" : "Bremen", "Verified passenger");
  assert.doesNotMatch(await a.history(), /Verified passenger|Bremen/);
  await a.turn("Leipzig", "Verified passenger");
  const question = "Shall I issue a train voucher to Munich instead of a flight?";
  await both(c => c.turn("Train please", question));
  if (scenario === "idle") {
    const started = Date.now();
    // Reset the synthetic microphone to silence. Frames keep flowing.
    await a.page.evaluate(() => { mic.offset.value = 0; });
    await b.page.waitForTimeout(2200);
    await b.page.fill("#chatInput", "Yes, please");
    const paused = c => c.page.waitForSelector("#resume:visible", {timeout: 12500});
    await paused(a);
    assert(Date.now() - started >= 9250 && Date.now() - started < 11500);
    assert.equal(await a.page.evaluate(() => track.readyState), "ended");
    assert.equal(await b.page.isVisible("#resume"), false);
    await paused(b);
    assert(Date.now() - started >= 11800);
    assert.equal(await b.page.inputValue("#chatInput"), "Yes, please");
    assert(await b.page.isDisabled("#sendChat"));
    await b.page.selectOption("#language", "de");
    const previous = await b.history();
    assert.equal(await b.page.innerText("#resume"), "Fortsetzen");
    await both(c => c.page.click("#resume"));
    await a.page.waitForSelector("#mute:enabled");
    assert.equal(await a.page.evaluate(() => track.readyState), "live");
    await b.page.waitForSelector("#chatInput:enabled");
    assert.equal(await b.page.inputValue("#chatInput"), "Yes, please");
    assert((await b.history()).includes(question));
    assert.equal(await b.history(), previous);
    assert.equal(await b.page.innerText("#bookOffer"), "–");
    // Neither the draft nor a later yes can approve the old session's offer.
    await b.page.click("#sendChat");
    await b.hear("Human review available");
    await both(c => c.page.click("#hangup"));
    return;
  }
  await a.say("Yes, please");
  if (scenario === "pending") {
    await a.page.locator("#transcript").getByText(/Processing/).first().waitFor();
    await b.say("Yes, please");
    await b.page.locator("#transcript").getByText(/Decision on offer/).first().waitFor();
    await a.page.click("#hangup");
    await b.hear("Human review available");
    const again = await caller(browser, false);
    await again.turn("Klara Müller", "Birth year?");
    await again.turn("1971", "Your town?");
    await again.turn("Leipzig", "Verified passenger");
    await again.turn("Train please", "Human review available");
    assert.doesNotMatch(await again.history(), /B-\d|Shall I issue/);
    return;
  }
  await b.say("Yes, please");
  await Promise.all([a.hear("B-101"), b.hear("B-202")]);
  assert.doesNotMatch(await a.history(), /Bremen|B-202|P-2/);
  assert.doesNotMatch(await b.history(), /Leipzig|B-101|P-1/);
  assert(await a.page.evaluate(() => played > 0));
  assert.equal(await b.page.evaluate(() => played > 0), scenario === "voices");
}
