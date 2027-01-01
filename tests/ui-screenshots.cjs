"use strict";
const { chromium } = require("playwright");
const AxeBuilder = require("@axe-core/playwright").default;
const fs = require("node:fs");

const base = process.env.BASE_URL || "http://localhost:8000";
const screens = ["overview", "agents", "workflows", "runs", "approvals", "policies", "audit", "workers", "settings"];
const sizes = [{name:"desktop",width:1440,height:900},{name:"mobile",width:390,height:844}];
async function gotoApp(page) {
  for(let attempt=0;attempt<30;attempt++) {
    try { const response=await page.goto(base,{waitUntil:"domcontentloaded",timeout:2000}); if(response?.status()===200) return; }
    catch {}
    await page.waitForTimeout(500);
  }
  throw new Error("App did not return HTTP 200 after container startup");
}

async function main() {
  fs.mkdirSync("docs/ui-screenshots", { recursive:true });
  const browser = await chromium.launch({headless:true});
  let violations = 0;
  try {
    for (const size of sizes) for (const theme of ["light","dark"]) {
      const context = await browser.newContext({viewport:{width:size.width,height:size.height}});
      const page = await context.newPage();
      await gotoApp(page);
      await page.locator("#register-mode").click();
      await page.locator("#organization").fill("UI Capture "+Date.now()+" "+size.name+theme);
      await page.locator("#username").fill("owner");
      await page.locator("#password").fill("ui-capture-password-2027");
      await page.locator("#auth-submit").click();
      await page.locator("#app-screen").waitFor({state:"visible",timeout:15000});
      if(theme==="dark") await page.locator("#app-screen [data-action=theme]").click();
      for(const screen of screens){
        if(size.name==="mobile") await page.locator("[data-action=menu]").click();
        await page.locator(`[data-page="${screen}"]`).click();
        await page.waitForFunction(()=>!document.querySelector("#page .loading"));
        await page.waitForTimeout(100);
        const label=`${screen}-${size.name}-${theme}`;
        const scan=await new AxeBuilder({page}).analyze();
        violations+=scan.violations.length;
        if(scan.violations.length) console.log(JSON.stringify({screen,size:size.name,theme,violations:scan.violations.map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))}));
        await page.screenshot({path:`docs/ui-screenshots/${label}.png`,fullPage:true});
      }
      await context.close();
    }
  } finally { await browser.close(); }
  console.log(`screens=${screens.length*4} axe_violations=${violations}`);
  if(violations) process.exitCode=1;
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
