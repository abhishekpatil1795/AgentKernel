# Dashboard verification evidence

## Result

**PASS — application logic and live API integration.** The dashboard JavaScript and its reproducible Node smoke harness pass syntax checks. The harness ran against a real FastAPI process and a separate trusted worker process using a new temporary SQLite database; the API, worker, and database were not mocked.

The harness uses a minimal DOM test double in a Node VM. It is **not** a browser, accessibility, visual, or CSS test. No screenshot was produced.

### Observed conditions

- Linux x86-64, Python 3.12.16, Node.js 24.24.0.
- FastAPI 0.141.1, Uvicorn 0.52.1, SQLite 3.55.0.
- Disposable SQLite database; a new synthetic tenant and random test credentials generated within each harness run.
- API bound to `127.0.0.1:18765`; separate worker `dom-harness-worker`; no paid or external model services.
- HTTP readiness and static route checks used an HTTPX client with `trust_env=False`, avoiding outbound proxies.

### Observed results

| Check | Result |
| --- | --- |
| `node --check agentkernel/static/app.js` | Pass |
| `node --check tests/ui-smoke.cjs` | Pass |
| `GET /`, `GET /static/app.js`, `GET /static/styles.css` | 200; HTML, JavaScript, CSS content types |
| Static content security policy | `default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'` |
| Register owner, readiness query | Pass |
| Demo provisioning dialog handler | Pass: policies, agent version, workflow version registered |
| Workflow launch dialog handler | Pass: run reached `WAITING_APPROVAL` |
| Create and sign in as separate approver | Pass |
| Approval dialog and decision handler | Pass: run reached `COMPLETED` |
| Inspect run output | Pass: mock backup provider present |
| Recorded replay and all nine page-render functions | Pass: expected content and no API error cards |
| Actual Chromium interaction and screenshots | **Not verified**: executable absent |

Observed harness output:

```text
Testing dashboard logic against http://127.0.0.1:18765 with a new synthetic tenant.
PASS: dashboard logic + real API, owner/approver, fallback, replay, all nine page render functions
```

## Reproduce

Run from the repository root in Bash with Python dependencies installed (see `requirements.txt`) and Node.js 18 or newer. The harness makes real test writes; use a disposable database, **not** an existing workspace.

```bash
node --check agentkernel/static/app.js
node --check tests/ui-smoke.cjs

tmp_dir="$(mktemp -d)"
export AGENTKERNEL_DB="$tmp_dir/ui-smoke.sqlite"
export BASE_URL="http://127.0.0.1:18765"
python -m agentkernel --host 127.0.0.1 --port 18765 &
api_pid=$!
python -m agentkernel.worker --id dom-harness-worker &
worker_pid=$!
trap 'kill "$api_pid" "$worker_pid" 2>/dev/null || true; wait "$api_pid" "$worker_pid" 2>/dev/null || true; rm -rf "$tmp_dir"' EXIT

# Wait for readiness before running the smoke test.
for i in $(seq 1 100); do
  curl --noproxy '*' -fsS "$BASE_URL/api/v1/health/ready" && break
  sleep 0.1
done

for route in / /static/app.js /static/styles.css; do
  curl --noproxy '*' -fsS -D - "$BASE_URL$route" -o /dev/null
done
node tests/ui-smoke.cjs
```

The observed execution used the same API/worker commands via Python subprocess management and a temporary directory, rather than the equivalent Bash process setup above.

## Rendering limitation

An actual browser smoke test was attempted using Playwright's Chromium launcher with `executable_path="/usr/bin/chromium"`, headless mode, and the loopback service. The launcher failed before opening a page:

```text
/usr/bin/chromium: 153: exec: /usr/lib/chromium/chromium: not found
```

`/usr/lib/chromium` is a symlink to an empty browser directory, and the Playwright browser cache also did not contain a usable executable. Consequently the following remain unverified: HTML layout at desktop/mobile sizes, browser DOM selectors and focus behavior, CSS rendering, strict CSP enforcement inside an actual browser, keyboard navigation, and screenshots. The Node VM harness verifies application logic against real API state; it does not replace a browser E2E test. It does not execute the auth form's real browser submission or test every mutation path. No production suitability is implied by this test.
