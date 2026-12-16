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
    assert.equal(process.argv[3], "language");
    await languages(browser);
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
