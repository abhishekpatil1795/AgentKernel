/**
 * Headless UI logic smoke test, NOT a browser or visual test.
 *
 * Runs the real dashboard JS with a minimal DOM test double against a running
 * AgentKernel API + worker. Creates a unique synthetic tenant and leaves its
 * recorded test data; use a disposable database.
 *
 *   BASE_URL=http://127.0.0.1:8000 node tests/ui-smoke.cjs
 *
 * See docs/ui-smoke-results.md for the complete reproducible setup.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { randomUUID, webcrypto } = require("node:crypto");
const base = new URL(process.env.BASE_URL || "http://127.0.0.1:8000");
if (!["http:", "https:"].includes(base.protocol)) throw new Error("BASE_URL must be an HTTP(S) URL.");
const organization = "UI Smoke " + randomUUID().slice(0, 12);
const ownerPassword = "smoke-owner-" + randomUUID();
const approverPassword = "smoke-approver-" + randomUUID();
if (typeof fetch !== "function") throw new Error("Use Node.js 18+ (native fetch required).");

/** Minimal event/query behavior for executing dashboard application logic. */
class Element {
  constructor() {
    this.dataset = {};
    this.listeners = {};
    this.classList = { toggle: () => false, remove: () => {}, add: () => {} };
    this.children = new Map();
    this.open = false;
    this.value = "";
    this.formData = {};
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  querySelector(selector) {
    if (!this.children.has(selector)) this.children.set(selector, new Element());
    return this.children.get(selector);
  }
  querySelectorAll() { return []; }
  append() {}
  remove() {}
  reset() {}
  focus() {}
  setAttribute() {}
  contains() { return false; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}
const document = new Element();
document.documentElement = new Element();
document.documentElement.dataset.theme = "dark";
document.createElement = () => new Element();
const storage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
class FormDataDouble {
  constructor(form) { this.data = form.formData; }
  get(name) { return this.data[name] ?? null; }
  getAll(name) {
    return Array.isArray(this.data[name]) ? this.data[name] : [this.data[name]];
  }
  [Symbol.iterator]() { return Object.entries(this.data)[Symbol.iterator](); }
}
const context = vm.createContext({
  document,
  window: { crypto: webcrypto },
  crypto: webcrypto,
  console,
  sessionStorage: storage,
  localStorage: storage,
  FormData: FormDataDouble,
  // Automatic UI polling/toast expirations are intentionally disabled.
  setInterval: () => {},
  setTimeout: () => {},
  fetch: (relativePath, options) => fetch(new URL(relativePath, base), options),
  assert,
  organization,
  ownerPassword,
  approverPassword,
  issueInvitation: reference => require("node:child_process").execFileSync(
    process.env.TEST_PYTHON || "python", ["-m","agentkernel.invite",reference],
    {encoding:"utf8",env:{...process.env,DATABASE_URL:""}}
  ).trim(),
  sleep: ms => new Promise(resolve => setTimeout(resolve, ms))
});
const dashboard = fs.readFileSync(path.resolve(__dirname, "../agentkernel/static/app.js"), "utf8");
async function main() {
  console.log("Testing dashboard logic against", base.origin, "with a new synthetic tenant.");
  vm.runInContext(dashboard, context, { filename: "app.js" });
  await vm.runInContext(`(async () => {
    async function submitDialog(fields) {
      const form = $("#dialog-form");
      form.formData = fields;
      await form.listeners.submit({ preventDefault() {}, currentTarget: form });
      const error = form.querySelector(".form-error");
      assert.equal(error.hidden, true, error.textContent || "Dialog submit error");
    }
    async function waitForRun(id, expected) {
      for (let i = 0; i < 100; i++) {
        const run = await api("/runs/" + id);
        if (run.status === expected) return run;
        await sleep(100);
      }
      const run = await api("/runs/" + id);
      assert.equal(run.status, expected, "Run did not reach expected status; confirm the worker is active.");
      return run;
    }
    const registered = await api("/auth/register", {
      method: "POST", auth: false,
      body: { organization, username: "smoke-owner", password: ownerPassword }
    });
    saveSession({ ...registered, organization, username: "smoke-owner" });
    await health();
    assert.equal($("#health-label").textContent, "API ready");

    demo();
    await submitDialog({ confirm: "on" });
    const flows = await api("/workflows");
    assert.equal(flows.length, 1);
    await runNew(flows[0].id);
    await submitDialog({ budget: "100", priority: "0" });
    const id = (await api("/runs"))[0].id;
    await waitForRun(id, "WAITING_APPROVAL");

    page = "overview";
    await refresh();
    assert.ok($("#page").innerHTML.includes("Waiting for approval"));
    assert.ok($("#page").innerHTML.includes("Synthetic invoice review"));
    memberNew();
    await submitDialog({ username: "smoke-approver" });
    const reference = $("#dialog-body").innerHTML.match(/<code>([a-f0-9]+)</)[1];
    await api("/auth/accept", {method:"POST", auth:false,
      body:{invitation:issueInvitation(reference),password:approverPassword}});
    const approver = await api("/auth/login", {
      method: "POST", auth: false,
      body: { organization, username: "smoke-approver", password: approverPassword }
    });
    saveSession({ ...approver, organization, username: "smoke-approver" });

    page = "approvals";
    await refresh();
    const approval = list("approvals")[0];
    await approvalDetail(approval.id);
    assert.ok($("#dialog-body").innerHTML.includes("Approve action"));
    await handle({
      target: {
        closest: () => ({ dataset: { action: "approval-approve", id: approval.id }, disabled: false })
      }
    });
    const completed = await waitForRun(id, "COMPLETED");
    assert.ok(JSON.stringify(completed).includes("mock-backup"));
    await runDetail(id);
    assert.ok($("#dialog-body").innerHTML.includes("mock-backup"));
    await replay(id);
    assert.ok($("#dialog-body").innerHTML.includes("Recorded execution events only"));
    for (const name of Object.keys(PAGES)) {
      page = name;
      await refresh();
      assert.ok($("#page").innerHTML.includes("<h1>"), "Missing page heading: " + name);
      assert.ok(!$("#page").innerHTML.includes('role="alert"'), "Unexpected API error: " + name);
    }
    page = "runs";
    await refresh();
    runFilter = "COMPLETED";
    renderPage();
    assert.ok($("#page").innerHTML.includes('value="COMPLETED" selected'));
    assert.ok($("#page").innerHTML.includes("1 of 1 workflow runs"));
    saveSession({ ...registered, organization, username: "smoke-owner" });
    page = "policies";
    await refresh();
    policyDrafts.set("finance.record", "deny");
    renderPage();
    assert.ok($("#page").innerHTML.includes('value="deny" selected'));
    await logout();
    assert.equal(session, null);
    assert.equal(policyDrafts.size, 0);
    const revoked = await fetch("/api/v1/dashboard", {headers:{Authorization:"Bearer " + registered.token}});
    assert.equal(revoked.status, 401);
    console.log("PASS: status filter, retained policy draft and server-side logout");
    console.log("PASS: dashboard logic + real API, owner/approver, fallback, replay, all nine page render functions");
  })()`, context);
}
main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
