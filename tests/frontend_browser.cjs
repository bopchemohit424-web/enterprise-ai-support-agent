// Run against a freshly seeded local demo database with the ONNX worker enabled.
const assert = require("node:assert/strict");
const {join} = require("node:path");
const {chromium} = require(process.env.RELAY_PLAYWRIGHT || "playwright-core");

const base = process.env.RELAY_TEST_URL || "http://127.0.0.1:8000";
const password = process.env.RELAY_DEMO_PASSWORD;
assert.ok(password, "Set RELAY_DEMO_PASSWORD to the freshly seeded Nova password");
assert.ok(/^http:\/\/127\.0\.0\.1:\d+$/.test(base), "Use a local demo server");

async function signIn(page, value) {
  await page.getByLabel("Email address").fill("nova@example.test");
  await page.getByLabel("Password", {exact: true}).fill(value);
  await page.getByRole("button", {name: "Sign in", exact: true}).click();
}

async function send(page, text) {
  await page.getByRole("textbox", {name: "Your message"}).fill(text);
  await page.getByRole("button", {name: "Send", exact: true}).click();
}

async function visibleInThread(page, text) {
  await page.getByRole("log").getByText(text, {exact: true}).last().waitFor();
}

async function screenshot(page, filename) {
  if (process.env.RELAY_SCREENSHOTS) await page.screenshot({path: join(process.env.RELAY_SCREENSHOTS, filename)});
}

async function run() {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const desktop = await browser.newPage({viewport: {width: 1440, height: 900}});
    desktop.setDefaultTimeout(45000);
    const errors = [];
    desktop.on("pageerror", error => errors.push(error.message));
    await desktop.goto(base);
    await desktop.getByRole("heading", {name: "How can we help?"}).waitFor();
    await screenshot(desktop, "relay-desktop.png");
    await signIn(desktop, "wrong demo password");
    await desktop.getByRole("alert").waitFor();
    await signIn(desktop, password);
    await desktop.getByRole("button", {name: "Sign out"}).waitFor();
    assert.deepEqual(await desktop.evaluate(() => [localStorage.length, sessionStorage.length, document.cookie]), [0, 0, ""]);

    const ids = [];
    await desktop.route("**/api/v1/conversations/*/turns", async route => {
      if (route.request().method() !== "POST") return route.continue();
      ids.push(route.request().postDataJSON().request_id);
      return ids.length === 1 ? route.abort() : route.continue();
    });
    await send(desktop, "Track DEMO-1001");
    await desktop.getByRole("button", {name: "Retry", exact: true}).click();
    await visibleInThread(desktop, "Order tracking");
    await visibleInThread(desktop, "Delivered");
    assert.equal(ids[0], ids[1]);
    await send(desktop, "And the payment?");
    await visibleInThread(desktop, "Payment status");
    await visibleInThread(desktop, "Captured");
    await send(desktop, "Return DEMO-1001 quantity 1");
    await visibleInThread(desktop, "Refund eligibility");
    await send(desktop, "What is the 30-day return window after delivery?");
    await visibleInThread(desktop, "Policy sources");
    const citation = desktop.getByRole("log").locator("details").first();
    await citation.locator("summary").click();
    assert.match(await citation.innerText(), /30 days|30-day/i);

    await send(desktop, "Cancel DEMO-1002");
    await desktop.getByRole("button", {name: "Review and confirm"}).click();
    const dialog = desktop.getByRole("dialog");
    await dialog.getByRole("button", {name: "Keep order"}).click();
    await send(desktop, "yes");
    await visibleInThread(desktop, "Awaiting confirmation");
    await desktop.getByRole("button", {name: "Review and confirm"}).click();
    const confirmed = desktop.waitForResponse(response => response.url().endsWith("/confirm") && response.request().method() === "POST");
    await dialog.getByRole("button", {name: "Confirm cancellation", exact: true}).click();
    assert.equal((await confirmed).status(), 200);
    await visibleInThread(desktop, "Applied");
    await desktop.reload();
    await signIn(desktop, password);
    await desktop.locator("#history button").first().click();
    await visibleInThread(desktop, "Order tracking");
    await visibleInThread(desktop, "Policy sources");
    await visibleInThread(desktop, "Applied");
    assert.equal(await desktop.getByRole("button", {name: "Review and confirm"}).count(), 0);
    assert.equal(await desktop.locator("#composer").evaluate(form => form.getBoundingClientRect().bottom <= innerHeight), true);
    await screenshot(desktop, "relay-conversation.png");
    await desktop.getByRole("button", {name: "Sign out"}).click();
    await desktop.getByRole("heading", {name: "Sign in"}).waitFor();
    assert.deepEqual(errors, []);

    const mobile = await browser.newPage({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
    await mobile.goto(base);
    await screenshot(mobile, "relay-mobile.png");
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await signIn(mobile, password);
    await mobile.getByRole("button", {name: "Toggle conversation navigation"}).click();
    await mobile.locator("#history button").first().click();
    await visibleInThread(mobile, "Payment status");
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    console.log("Edge passed desktop and mobile login, retry, tracking, payment follow-up, eligibility, ONNX citations, confirmation, and persisted history.");
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
