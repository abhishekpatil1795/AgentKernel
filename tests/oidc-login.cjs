"use strict";
const { chromium } = require("playwright");

const base = process.env.BASE_URL || "http://localhost:8000";
const username = process.env.OIDC_TEST_USERNAME || "oidc-approver";
const password = process.env.OIDC_TEST_PASSWORD || "local-development-only";

async function main() {
  const browser = await chromium.launch({headless:true});
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    let callbackUrl="";
    page.on("response",response=>{if(response.url().includes("/api/v1/auth/oidc/callback")) callbackUrl=response.url();});
    let started=false;
    for(let attempt=0;attempt<30;attempt++) {
      try { await page.goto(base+"/api/v1/auth/oidc/start",{waitUntil:"domcontentloaded",timeout:2000}); started=true; break; }
      catch { await page.waitForTimeout(500); }
    }
    if(!started) throw new Error("AgentKernel API did not become reachable");
    if(!page.url().includes("/realms/agentkernel/")) throw new Error("OIDC start did not redirect to the local realm");
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password);
    await page.locator("#kc-login").click();
    if(await page.locator("#firstName").count()) {
      await page.locator("#firstName").fill("OIDC");
      await page.locator("#lastName").fill("Approver");
      if(await page.locator("#email").count()) await page.locator("#email").fill("oidc-approver@localhost.invalid");
      await page.locator("input[type=submit],button[type=submit]").first().click();
    }
    await page.waitForURL(base+"/",{timeout:20000});
    await page.locator("#app-screen").waitFor({state:"visible"});
    const identity=await page.request.get(base+"/api/v1/auth/session");
    const session=await identity.json();
    if(session.token || !session.user_id || !session.tenant_id) throw new Error("Invalid browser identity");
    const response=await page.request.get(base+"/api/v1/agents");
    if(!response.ok()) throw new Error("OIDC session API check returned HTTP "+response.status());
    const replay=await page.request.get(callbackUrl);
    if(replay.status()!==401) throw new Error("OIDC callback state was not consumed after use");
    console.log("PASS Keycloak authorization, callback validation, tenant mapping, and API session");
    await context.close();
  } finally { await browser.close(); }
}
main().catch(error=>{console.error(error.message);process.exitCode=1;});
