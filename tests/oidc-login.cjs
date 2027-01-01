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
    await page.goto(base+"/api/v1/auth/oidc/start",{waitUntil:"domcontentloaded"});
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
    await page.waitForURL("**/api/v1/auth/oidc/callback**",{timeout:20000});
    const session=JSON.parse(await page.locator("body").innerText());
    if(!session.token||!session.user_id||!session.tenant_id) throw new Error("OIDC callback did not issue a complete session");
    const response=await page.request.get(base+"/api/v1/agents",{headers:{Authorization:"Bearer "+session.token}});
    if(!response.ok()) throw new Error("OIDC session API check returned HTTP "+response.status());
    console.log("PASS Keycloak authorization, callback validation, tenant mapping, and API session");
    await context.close();
  } finally { await browser.close(); }
}
main().catch(error=>{console.error(error.message);process.exitCode=1;});
