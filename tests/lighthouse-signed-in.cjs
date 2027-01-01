"use strict";

// Sign in through the browser and reuse that tab for each navigation.
const fs = require("node:fs");
const path = require("node:path");
const puppeteer = require("puppeteer-core");
const { randomUUID } = require("node:crypto");
const base = process.env.BASE_URL || "http://localhost:8000";
const screens = ["overview", "agents", "workflows", "runs", "approvals", "policies", "audit", "workers", "settings"];
async function main() {
  const { startFlow, desktopConfig } = await import("lighthouse");
  const browser = await puppeteer.launch({
    executablePath: process.env.CHROME_PATH || require("playwright").chromium.executablePath(),
    headless: true
  });
  const reportDir = path.join("docs", "lighthouse-signed-in");
  fs.mkdirSync(reportDir, { recursive: true });
  const results = [];
  try {
    const page = await browser.newPage();
    await page.goto(base);
    await page.click("#register-mode");
    await page.type("#organization", "lh-" + randomUUID());
    await page.type("#username", "owner");
    await page.type("#password", randomUUID());
    await page.click("#auth-submit");
    await page.waitForSelector("#app-screen", {visible:true});
    for (const screen of screens) {
      const flow = await startFlow(page, {
        config: desktopConfig, flags: { disableStorageReset: true }
      });
      await flow.navigate(base + "/?screen=" + screen);
      await page.waitForSelector('[data-page="' + screen + '"][aria-current="page"]', {visible:true});
      const report = (await flow.createFlowResult()).steps[0].lhr;
      const scores = Object.fromEntries(Object.entries(report.categories)
        .map(([name, category]) => [name, Math.round(category.score * 100)]));
      results.push({ screen, ...scores });
      console.log(screen, scores);
    }
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(reportDir, "results.json"), JSON.stringify({ generated_at: new Date().toISOString(), viewport: "Lighthouse desktop preset", results }, null, 2) + "\n");
  const failures = results.filter(result => Object.entries(result).some(([key, score]) => key !== "screen" && score < 90));
  console.log(`screens=${results.length} below_90=${failures.length}`);
  if (failures.length) process.exitCode = 1;
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
