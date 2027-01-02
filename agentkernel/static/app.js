"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const API = "/api/v1";
const EFFECTPLANE_ENABLED = document.querySelector("#app-screen")?.dataset.effectplaneEnabled === "true";
const REFUNDS_ENABLED = document.querySelector("#app-screen")?.dataset.refundsEnabled === "true";
const CAPABILITIES = ["model.generate", "document.inspect", "finance.record", "mcp.inspect"];
const PROVIDERS = ["openai", "anthropic", "ollama", "mock-primary", "mock-backup"];
const PAGES = {
  overview: "Overview", agents: "Agents", workflows: "Workflows", runs: "Run history",
  approvals: "Approvals", policies: "Rules", audit: "Activity log", effects: "Unconfirmed actions", workers: "Run services", settings: "Settings",
  ...(REFUNDS_ENABLED ? { refunds: "Refunds" } : {})
};
const DEMO_NODES = [
  { key: "inspect", capability: "document.inspect", args: { text: "Synthetic invoice INV-001 for 100 units. Review for demonstration." }, depends_on: [] },
  { key: "summarize", capability: "model.generate", args: { prompt: "Summarize this synthetic invoice review.", simulate_failure: true }, depends_on: ["inspect"] },
  { key: "record", capability: "finance.record", args: { reference: "INV-001", amount: 100 }, depends_on: ["summarize"] }
];
let session = readSession();
let authMode = "login";
let page = "overview";
let renderedPage = null;
let snapshot = {};
let refreshing = false;
let requestVersion = 0;
let runFilter = 'all';
let refundIdempotencyKey = null;
const policyDrafts = new Map();

function readSession() {
  try {
    const saved = JSON.parse(sessionStorage.getItem("agentkernel-session") || "null");
    return saved && typeof saved.token === "string" ? saved : null;
  } catch { return null; }
}
function saveSession(value) {
  session = value;
  try {
    if (value) sessionStorage.setItem("agentkernel-session", JSON.stringify(value));
    else sessionStorage.removeItem("agentkernel-session");
  } catch { /* Private mode: session remains in memory. */ }
}
function refundKeySaved(value) { try { if (value) sessionStorage.setItem("agentkernel-refund-idempotency-key",value); else sessionStorage.removeItem("agentkernel-refund-idempotency-key"); } catch { /* in-memory key still protects retries in this page */ } }
function readRefundKey() { try { return sessionStorage.getItem("agentkernel-refund-idempotency-key"); } catch { return null; } }
function e(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function value(value) { return value === undefined || value === null ? "—" : e(value); }
function asList(data) { return Array.isArray(data) ? data : Array.isArray(data?.events) ? data.events : []; }
function pretty(data) {
  if (data === null || data === undefined) return "—";
  return typeof data === "string" ? data : JSON.stringify(data, null, 2);
}
function when(date) {
  if (date === undefined || date === null) return "—";
  const converted = new Date(typeof date === "number" && date < 1e12 ? date * 1000 : date);
  return Number.isNaN(+converted) ? String(date) : converted.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}
function shortId(id) {
  const s = String(id ?? "");
  return s.length > 16 ? s.slice(0, 8) + "…" + s.slice(-4) : s || "—";
}
function amount(n) { return typeof n === "number" && Number.isFinite(n) ? n.toLocaleString() : "—"; }
function status(s) {
  const normalized = String(s ?? "unknown").toLowerCase().replace(/[^a-z0-9-]/g, "-");
  return '<span class="status status-' + e(normalized) + '">' + e(normalized.replace(/-/g, " ")) + "</span>";
}
function uuid() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  if (!window.crypto?.getRandomValues) throw new Error("Secure random generation unavailable; open the console through localhost or HTTPS.");
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, x => x.toString(16).padStart(2, "0")).join("");
}
function owner() { return session?.role?.toLowerCase() === "owner"; }
function toast(message, error = false) {
  const element = document.createElement("div");
  element.className = "toast" + (error ? " error" : "");
  element.textContent = String(message);
  $("#toast-region").append(element);
  setTimeout(() => element.remove(), error ? 9500 : 5000);
}
function errorText(detail, fallback) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map(d => [d.loc?.join("."), d.msg].filter(Boolean).join(": ")).join("; ");
  return detail ? JSON.stringify(detail) : fallback;
}
async function api(path, { method = "GET", body, headers = {}, auth = true } = {}) {
  const url = API + path;
  const config = {
    method, headers: { Accept: "application/json", ...headers }, cache: "no-store"
  };
  const requestToken = auth ? session?.token : null;
  if (requestToken) config.headers.Authorization = "Bearer " + requestToken;
  if (body !== undefined) {
    config.headers["Content-Type"] = "application/json";
    config.body = JSON.stringify(body);
  }
  const response = await fetch(url, config);
  if (requestToken && requestToken !== session?.token) throw new Error('Session changed; request discarded.');
  const raw = await response.text();
  if (requestToken && requestToken !== session?.token) throw new Error('Session changed; request discarded.');
  let data;
  try { data = raw ? JSON.parse(raw) : null; } catch { data = raw; }
  if (!response.ok) {
    const detail = data?.errors ? (data.title || "Validation failed") + ": " + data.errors.map(item => item.field + " (" + item.type + ")").join("; ") : (data?.title ?? data?.detail ?? data?.message ?? data);
    const error = new Error(errorText(detail, "HTTP " + response.status));
    error.status = response.status;
    if (response.status === 401 && auth && requestToken === session?.token && session) {
      signOut();
      toast("Session expired. Please sign in again.", true);
    }
    throw error;
  }
  return data;
}
function key(path) { return path.slice(1); }
async function health() {
  try {
    await api("/health/ready", { auth: false });
    $("#health-dot").className = "health-dot ready";
    $("#health-label").textContent = "API ready";
  } catch {
    $("#health-dot").className = "health-dot error";
    $("#health-label").textContent = "API unavailable";
  }
}
function switchTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("agentkernel-theme", next); } catch { /* optional preference */ }
}
function setAuthMode(mode) {
  authMode = mode === "register" ? "register" : "login";
  const registering = authMode === "register";
  $("#auth-title").textContent = registering ? "Create workspace" : "Sign in";
  $("#auth-subtitle").textContent = registering ? "Register an organization and its first owner." : "Use the workspace name and credentials your team knows.";
  $("#auth-submit").textContent = registering ? "Create workspace" : "Sign in";
  $("#password").autocomplete = registering ? "new-password" : "current-password";
  $("#login-mode").classList.toggle("selected", !registering);
  $("#register-mode").classList.toggle("selected", registering);
  $("#login-mode").setAttribute("aria-pressed", String(!registering));
  $("#register-mode").setAttribute("aria-pressed", String(registering));
  $("#auth-error").hidden = true;
}
function showApp() {
  $("#skip-link").setAttribute("href", "#main");
  $("#auth-screen").hidden = true; $("#app-screen").hidden = false;
  $("#organization-label").textContent = session.organization || session.tenant_id || "Workspace";
  $("#role-label").textContent = session.role ? session.role[0].toUpperCase() + session.role.slice(1) : "Member";
  $("#org-avatar").textContent = (session.organization || "A").slice(0, 1).toUpperCase();
  $("#user-avatar").textContent = (session.username || "A").slice(0, 1).toUpperCase();
  $("#user-avatar").title = session.username || "Signed in";
  snapshot = {};
  navigate(owner() ? "overview" : "approvals");
  const requestedPage = new URLSearchParams(location.search).get("screen");
  if (requestedPage && PAGES[requestedPage]) navigate(requestedPage);
}
function signOut() {
  $("#skip-link").setAttribute("href", "#auth-form");
  requestVersion++;
  refreshing = false;
  runFilter = 'all';
  policyDrafts.clear();
  saveSession(null);
  refundKeySaved(null);
  snapshot = {};
  if ($("#dialog").open) $("#dialog").close();
  $("#app-screen").hidden = true; $("#auth-screen").hidden = false;
  $("#auth-form").reset();
  $("#sidebar").classList.remove("open");
  setAuthMode("login");
}
async function logout() {
  const token = session?.token;
  signOut();

  try {
    await api("/auth/logout", { method:"POST", body:{}, auth:false, headers:token ? {Authorization:"Bearer " + token} : {} });
  } catch (error) {
    if (error.status !== 401) toast("Signed out locally, but server revocation failed. Your old token may remain valid until expiry.", true);
  }
}
$("#auth-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = $("#auth-submit");
  button.disabled = true; button.setAttribute("aria-busy","true"); $("#auth-error").hidden = true;
  const body = Object.fromEntries(new FormData(event.currentTarget));
  try {
    const response = await api("/auth/" + authMode, { method: "POST", auth: false, body });
    saveSession({ ...response, organization: body.organization, username: body.username });
    showApp();
  } catch (error) {
    $("#auth-error").textContent = error.message;
    $("#auth-error").hidden = false;
  } finally { button.disabled = false; button.setAttribute("aria-busy","false"); $("#password").value = ""; }
});

const PAGE_ENDPOINTS = {
  overview: ["/dashboard", "/runs", "/workflows", "/approvals"],
  agents: ["/agents"], workflows: ["/workflows", "/agents"],
  runs: ["/runs", "/workflows"], approvals: ["/approvals", "/runs"], refunds: REFUNDS_ENABLED ? ["/refunds","/refunds/config"] : [],
  policies: ["/policies"], audit: ["/audit-events"], effects: EFFECTPLANE_ENABLED ? ["/effectplane/intents", "/effectplane/escalations", "/effectplane/contracts"] : [], workers: ["/workers"], settings: ["/budgets"]
};
function navigate(target) {
  if (!PAGES[target] || (target === "effects" && !EFFECTPLANE_ENABLED) || (target === "refunds" && !REFUNDS_ENABLED)) return;
  page = target;
  $("#breadcrumb-title").textContent = PAGES[page];
  $$(".nav-item[data-page]").forEach(item => {
    const active = item.dataset.page === page;
    item.classList.toggle("active", active);
    if (active) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current");
  });
  $("#sidebar").classList.remove("open");
  $(".menu-button").setAttribute("aria-expanded", "false");
  $("#page").innerHTML = '<div class="loading" role="status">Loading ' + e(PAGES[page].toLowerCase()) + "…</div>";
  refresh();
}
function $$(selector, root = document) { return [...root.querySelectorAll(selector)]; }
async function refresh({ background = false } = {}) {
  if (!session || (background && (refreshing || $("#dialog").open))) return;
  const version = ++requestVersion;
  refreshing = true;
  const paths = PAGE_ENDPOINTS[page];
  const requestedPage = page;
  health();
  const results = await Promise.all(paths.map(async path => {
    try { return [key(path), await api(path), null]; }
    catch (error) { return [key(path), null, error.message]; }
  }));
  if (version !== requestVersion || !session) return;
  refreshing = false;
  for (const [k, data, error] of results) snapshot[k] = { data, error };
  const pending = asList(snapshot.approvals?.data).filter(a => isPending(a.status)).length;
  $("#approval-count").hidden = !pending;
  $("#approval-count").textContent = pending;
  $("#last-updated").textContent = "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (page === requestedPage) {
    // A scheduled background refresh must not destroy an active select or button focus.
    if (background && $("#page").contains(document.activeElement)) return;
    renderPage();
  }
}
function get(name) { return snapshot[name]?.data ?? null; }
function list(name) { return asList(get(name)); }
function errorCard(name) {
  const err = snapshot[name]?.error;
  return err ? '<div class="card"><div class="card-content full-padding"><p class="text-error" role="alert">' + e(err) + '</p><button class="text-button" data-action="refresh">Try again</button></div></div>' : "";
}
const PAGE_HELP = {
  overview: ["Start with a sample run", "Try the example to follow an invoice through an approval and see its results.", "What is a run?", "A run is one attempt to follow a workflow, from the first step to the final result."],
  agents: ["Choose what an agent can use", "An agent is an AI helper. Give it the tools it needs for its job.", "What is a version?", "A version is a saved setup. Existing workflows keep the version they were built with."],
  workflows: ["Build a repeatable set of steps", "Choose an agent, then arrange the steps it should follow. Open a workflow to run it.", "What is a dependency?", "A step that depends on another waits until the earlier step finishes."],
  runs: ["Find out what happened", "Open a run to see which steps finished, which need review, and which failed.", "What are credits?", "Credits are execution units. Each action uses part of the run’s limit."],
  approvals: ["Decide whether a step can continue", "Open a pending item and check the action details. An eligible reviewer can approve or decline it.", "Why a separate reviewer?", "The person who started the work should not approve their own sensitive action."],
  policies: ["Put guardrails around each tool", "Allow a tool, block it, or ask a reviewer before it runs.", "When does a rule take effect?", "The workspace checks the current rule when preparing an action and again at the execution boundary."],
  audit: ["Look up a workspace decision", "Use the activity log to see when something changed and which run it belonged to.", "What is a record hash?", "It helps verify whether a record or its history has been altered."],
  workers: ["Check whether runs can start", "Run services pick up queued steps. If none are reporting, ask the person who runs this workspace to check the service.", "What is a last check-in?", "It is the last time a run service reported to the workspace."],
  settings: ["Manage workspace access and credits", "Workspace owners can change the credit limit and manage available access options.", "What does reserved mean?", "Reserved credits are held for work in progress."],
  refunds: ["Follow a test refund", "Use a test payment and enter the amount in cents. Review its status here before taking further action.", "Why might a refund wait?", "Some requests need a separate approval or confirmation from the test provider."],
  effects: ["Check actions with an uncertain outcome", "Open the recorded action and review the available evidence before attempting another action.", "Why is the outcome uncertain?", "An external service may have received a request even when it did not return a response."]
};
function header(title, description, actions = "") {
  const help = PAGE_HELP[page];
  const guide = help ? '<section class="workspace-guide"><h2>' + e(help[0]) + '</h2><p>' + e(help[1]) +
    '</p><details><summary>' + e(help[2]) + '</summary><p>' + e(help[3]) + '</p></details></section>' : "";
  return '<div class="page-heading"><div><h1>' + e(title) + "</h1><p>" + e(description) + '</p></div><div class="page-actions">' + actions + "</div></div>" + guide;
}
function button(label, action, id = "", type = "secondary") {
  return '<button class="' + type + '" type="button" data-action="' + e(action) + '" data-id="' + e(id) + '">' + e(label) + "</button>";
}
function card(title, description, content, action = "") {
  return '<section class="card"><div class="card-header"><div><h2>' + e(title) + "</h2>" + (description ? "<p>" + e(description) + "</p>" : "") + "</div>" + action + '</div>' + content + "</section>";
}
function table(headers, rows) {
  return '<div class="table-scroll" tabindex="0" role="region" aria-label="Scrollable data table"><table><thead><tr>' + headers.map(h => '<th scope="col">' + e(h) + "</th>").join("") + "</tr></thead><tbody>" + rows.map(row => "<tr>" + row.map(cell => "<td>" + cell + "</td>").join("") + "</tr>").join("") + "</tbody></table></div>";
}
function empty(title, text, action = "") {
  return '<div class="empty"><h3>' + e(title) + "</h3><p>" + e(text) + "</p>" + action + "</div>";
}
function metric(label, count, icon, foot) {
  return '<div class="metric-card"><div class="metric-label">' + e(label) + '</div><div class="metric-value">' + amount(count) + '</div><div class="metric-foot">' + e(foot) + "</div></div>";
}
function linkId(id, action) {
  return '<button class="text-button mono" data-action="' + e(action) + '" data-id="' + e(id) + '" title="' + e(id) + '">' + e(shortId(id)) + "</button>";
}
function chips(items) { return asList(items).map(c => '<span class="chip">' + e(c) + '</span>').join("") || "—"; }
function workflowName(id) {
  const workflow = list("workflows").find(w => w.id === id);
  return workflow?.name || shortId(id);
}
function runRows(runs, actions = true) {
  return runs.map(r => [
    linkId(r.id, "run-detail"), e(workflowName(r.workflow_id)), status(r.status),
    amount(r.spent) + " / " + amount(r.budget), e(when(r.created_at)),
    ...(actions ? [button("Inspect", "run-detail", r.id)] : [])
  ]);
}
function runTable(runs, actions) {
  return runs.length ? table(["Run ID", "Workflow", "Status", "Budget used", "Created", ...(actions ? [""] : [])], runRows(runs, actions)) :
    empty("No executions yet", "Submit a workflow to see its execution and budget consumption here.", owner() ? button("View workflows", "go", "workflows") : "");
}
function overview() {
  const d = get("dashboard");
  let out = header("Your workspace", "See what’s running, what needs you, and how much credit remains.",
    owner() ? button("New agent", "agent-new", "", "primary") + (list("runs").length ? button("Create demo workflow", "demo") : "") : "");
  if (!d) return out + (errorCard("dashboard") || empty("Dashboard unavailable", "Try refreshing your workspace."));
  out += '<div class="metric-grid">' +
      metric("Registered agents", d.agents, "⬡", "Immutable agent versions") +
      metric("Running executions", d.running, "▷", amount(d.queued) + " queued") +
      metric("Waiting for approval", d.waiting, "◇", "Human decision required") +
      metric("Active workers", d.workers, "▦", "Worker registry") +
    "</div>";
  const states = [
    ["Completed", d.completed, "completed"], ["Running", d.running, "running"],
    ["Queued", d.queued, "queued"], ["Waiting", d.waiting, "waiting"],
    ["Failed", d.failed, "failed"]
  ];
  const max = Math.max(1, ...states.map(s => Number(s[1]) || 0));
  const stateCard = card("Execution status", "Current counts returned by the control plane",
    '<div class="card-content"><div class="chart-bars">' + states.map(([n,c,kind]) =>
      '<div class="chart-row"><span>' + e(n) + '</span><progress class="chart-progress chart-' + kind + '" max="' + max + '" value="' + (Number(c) || 0) + '" aria-label="' + e(n) + ' runs"></progress><strong>' + amount(c) + "</strong></div>").join("") + '</div><p class="small-caption">Policy denials recorded: ' + amount(d.blocked) + '</p></div>');
  const percent = typeof d.spent === "number" && typeof d.budget === "number" && d.budget > 0 ? Math.min(100, Math.max(0, d.spent / d.budget * 100)) : 0;
  const budgetCard = card("Workspace budget", "Synthetic execution units",
    '<div class="card-content"><div class="budget-line"><strong>' + amount(d.spent) + '</strong><span class="muted">/ ' + amount(d.budget) + ' units spent</span></div><progress class="budget-progress" max="100" value="' + percent + '" aria-label="Budget consumed"></progress><div class="budget-detail"><span>' + Math.round(percent) + '% consumed</span><span>' + (typeof d.budget === "number" && typeof d.spent === "number" ? amount(d.budget-d.spent) : "—") + ' unspent units</span></div><p class="small-caption">Reserved units: ' + amount(d.reserved) + '. See Settings for available units and the workspace limit.</p></div>',
    button("Budget settings", "go", "settings"));
  if (owner() && !snapshot.runs?.error && list("runs").length === 0) out += '<div class="callout"><div><h2>Try a sample workflow</h2><p>Follow a fictional invoice through a human approval. The sample uses simulated tools.</p></div>' + button("Set up sample", "demo", "", "primary") + "</div>";
  out += errorCard("runs") || card("Recent executions", "Latest workflow runs in this workspace", runTable(list("runs").slice(0, 8), true), button("All executions", "go", "runs"));
  out += '<div class="overview-grid">' + stateCard + budgetCard + "</div>";
  return out;
}
function agents() {
  return header("Agents", "Choose which tools an agent may use and which AI model it tries first.", owner() ? button("New agent version", "agent-new", "", "primary") : "") +
    (errorCard("agents") || card("Agent registry", list("agents").length + " registered versions",
      list("agents").length ? table(["Name", "Version", "Agent ID", "Capabilities", "Model providers", "Actions"], list("agents").map(a => [
        "<strong>" + value(a.name) + "</strong>", "v" + value(a.version), '<span class="mono" title="' + e(a.id) + '">' + e(shortId(a.id)) + "</span>",
        chips(a.capabilities), chips(a.providers), owner() && asList(a.capabilities).includes("model.generate") ? button("Start with a goal", "agent-run", a.id) : ""
      ])) : empty("No agents registered", "Define an agent's tool capabilities and model provider order.", owner() ? button("Register agent", "agent-new", "", "primary") : "")));
}
function workflows() {
  return header("Workflows", "A workflow is a set of steps an agent follows. Open one to start a run.", owner() ? button("New workflow version", "workflow-new", "", "primary") : "") +
    (errorCard("workflows") || card("Workflow registry", list("workflows").length + " registered versions",
      list("workflows").length ? table(["Workflow", "Version", "Agent version", "Steps", "Actions"], list("workflows").map(w => [
        "<strong>" + value(w.name) + '</strong><br><span class="mono faint">' + e(shortId(w.id)) + "</span>", "v" + value(w.version),
        e(list("agents").find(a => a.id === w.agent_id)?.name || shortId(w.agent_id)), amount(asList(w.nodes).length),
        '<div class="row-actions">' + button("View steps", "workflow-detail", w.id) + (owner() ? button("Run", "run-new", w.id, "primary") : "") + "</div>"
      ])) : empty("No workflows registered", "Create a DAG from a registered agent version.", owner() ? button("Create demo", "demo", "", "primary") : "")));
}
function runs() {
  const items = list("runs");
  const states = [...new Set(items.map(r => r.status))].sort();
  if (runFilter !== "all" && !states.includes(runFilter)) runFilter = "all";
  const visible = runFilter === "all" ? items : items.filter(r => r.status === runFilter);
  const options = [["all","All statuses"], ...states.map(st => [st, st.replaceAll("_"," ").toLowerCase()])];
  const filter = '<label class="inline-filter">Status <select id="run-filter">' + options.map(([v,t]) =>
    '<option value="' + e(v) + '"' + (v === runFilter ? ' selected' : '') + '>' + e(t) + '</option>').join("") + '</select></label>';
  return header("Run history", "Open a run to see each step, its result, and any approval it needs.", owner() ? button("Launch workflow", "go", "workflows", "primary") : "") +
    (errorCard("runs") || card("Execution history", visible.length + " of " + items.length + " workflow runs", runTable(visible, true), filter));
}
function isPending(s) { return ["pending", "waiting", "waiting_approval", "awaiting_approval"].includes(String(s).toLowerCase()); }
function approvals() {
  const items = list("approvals");
  const pending = items.filter(a => isPending(a.status)).length;
  return header("Approvals", "Review the exact arguments and digest associated with each approval request.") +
    (owner() ? '<div class="callout"><div><h2>Separate approval authority</h2><p>Approval decisions require an eligible approver. Create a separate approver account in Settings and sign in with that account to approve demo actions.</p></div>' + button("Manage access", "go", "settings") + "</div>" : "") +
    (errorCard("approvals") || card("Approval queue", pending + " pending · " + items.length + " total",
      items.length ? table(["Step / capability", "Run ID", "Status", "Expires", "Action digest", "Actions"], items.map(a => [
        "<strong>" + value(a.step_key) + '</strong><br><span class="faint mono">' + value(a.capability) + "</span>", linkId(a.run_id, "run-detail"), status(a.status), e(when(a.expires_at)),
        '<span class="mono" title="' + e(a.digest) + '">' + e(shortId(a.digest)) + "</span>", button("Review", "approval-detail", a.id, isPending(a.status) ? "primary" : "secondary")
      ])) : empty("No approval requests", "Approval-gated actions will appear here when a worker reaches the corresponding step.")));
}
function refunds() {
  const items=list("refunds");
  const config=get("refunds/config")||{};
  const mode=config.provider==="stripe_test"?"Stripe test mode":"Local fake provider · try pi_demo_1000";
  const form='<form id="refund-request-form" class="inline-form"><label>Test payment ID<input name="payment_id" required pattern="pi_[A-Za-z0-9]+" placeholder="pi_demo_1000"></label><label>Amount in cents<input name="amount" required type="number" min="1" max="100000000"></label><button class="primary" type="submit">Request refund</button><p class="muted">'+e(mode)+'. Requests are checked against amount, payment age, remaining balance and daily budget. Larger requests wait for a separate approver.</p><div class="form-error" role="alert" hidden></div></form>';
  return header("Refunds", "Review test-only requests, approvals, EffectPlane dispatch and final provider status.")+
    (errorCard("refunds")||card("New refund request","Stripe test mode only",form)+card("Refund request history",items.length+" requests",items.length?table(["Request","Payment","Amount (cents)","Status","Approver","Stripe refund","Actions"],items.map(r=>[linkId(r.request_id,"refund-detail"),e(r.payment_id),amount(r.amount),status(r.status),value(r.approved_by),value(r.provider_refund_id),r.status==="PENDING_APPROVAL"&&session?.role==="approver"?button("Review","refund-review",r.request_id,"primary"):button("Details","refund-detail",r.request_id)])):empty("No refund requests","Submit a Stripe test payment request to begin.")));
}
function policies() {
  const configured = list("policies");
  const all = [...new Set(CAPABILITIES.concat(configured.map(p => p.capability)))];
  return header("Rules", "Choose what agents can do automatically, what needs review, and what stays blocked.") +
  (errorCard("policies") || card("Policy rules", "Changes apply to subsequent authorization decisions.",
    table(["Capability", "Effective policy", "Change policy"], all.map(cap => {
      const rule = configured.find(p => p.capability === cap);
      const effect = rule?.effect || "deny";
      const input = '<select class="policy-select" aria-label="Policy for ' + e(cap) + '" data-capability="' + e(cap) + '">' + ["deny", "approval", "allow"].map(opt => '<option value="' + opt + '"' + (opt === (policyDrafts.get(cap) ?? effect) ? " selected" : "") + ">" + e(opt) + "</option>").join("") + "</select>";
      return ['<strong class="mono">' + e(cap) + "</strong>", status(effect) + (rule ? "" : ' <span class="faint">default</span>'), owner() ? '<div class="row-actions">' + input + button("Save", "policy-save", cap) + "</div>" : "Read only"];
    }))));
}
function audit() {
  const events = list("audit-events");
  return header("Activity log", "Inspect recorded events and their chain hashes. This view does not invoke tools.") +
    (errorCard("audit-events") || card("Event stream", events.length + " recorded entries",
      events.length ? table(["Sequence", "Event", "Time", "Run", "Details", "Hash"], events.map(ev => [
        '<span class="mono">' + value(ev.seq) + "</span>", '<strong class="mono">' + value(ev.kind) + "</strong>", e(when(ev.time)),
        ev.run_id ? linkId(ev.run_id, "run-detail") : "—", '<div class="audit-details">' + e(pretty(ev.details)) + "</div>",
        '<button data-action="audit-detail" data-id="' + e(ev.seq) + '" class="text-button mono" title="' + e(ev.hash) + '">' + e(shortId(ev.hash)) + "</button>"
      ])) : empty("No audit events", "State-changing operations will produce audit entries.")));
}
function workers() {
  const items = list("workers");
  return header("Run services", "Monitor persistent worker identities and last heartbeat times.") +
    (errorCard("workers") || card("Worker registry", items.length + " registered workers",
      items.length ? table(["Worker ID", "Status", "Last heartbeat"], items.map(w => [
        '<span class="mono" title="' + e(w.id) + '">' + value(w.id) + "</span>", status(w.status), e(when(w.last_seen))
      ])) : empty("No workers reporting", "Start a worker process for this deployment. Queued workflow steps require a running worker.")));
}
function effectTtl(value) {
  if (!value) return "No idempotency expiry";
  const remaining = Date.parse(value) - Date.now();
  if (!Number.isFinite(remaining)) return e(value);
  if (remaining <= 0) return "Expired · query or escalation required";
  const seconds = Math.ceil(remaining / 1000);
  return Math.floor(seconds / 60) + "m " + (seconds % 60) + "s remaining";
}
function effectCanResolve() { return ["owner", "approver"].includes(String(session?.role || "").toLowerCase()); }
function effects() {
  const intents = list("effectplane/intents");
  const escalations = list("effectplane/escalations");
  const contracts = list("effectplane/contracts");
  let content = header("Reconciliation & uncertainty", "Inspect external effect outcomes, idempotency horizons, receipts, and operator decisions.", owner() ? button("Draft contract", "effect-contract-new", "", "primary") : "");
  content += errorCard("effectplane/intents") || "";
  if (intents.length) {
    content += card("Effect intents", intents.length + " tenant-scoped intents", table(
      ["Run / node", "Contract", "Outcome", "Phase", "Idempotency horizon", "Evidence"],
      intents.map(item => [
        '<span class="mono">' + e(shortId(item.run_id)) + " / " + e(item.node_id) + "</span>", e(item.contract_id) + " v" + e(item.contract_version),
        status(item.outcome_state), status(item.dispatch_phase), e(effectTtl(item.idempotency_expires_at)), button("Inspect", "effect-intent-detail", item.intent_id)
      ])
    ));
  } else if (!snapshot["effectplane/intents"]?.error) content += empty("No external effects recorded", "Approved Effect Contracts will create an intent before any adapter call.");
  content += card("Open escalations", escalations.length + " require operator review", escalations.length ? table(
    ["Reason", "Intent", "Expected vs observed", "Actions"],
    escalations.map(item => {
      const diff = { expected: item.expected_state, observed: item.observed_state };
      const actions = effectCanResolve() ? '<div class="row-actions">' +
        button("Accept remote", "effect-resolve", item.escalation_id) +
        button("Compensate", "effect-compensate", item.escalation_id) +
        button("Quarantine", "effect-quarantine", item.escalation_id) +
        button("Manual override", "effect-manual", item.escalation_id) + "</div>" : "Read only";
      return [e(item.reason_code), button(shortId(item.intent_id), "effect-intent-detail", item.intent_id), '<pre class="effect-diff">' + e(pretty(diff)) + "</pre>", actions];
    })
  ) : empty("No open escalations", "Uncertain or conflicting outcomes will be held for an operator."));
  content += card("Effect Contracts", contracts.length + " immutable versions", contracts.length ? table(
    ["Contract", "Tool", "Class", "Status", "Approval"], contracts.map(item => [
      e(item.contract_id) + " v" + e(item.version), e(item.contract_json?.tool_name), status(item.effect_class), status(item.status),
      item.status === "draft" && String(session?.role).toLowerCase() === "approver" ? button("Approve", "effect-contract-approve", item.contract_id + "|" + item.version, "primary") :
        owner() && item.status === "draft" ? button("Delete draft", "effect-contract-delete", item.contract_id + "|" + item.version) :
          owner() && item.status === "active" ? button("Deprecate", "effect-contract-deprecate", item.contract_id + "|" + item.version) : value(item.approved_by)
    ])
  ) : empty("No contract versions", "Draft an Effect Contract, then have a separate approver activate it."));
  return content;
}
function settings() {
  const b = get("budgets");
  let content = header("Workspace settings", "Configure the workspace execution limit and separate approval authority.");
  if (errorCard("budgets")) content += errorCard("budgets");
  else if (b) content += '<div class="metric-grid">' + metric("Budget limit", b.limit, "◇", "Synthetic units") + metric("Spent", b.spent, "↗", "Committed consumption") +
    metric("Reserved", b.reserved, "◷", "Reserved for in-flight operations") + metric("Available", typeof b.limit === "number" && typeof b.spent === "number" && typeof b.reserved === "number" ? b.limit - b.spent - b.reserved : undefined, "◫", "Limit − spent − reserved") + "</div>";
  content += '<div class="settings-grid">' + card("Execution budget", "Set the maximum resource units available to this workspace.", '<div class="card-content"><p class="muted">Existing spent and reserved amounts constrain the new limit.</p><div class="dialog-actions">' + (owner() ? button("Change budget limit", "budget-edit", "", "primary") : "") + "</div></div>") +
    card("Workspace access", "Provision a separate approver account.", '<div class="card-content"><p class="muted">The approver should sign in separately using this organization name. Do not share owner credentials.</p><div class="dialog-actions">' + (owner() ? button("Create approver account", "member-new", "", "primary") : "") + "</div></div>") + "</div>";
  return content;
}
function renderPage() {
  if (!session) return;
  const render = { overview, agents, workflows, runs, approvals, refunds, policies, audit, effects, workers, settings }[page];
  const content = $("#page");
  content.classList.toggle("page-enter", page !== renderedPage);
  content.innerHTML = render();
  renderedPage = page;
  $("#app-screen").dataset.activePage = page;
}

function openDialog(title, content, wide = false) {
  const dialog = $("#dialog");
  dialog.classList.toggle("wide", wide);
  $("#dialog-title").textContent = title;
  $("#dialog-body").innerHTML = content;
  if (!dialog.open) dialog.showModal();
}
function closeDialog() { if ($("#dialog").open) $("#dialog").close(); }
function actions(submitLabel) {
  return '<div class="form-error" role="alert" hidden></div><div class="dialog-actions">' + button("Cancel", "close-dialog") + '<button class="primary" type="submit">' + e(submitLabel) + "</button></div>";
}
function formDialog(title, note, fields, submitLabel, onSubmit, wide = false) {
  openDialog(title, '<p class="dialog-note">' + e(note) + '</p><form id="dialog-form" method="post">' + fields + actions(submitLabel) + "</form>", wide);
  $("#dialog-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const submit = $('button[type=submit]', form);
    const errorField = $(".form-error", form);
    submit.disabled = true; errorField.hidden = true;
    try {
      await onSubmit(new FormData(form), form);
    } catch (error) {
      errorField.textContent = error.message;
      errorField.hidden = false;
    } finally { submit.disabled = false; }
  });
}
function input(label, name, options = {}) {
  const { type = "text", initial = "", placeholder = "", min, max, minlength, autocomplete } = options;
  return '<label for="field-' + e(name) + '">' + e(label) + '</label><input required id="field-' + e(name) + '" name="' + e(name) + '" type="' + e(type) +
    '" value="' + e(initial) + '" placeholder="' + e(placeholder) + '"' + (min !== undefined ? ' min="' + e(min) + '"' : "") + (max !== undefined ? ' max="' + e(max) + '"' : "") +
    (minlength !== undefined ? ' minlength="' + e(minlength) + '"' : "") + (autocomplete ? ' autocomplete="' + e(autocomplete) + '"' : "") + ">";
}
function checkGroup(title, name, choices, selected) {
  return "<fieldset><legend>" + e(title) + "</legend>" + choices.map(choice => '<label class="checkbox-label"><input type="checkbox" name="' + e(name) + '" value="' + e(choice) + '"' + (selected.includes(choice) ? " checked" : "") + '><span class="mono">' + e(choice) + "</span></label>").join("") + "</fieldset>";
}
async function agentNew() {
  formDialog("Register agent version", "Assign a capability allowlist and ordered model provider fallback. Model responses remain untrusted data. Reusing a name creates a new immutable version.",
    input("Agent name", "name", { placeholder: "Invoice assistant" }) + checkGroup("Tool capabilities", "capabilities", CAPABILITIES, []) +
    checkGroup("Model providers (primary then fallback)", "providers", PROVIDERS, ["mock-primary", "mock-backup"]), "Register agent",
    async data => {
      const agent = await api("/agents", { method: "POST", body: { name: data.get("name"), capabilities: data.getAll("capabilities"), providers: data.getAll("providers") } });
      closeDialog(); toast("Registered " + (agent.name || "agent") + " version " + (agent.version ?? "")); navigate("agents");
    });
}
async function startAgentRun(id) {
  const agent = list("agents").find(item => item.id === id);
  if (!agent) throw new Error("Refresh the workspace and select the agent again.");
  const registry = await api("/tools");
  const toolNames = {"document.inspect": "Inspect a document", "finance.record": "Record a sample payment", "mcp.inspect": "Inspect text with the local MCP tool"};
  const available = Object.keys(registry).filter(tool => asList(agent.capabilities).includes(tool));
  if (!available.length) throw new Error("This agent needs at least one registered tool. Create a version with a document or simulated finance tool.");
  const requestKey = uuid();
  const tools = available.map(tool => '<label class="checkbox-label"><input name="tool" type="checkbox" value="' + e(tool) + '"><span>' + e(toolNames[tool] || tool) + '</span></label>').join("");
  formDialog("Start with a goal", "The agent can only suggest the tools you select. Your rules still apply to every step.",
    '<label for="field-goal">What should the agent do?</label><textarea id="field-goal" name="goal" maxlength="800" required rows="4"></textarea>' +
    '<fieldset><legend>Tools for this run</legend>' + tools + '</fieldset>' +
    input("Maximum credits", "budget", {type:"number", initial:"12", min:1, max:1000000}),
    "Start run", async data => {
      if (!data.getAll("tool").length) throw new Error("Choose at least one tool.");
      const result = await api("/agents/" + encodeURIComponent(id) + "/runs", {
        method: "POST", headers: {"Idempotency-Key": requestKey},
        body: {goal: data.get("goal"), tools: data.getAll("tool"), budget: Number(data.get("budget"))}
      });
      closeDialog(); toast("Run started"); navigate("runs");
      if (result?.id) await runDetail(result.id);
    });
}
async function workflowNew() {
  const agents = asList(await api("/agents"));
  if (!agents.length) { toast("Register an agent first.", true); return agentNew(); }
  const select = '<label for="field-agent">Agent version</label><select required id="field-agent" name="agent_id">' + agents.map(agent =>
    '<option value="' + e(agent.id) + '">' + e(agent.name) + " · v" + e(agent.version) + "</option>").join("") + "</select>";
  const defaultNodes = JSON.stringify([DEMO_NODES[0]], null, 2);
  formDialog("Create a workflow", "Choose an agent and a template. The agent needs permission to use the tools in that template.",
    input("Workflow name", "name", { placeholder: "Invoice review" }) + select +
    '<label for="field-template">Starting template</label><select id="field-template"><option value="inspect">Inspect a sample invoice</option><option value="review">Review and record a sample invoice</option></select>' +
    '<p id="template-help">Reads the sample invoice and records its inspection result.</p>' +
    '<details class="workflow-advanced"><summary>Edit steps (advanced)</summary><label for="field-nodes">Steps (JSON array)</label><textarea id="field-nodes" name="nodes" required rows="12" spellcheck="false" class="mono">' + e(defaultNodes) + "</textarea></details>",
    "Create workflow", async data => {
      let nodes;
      try { nodes = JSON.parse(data.get("nodes")); } catch { throw new Error("Steps must be a valid JSON array."); }
      await api("/workflows", { method: "POST", body: { name: data.get("name"), agent_id: data.get("agent_id"), nodes } });
      closeDialog(); toast("Workflow version registered"); navigate("workflows");
    }, true);
  $("#field-template").addEventListener("change", event => {
    const review = event.currentTarget.value === "review";
    $("#field-nodes").value = review ? JSON.stringify(DEMO_NODES, null, 2) : defaultNodes;
    $("#template-help").textContent = review
      ? "Inspects, summarizes, then records a sample invoice. Your rules decide if a reviewer is needed."
      : "Reads the sample invoice and records its inspection result.";
  });
}

async function workflowDetail(id) {
  const workflow = list("workflows").find(w => w.id === id);
  if (!workflow) throw new Error("Workflow not present. Refresh the registry.");
  const nodes = asList(workflow.nodes);
  openDialog(workflow.name + " · v" + workflow.version,
    '<p class="dialog-note">Dependency graph · ' + e(nodes.length) + ' steps · immutable version</p>' +
    '<div class="steps">' + nodes.map(n => '<section class="step"><div><strong class="mono">' + value(n.key) + '</strong><p>' + value(n.capability) +
      "</p><p>Depends on: " + (asList(n.depends_on).map(e).join(", ") || "None (root)") + '</p></div><span class="chip">' + (asList(n.depends_on).length ? "Dependent" : "Root") + "</span><pre>" + e(pretty(n.args)) + "</pre></section>").join("") +
    '</div><div class="dialog-actions">' + (owner() ? button("Run workflow", "run-new", workflow.id, "primary") : "") + "</div>", true);
}
async function runNew(id) {
  const workflow = list("workflows").find(w => w.id === id);
  let requestKey = uuid();
  formDialog("Launch workflow", (workflow?.name || shortId(id)) + " · Set the run's maximum execution budget and scheduling priority.",
    input("Budget (units)", "budget", {type:"number", initial:"100", min:0, max:1000000}) +
    input("Priority (0–10)", "priority", {type:"number", initial:"0", min:0, max:10}) +
    '<p class="form-note">The idempotency key is held constant for retries of this submission.</p>',
    "Launch run", async data => {
      const result = await api("/workflows/" + encodeURIComponent(id) + "/runs", { method: "POST", headers: { "Idempotency-Key": requestKey },
        body: { budget: Number(data.get("budget")), priority: Number(data.get("priority")) } });
      toast("Execution submitted");
      closeDialog(); navigate("runs");
      if (result?.id) await runDetail(result.id);
    });
}
function details(items) {
  return '<div class="detail-grid">' + items.map(([label, v]) => '<div class="detail-item"><small>' + e(label) + "</small><strong>" + v + "</strong></div>").join("") + "</div>";
}
async function runDetail(id) {
  const run = await api("/runs/" + encodeURIComponent(id));
  const steps = asList(run.steps);
  const ended = ["completed", "failed", "blocked", "cancelled", "canceled", "succeeded"].includes(String(run.status).toLowerCase());
  openDialog("Execution " + shortId(id),
    '<p class="dialog-note mono">' + e(run.id || id) + "</p>" +
    details([["Status", status(run.status)], ["Budget", amount(run.spent) + " / " + amount(run.budget)], ["Workflow", e(workflowName(run.workflow_id))]]) +
    '<h3 class="block-heading">Recorded step states</h3><div class="steps">' + (steps.length ? steps.map(s =>
      '<section class="step"><div><strong class="mono">' + value(s.key) + '</strong><p>' + value(s.capability) + " · " + amount(s.attempts) + " attempts</p></div>" + status(s.status) +
      (s.error !== null && s.error !== undefined ? '<pre class="text-error">' + e(pretty(s.error)) + "</pre>" : "") +
      (s.result !== null && s.result !== undefined ? "<pre>" + e(pretty(s.result)) + "</pre>" : "") + "</section>").join("") : '<p class="muted">No step states returned.</p>') + '</div>' +
      '<div class="dialog-actions">' + button("Refresh details", "run-detail", id) + button("Recorded replay", "run-replay", id) + (owner() && !ended ? button("Cancel execution", "run-cancel-confirm", id, "danger-button") : "") + "</div>", true);
}
async function replay(id) {
  const response = await api("/runs/" + encodeURIComponent(id) + "/replay");
  const events = asList(response);
  openDialog("Recorded replay · " + shortId(id),
    '<p class="dialog-note">Recorded execution events only. Replay does not rerun tools or external actions.</p>' +
    (events.length ? '<div class="steps">' + events.map(ev => '<section class="step"><div><strong class="mono">' + value(ev.kind ?? ev.event ?? ev.type ?? "Event") + "</strong><p>" + e(when(ev.time ?? ev.created_at)) + "</p></div>" +
      '<span class="chip">' + value(ev.seq ?? "") + "</span><pre>" + e(pretty(ev)) + "</pre></section>").join("") + "</div>" :
      response && !Array.isArray(response) ? "<pre>" + e(pretty(response)) + "</pre>" : '<p class="muted">No recorded events yet.</p>') +
    '<div class="dialog-actions">' + button("Back to execution", "run-detail", id) + "</div>", true);
}
async function approvalDetail(id) {
  const data = list("approvals").find(a => a.id === id);
  if (!data) throw new Error("Approval request not present; refresh the queue.");
  openDialog("Review approval",
    '<p class="dialog-note">Review the exact bound capability, arguments and digest before deciding.</p>' +
    details([["Status", status(data.status)], ["Step", value(data.step_key)], ["Capability", value(data.capability)], ["Expires", e(when(data.expires_at))], ["Run", value(data.run_id)]]) +
    '<label>Action digest</label><pre>' + e(data.digest) + '</pre><label class="spaced-label">Bound arguments</label><pre>' + e(pretty(data.args)) + "</pre>" +
    (owner() && isPending(data.status) ? '<p class="form-note">Sign in with a separate eligible approver to make a decision.</p>' : "") +
    '<div class="dialog-actions">' + button("Close", "close-dialog") + (!owner() && isPending(data.status) ? button("Reject action", "approval-reject", id, "danger-button") + button("Approve action", "approval-approve", id, "primary") : "") + "</div>");
}
function budgetEdit() {
  const b = get("budgets");
  const min = (b?.spent || 0) + (b?.reserved || 0);
  formDialog("Change budget limit", "The server will reject limits below committed and reserved resource units.",
    input("Workspace limit (units)", "limit", {type:"number", initial: b?.limit ?? 1000, min, max:10000000}), "Save budget",
    async data => { await api("/budgets", { method:"PUT", body:{ limit:Number(data.get("limit")) } }); closeDialog(); toast("Budget limit updated"); refresh(); });
}
function memberNew() {
  formDialog("Invite approver", "An independent administrator verifies the recipient and delivers their code.",
    input("Username", "username", {autocomplete:"off"}), "Invite approver",
    async data => {
      const result = await api("/members", {method:"POST", body:Object.fromEntries(data)});
      openDialog("Invitation requested", "<p>Give this reference to your administrator</p><code>"+e(result.id)+"</code>");
    });
}
function demo() {
  formDialog("Provision demo workflow",
    "This will create new immutable agent and workflow versions, explicitly set model.generate and document.inspect to allow, and finance.record to approval. Existing rules for these capabilities will change. This is synthetic local execution; no real financial transaction or model call occurs.",
    '<div class="steps">' + DEMO_NODES.map(n => '<div class="step"><div><strong class="mono">' + e(n.key) + '</strong><p>' + e(n.capability) + " · " + (n.depends_on.length ? "After " + e(n.depends_on.join(", ")) : "Root step") + "</p></div>" + status(n.capability === "finance.record" ? "approval" : "allow") + "</div>").join("") + "</div>" +
    '<fieldset class="spaced-fieldset"><legend>Confirmation</legend><label class="checkbox-label"><input type="checkbox" required name="confirm"><span>I authorize these three policy changes.</span></label></fieldset><p class="form-note">Provisioning uses multiple API operations. If one fails, earlier successful changes remain recorded.</p>',
    "Provision demo", async () => {
      for (const cap of CAPABILITIES) await api("/policies/" + encodeURIComponent(cap), { method: "PUT", body: { effect: cap === "finance.record" ? "approval" : "allow" } });
      const agent = await api("/agents", { method:"POST", body:{name:"Synthetic invoice assistant", capabilities:CAPABILITIES, providers:["mock-primary", "mock-backup"]} });
      const flow = await api("/workflows", { method:"POST", body:{name:"Synthetic invoice review", agent_id:agent.id, nodes:DEMO_NODES} });
      toast("Demo workflow created. Launch it and review the approval request.");
      closeDialog(); navigate("workflows");
      if (flow?.id) await runNew(flow.id);
    }, true);
}
function confirmCancel(id) {
  formDialog("Cancel this execution?", "Cancelling stops future execution of the run. Already recorded actions and audit events remain visible.", "", "Cancel execution",
    async () => { await api("/runs/" + encodeURIComponent(id) + "/cancel", { method:"POST", body:{} }); toast("Cancellation submitted"); closeDialog(); refresh(); });
}
function auditDetail(id) {
  const ev = list("audit-events").find(x => String(x.seq) === String(id));
  if (!ev) throw new Error("Event not found in the current list.");
  openDialog("Audit event " + id,
    details([["Event", value(ev.kind)], ["Time", e(when(ev.time))], ["Run", value(ev.run_id)]]) +
    '<label>Hash</label><pre>' + e(ev.hash) + '</pre><label class="spaced-label">Full recorded event</label><pre>' + e(pretty(ev)) + "</pre>");
}
async function effectIntentDetail(id) {
  const result = await api("/effectplane/intents/" + encodeURIComponent(id));
  const intent = result.intent;
  const receipts = asList(result.receipts);
  const openEscalation = list("effectplane/escalations").find(item => String(item.intent_id) === String(id));
  const expected = { precondition_etag: intent.precondition_etag, approval_digest_sha256: intent.approval_digest_sha256 };
  const observed = { external_ref: intent.external_ref, latest_receipt: receipts[receipts.length - 1]?.normalized_evidence ?? null, escalation: openEscalation ? { expected: openEscalation.expected_state, observed: openEscalation.observed_state } : null };
  const receiptRows = receipts.map(receipt => [
    status(receipt.receipt_kind), value(receipt.http_status), value(receipt.external_etag), e(when(receipt.observed_at)),
    receipt.audit_event_ref ? button("Audit event", "effect-audit", receipt.audit_event_ref) : "—",
    '<pre class="effect-evidence">' + e(pretty(receipt.normalized_evidence)) + "</pre>"
  ]);
  openDialog("Effect intent " + shortId(intent.intent_id),
    '<div class="effect-summary">' + details([["Outcome", status(intent.outcome_state)], ["Phase", status(intent.dispatch_phase)], ["Contract", e(intent.contract_id) + " v" + e(intent.contract_version)], ["Idempotency horizon", e(effectTtl(intent.idempotency_expires_at))], ["Payload digest", '<span class="mono">' + e(intent.canonical_payload_sha256) + "</span>"]]) +
    '<h3 class="spaced-label">Expected vs observed</h3><div class="effect-diff-grid"><pre>' + e(pretty(expected)) + '</pre><pre>' + e(pretty(observed)) + "</pre></div>" +
    '<h3 class="spaced-label">Receipt timeline</h3>' + (receipts.length ? table(["Receipt", "HTTP", "Remote ETag", "Observed", "Audit chain", "Evidence"], receiptRows) : empty("No receipts yet", "The pre-committed intent is waiting for dispatch or reconciliation.")), true);
}
async function effectAudit(reference) {
  let sequence = String(reference).split(":")[1];
  if (!sequence) sequence = String(reference);
  snapshot["audit-events"] = { data: await api("/audit-events"), error: null };
  const event = list("audit-events").find(item => String(item.seq) === String(sequence));
  if (!event) throw new Error("Linked audit event was not found in the current tenant chain.");
  auditDetail(event.seq);
}
function effectResolve(id, action) {
  const labels = { "ACCEPT_REMOTE":"Accept remote outcome", "EXECUTE_COMPENSATION":"Execute guarded compensation", "QUARANTINE":"Quarantine intent", "MANUAL_OVERRIDE":"Record manual override" };
  const outcomeField = action === "MANUAL_OVERRIDE" ? '<label for="effect-outcome">Outcome</label><select id="effect-outcome" name="outcome_state"><option value="CONFIRMED">CONFIRMED</option><option value="REJECTED_NO_EFFECT">REJECTED_NO_EFFECT</option><option value="PARTIAL_OR_CONFLICT">PARTIAL_OR_CONFLICT</option></select>' : "";
  formDialog(labels[action] || "Resolve escalation", "This operator decision is recorded in the tenant audit chain.",
    outcomeField + '<label for="effect-note">Resolution note</label><textarea id="effect-note" name="note" required minlength="3" maxlength="1000"></textarea>', "Record resolution",
    async data => {
      const body = { action, note: data.get("note") };
      if (action === "MANUAL_OVERRIDE") body.outcome_state = data.get("outcome_state");
      await api("/effectplane/escalations/" + encodeURIComponent(id) + "/resolve", { method:"POST", body });
      closeDialog(); toast("Escalation decision recorded."); refresh();
    }, true);
}
function effectContractNew() {
  const fields = input("Contract ID", "contract_id", { placeholder:"payments.create" }) +
    input("Version", "version", { type:"number", min:1, initial:1 }) +
    input("Tool name", "tool_name", { placeholder:"payments.create" }) +
    '<label for="field-effect-class">Effect class</label><select id="field-effect-class" name="effect_class">' + ["READ","LOCAL_TX","IDEMPOTENT_WRITE","REVERSIBLE_VIA_COMPENSATION","IRREVERSIBLE"].map(value => '<option>' + value + "</option>").join("") + "</select>" +
    '<label for="field-precondition">Precondition mode</label><select id="field-precondition" name="precondition_mode"><option>none</option><option>etag</option><option>version</option></select>' +
    '<label for="field-lookup">Lookup handler (optional)</label><input id="field-lookup" name="lookup_handler" maxlength="200">' +
    '<label for="field-compensate">Compensation handler (optional)</label><input id="field-compensate" name="compensate_handler" maxlength="200">' +
    '<label for="field-ttl">Idempotency TTL seconds</label><input id="field-ttl" name="idempotency_ttl_seconds" type="number" min="0" value="0">' +
    '<label class="checkbox-label"><input type="checkbox" name="supports_idempotency_key"><span>Supports idempotency key</span></label>' +
    '<label class="checkbox-label"><input type="checkbox" name="requires_pre_approval"><span>Requires digest-bound pre-approval</span></label>';
  formDialog("Draft Effect Contract", "An independent approver must activate this immutable version before dispatch.", fields, "Create draft", async data => {
    const supports = data.has("supports_idempotency_key");
    const body = { contract_id:data.get("contract_id"), version:Number(data.get("version")), tool_name:data.get("tool_name"), effect_class:data.get("effect_class"), supports_idempotency_key:supports, idempotency_ttl_seconds:supports ? Number(data.get("idempotency_ttl_seconds")) : 0, requires_pre_approval:data.has("requires_pre_approval"), lookup_handler:data.get("lookup_handler") || null, compensate_handler:data.get("compensate_handler") || null, precondition_mode:data.get("precondition_mode"), max_reconcile_attempts:8 };
    await api("/effectplane/contracts", { method:"POST", body });
    closeDialog(); toast("Contract draft created; separate approval required."); refresh();
  }, true);
}
async function handle(event) {
  const control = event.target.closest("button");
  if (!control || control.disabled) return;
  const id = control.dataset.id;
  if (control.dataset.page) { navigate(control.dataset.page); return; }
  const action = control.dataset.action;
  if (!action) return;
  try {
    switch (action) {
      case "auth-mode": setAuthMode(control.dataset.mode); break;
      case "theme": switchTheme(); break;
      case "logout": await logout(); break;
      case "refresh": await refresh(); break;
      case "go": navigate(id); break;
      case "menu": $(".menu-button").setAttribute("aria-expanded", String($("#sidebar").classList.toggle("open"))); break;
      case "close-dialog": closeDialog(); break;
      case "agent-new": await agentNew(); break;
      case "agent-run": await startAgentRun(id); break;
      case "workflow-new": await workflowNew(); break;
      case "workflow-detail": await workflowDetail(id); break;
      case "run-new": await runNew(id); break;
      case "run-detail": await runDetail(id); break;
      case "run-replay": await replay(id); break;
      case "run-cancel-confirm": confirmCancel(id); break;
      case "approval-detail": await approvalDetail(id); break;
      case "refund-detail": {
        const r=await api("/refunds/"+encodeURIComponent(id)),events=await api("/refunds/"+encodeURIComponent(id)+"/audit");
        openDialog("Refund request",details([["Request",value(r.request_id)],["Payment",value(r.payment_id)],["Amount (cents)",amount(r.amount)],["Status",status(r.status)],["Approver",value(r.approved_by)],["Stripe refund",value(r.provider_refund_id)],["Updated",e(when(r.updated_at))]])+"<p class=\"dialog-note\">Refund dispatch uses EffectPlane with a stable idempotency key.</p><h3>Refund audit history</h3>"+(events.length?table(["Event","Time","Details"],events.map(x=>[e(x.event),e(when(x.created_at)),e(pretty(x.details))])):'<p class="muted">No events recorded.</p>'));
        break;
      }
      case "refund-review": {
        const r=await api("/refunds/"+encodeURIComponent(id));
        openDialog("Review test refund",details([["Payment",value(r.payment_id)],["Amount (cents)",amount(r.amount)],["Status",status(r.status)]])+"<div class=\"dialog-actions\">"+button("Reject","refund-decision-reject",id,"danger-button")+button("Approve and refund","refund-decision-approve",id,"primary")+"</div>");
        break;
      }
      case "refund-decision-approve": case "refund-decision-reject": {
        control.disabled=true;
        try { const r=await api("/refunds/"+encodeURIComponent(id)+"/decision",{method:"POST",body:{approved:action==="refund-decision-approve"}}); toast("Refund status: "+r.status); closeDialog(); refresh(); }
        finally { control.disabled=false; }
        break;
      }
      case "refund-detail": {
        const r=await api("/refunds/"+encodeURIComponent(id));
        openDialog("Refund request",details([["Request",value(r.request_id)],["Payment",value(r.payment_id)],["Amount (cents)",amount(r.amount)],["Status",status(r.status)],["Approval",value(r.approved_by)],["Stripe refund",value(r.provider_refund_id)],["Updated",e(when(r.updated_at))]])+"<p class=\"dialog-note\">The provider call is routed through the EffectPlane ledger with a stable idempotency key.</p>");
        break;
      }
      case "refund-review": {
        const r=await api("/refunds/"+encodeURIComponent(id));
        openDialog("Approve test refund",details([["Payment",value(r.payment_id)],["Amount (cents)",amount(r.amount)],["Status",status(r.status)]])+"<div class=\"dialog-actions\">"+button("Reject","refund-decision-reject",id,"danger-button")+button("Approve and refund","refund-decision-approve",id,"primary")+"</div>");
        break;
      }
      case "refund-decision-approve": case "refund-decision-reject": {
        control.disabled=true;
        try { const r=await api("/refunds/"+encodeURIComponent(id)+"/decision",{method:"POST",body:{approved:action==="refund-decision-approve"}}); toast("Refund status: "+r.status); closeDialog(); refresh(); }
        finally { control.disabled=false; }
        break;
      }
      case "approval-approve": case "approval-reject":
        control.disabled = true;
        try {
          await api("/approvals/" + encodeURIComponent(id) + "/" + (action === "approval-approve" ? "approve" : "reject"), { method:"POST", body:{} });
          toast("Approval decision recorded."); closeDialog(); refresh();
        } finally { control.disabled = false; }
        break;
      case "policy-save": {
        const select = $$("select[data-capability]").find(s => s.dataset.capability === id);
        if (!select) throw new Error("Policy selector not found.");
        control.disabled = true;
        try {
          await api("/policies/" + encodeURIComponent(id), { method:"PUT", body:{ effect:select.value } });
          policyDrafts.delete(id); toast("Policy saved"); refresh();
        } finally { control.disabled = false; }
        break;
      }
      case "budget-edit": budgetEdit(); break;
      case "join":
        formDialog("Accept invitation", "Use the code from your administrator.",
          input("Invitation code","invitation",{autocomplete:"off"})+input("Your password","password",{type:"password",minlength:10,autocomplete:"new-password"}),
          "Join workspace", async data => {
            await api("/auth/accept",{method:"POST",auth:false,body:Object.fromEntries(data)});
            closeDialog(); toast("Account created. Sign in with your new password.");
          });
        break;
      case "member-new": memberNew(); break;
      case "demo": demo(); break;
      case "audit-detail": auditDetail(id); break;
      case "effect-intent-detail": await effectIntentDetail(id); break;
      case "effect-audit": await effectAudit(id); break;
      case "effect-contract-new": effectContractNew(); break;
      case "effect-contract-approve": {
        const [contractId, version] = id.split("|");
        await api("/effectplane/contracts/" + encodeURIComponent(contractId) + "/" + encodeURIComponent(version) + "/approve", { method:"POST", body:{} });
        toast("Contract activated."); refresh(); break;
      }
      case "effect-contract-delete": {
        const [contractId, version] = id.split("|");
        await api("/effectplane/contracts/" + encodeURIComponent(contractId) + "/" + encodeURIComponent(version), { method:"DELETE" });
        toast("Draft deleted."); refresh(); break;
      }
      case "effect-contract-deprecate": {
        const [contractId, version] = id.split("|");
        await api("/effectplane/contracts/" + encodeURIComponent(contractId) + "/" + encodeURIComponent(version) + "/deprecate", { method:"POST", body:{} });
        toast("Contract deprecated."); refresh(); break;
      }
      case "effect-resolve": effectResolve(id, "ACCEPT_REMOTE"); break;
      case "effect-compensate": effectResolve(id, "EXECUTE_COMPENSATION"); break;
      case "effect-quarantine": effectResolve(id, "QUARANTINE"); break;
      case "effect-manual": effectResolve(id, "MANUAL_OVERRIDE"); break;
    }
  } catch (error) { toast(error.message, true); }
}
document.addEventListener("click", handle);
document.addEventListener("submit",async event=>{
  if(event.target.id!=="refund-request-form")return;
  event.preventDefault();
  const form=event.target,error=form.querySelector("[role=alert]"),submit=form.querySelector("button[type=submit]");
  error.hidden=true;submit.disabled=true;submit.setAttribute("aria-busy","true");
  try { const data=new FormData(form);refundIdempotencyKey=refundIdempotencyKey||readRefundKey()||uuid();refundKeySaved(refundIdempotencyKey);await api("/refunds",{method:"POST",headers:{"Idempotency-Key":refundIdempotencyKey},body:{payment_id:data.get("payment_id"),amount:Number(data.get("amount"))}});toast("Refund request recorded.");form.reset();refundIdempotencyKey=null;refundKeySaved(null);refresh(); }
  catch(err){if(err.status) { refundIdempotencyKey=null;refundKeySaved(null); }error.textContent=err.message;error.hidden=false;}
  finally{submit.disabled=false;submit.removeAttribute("aria-busy");}
});
document.addEventListener("change", event => {
  const target = event.target;
  if (target.id === "run-filter") {
    runFilter = target.value;
    renderPage();
    $("#run-filter")?.focus();
  } else if (target.dataset?.capability) {
    policyDrafts.set(target.dataset.capability, target.value);
  }
});
document.addEventListener("input",event=>{if(event.target.form?.id==="refund-request-form"){refundIdempotencyKey=null;refundKeySaved(null);}});
try {
  const theme = localStorage.getItem("agentkernel-theme");
  if (["light","dark"].includes(theme)) document.documentElement.dataset.theme = theme;
} catch { /* optional preference */ }
setAuthMode("login");
if (!EFFECTPLANE_ENABLED) $("[data-page='effects']").hidden = true;
if (!REFUNDS_ENABLED) $("[data-page='refunds']").hidden = true;
if (session) showApp();
else if (typeof window !== "undefined" && window.location) {
  api("/auth/session", {auth:false}).then(identity => {
    if (!session) { session=identity; showApp(); }
  }).catch(error => { if (error.status !== 401) toast(error.message,true); });
}
setInterval(() => refresh({ background:true }), 10000);
