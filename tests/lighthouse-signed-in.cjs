"use strict";

// Runs Lighthouse against each authenticated application screen. Authentication
// is passed once through the app's one-time, in-page handoff fragment.
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const base = process.env.BASE_URL || "http://localhost:8000";
const screens = ["overview", "agents", "workflows", "runs", "approvals", "policies", "audit", "workers", "settings"];
const lighthouse = require.resolve("lighthouse/cli/index.js");

async function main() {
  const browserPath = process.env.CHROME_PATH || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
  const reportDir = path.join("docs", "lighthouse-signed-in");
  fs.mkdirSync(reportDir, { recursive: true });
  const results = [];

  for (const screen of screens) {
    const organization = `lh-${screen}-${Date.now()}`;
    const response = await fetch(`${base}/api/v1/auth/register`, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ organization, username: "owner", password: `lighthouse-${Date.now()}-test-password` })
    });
    if (!response.ok) throw new Error(`Synthetic account setup failed for ${screen}: HTTP ${response.status}`);
    const session = await response.json();
    const handoff = Buffer.from(JSON.stringify({ ...session, organization, username: "owner" })).toString("hex");
    const tempReport = path.join(os.tmpdir(), `agentkernel-lighthouse-${screen}-${process.pid}.json`);
    const url = `${base}/?screen=${screen}#agentkernel_session=${handoff}`;
    try {
      execFileSync(process.execPath, [lighthouse, url, "--preset=desktop", "--quiet", "--chrome-flags=--headless --no-sandbox --disable-gpu --disable-extensions", "--output=json", `--output-path=${tempReport}`], {
        stdio: ["ignore", "ignore", "pipe"], env: { ...process.env, CHROME_PATH: browserPath }
      });
    } catch (error) {
      const details = String(error.stderr || "").replace(/agentkernel_session=[^\s]+/g, "agentkernel_session=[redacted]").replace(/Command failed:.*/s, "Command failed: [redacted]").trim();
      throw new Error(`Lighthouse run failed for screen: ${screen}${details ? ` (${details})` : ""}`);
    }
    const report = JSON.parse(fs.readFileSync(tempReport, "utf8"));
    const scores = Object.fromEntries(Object.entries(report.categories).map(([name, category]) => [name, Math.round(category.score * 100)]));
    fs.rmSync(tempReport, { force: true });
    results.push({ screen, ...scores });
    console.log(`${screen}: ${Object.entries(scores).map(([name, score]) => `${name}=${score}`).join(" ")}`);
  }
  fs.writeFileSync(path.join(reportDir, "results.json"), JSON.stringify({ generated_at: new Date().toISOString(), viewport: "Lighthouse desktop preset", results }, null, 2) + "\n");
  const failures = results.filter(result => Object.entries(result).some(([key, score]) => key !== "screen" && score < 90));
  console.log(`screens=${results.length} below_90=${failures.length}`);
  if (failures.length) process.exitCode = 1;
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
