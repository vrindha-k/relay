import { chromium } from "@playwright/test";
import assert from "node:assert/strict";
const browser = await chromium.launch({ channel: "chrome" });
try {
  const p = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  const errors = [];
  p.on("pageerror", (e) => {
    console.error(e);
    errors.push(e);
  });
  await p.goto("http://localhost:5173");
  p.setDefaultTimeout(10000);
  await p.getByText("Demo mode").waitFor();
  for (const item of await p.locator("nav button").all()) {
    await item.click();
    await p.locator("section").first().waitFor();
    console.log(await p.locator("h1").innerText());
  }
  assert.equal(await p.locator("[name=model]").inputValue(), "demo");
  await p.locator("[name=stream]").check();
  await p.getByText("Send request").click();
  await p.locator("article").filter({ hasText: "tokens" }).waitFor();
  console.log(await p.locator("pre").first().textContent());
  await p.screenshot({ path: "../docs/playground.png" });
  await p.getByText("Overview").click();
  await p.locator("tbody tr").first().waitFor();
  await p.waitForTimeout(800);
  await p.screenshot({ path: "../docs/overview.png", fullPage: true });
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
