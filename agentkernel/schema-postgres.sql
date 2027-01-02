CREATE TABLE IF NOT EXISTS tenants (
 id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL,
 budget INTEGER NOT NULL DEFAULT 1000 CHECK(budget>=0),
 spent INTEGER NOT NULL DEFAULT 0 CHECK(spent>=0),
 reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
 CHECK(spent+reserved<=budget)
);
CREATE TABLE IF NOT EXISTS users (
 tenant_id TEXT NOT NULL REFERENCES tenants(id), id TEXT NOT NULL, username TEXT NOT NULL,
 password TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('owner','approver')),
 PRIMARY KEY(tenant_id,id), UNIQUE(tenant_id,username)
);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL,
 FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS oidc_login_states (
 state TEXT PRIMARY KEY, nonce TEXT NOT NULL, verifier TEXT NOT NULL, issuer TEXT NOT NULL,
 metadata TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
 id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,
 name TEXT NOT NULL, scopes TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
 expires_at DOUBLE PRECISION NOT NULL, revoked_at DOUBLE PRECISION,
 FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS api_key_rate_windows (
 digest TEXT PRIMARY KEY, window_start BIGINT NOT NULL, request_count INTEGER NOT NULL CHECK(request_count>=0)
);
CREATE TABLE IF NOT EXISTS stripe_webhook_events (
 event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, received_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_rate_windows (
 client_digest TEXT PRIMARY KEY, window_start BIGINT NOT NULL, request_count INTEGER NOT NULL CHECK(request_count>=0)
);
CREATE TABLE IF NOT EXISTS agents (
 tenant_id TEXT NOT NULL REFERENCES tenants(id),id TEXT NOT NULL,name TEXT NOT NULL,
 version INTEGER NOT NULL, capabilities TEXT NOT NULL, providers TEXT NOT NULL,
 PRIMARY KEY(tenant_id,id), UNIQUE(tenant_id,name,version),
 rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE TABLE IF NOT EXISTS policies (
 tenant_id TEXT NOT NULL REFERENCES tenants(id), capability TEXT NOT NULL,
 effect TEXT NOT NULL CHECK(effect IN ('allow','deny','approval')), version INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(tenant_id,capability)
);
CREATE TABLE IF NOT EXISTS workflows (
 tenant_id TEXT NOT NULL,id TEXT NOT NULL,name TEXT NOT NULL,version INTEGER NOT NULL,
 agent_id TEXT NOT NULL,nodes TEXT NOT NULL,
 PRIMARY KEY(tenant_id,id), UNIQUE(tenant_id,name,version),
 FOREIGN KEY(tenant_id,agent_id) REFERENCES agents(tenant_id,id),
 rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE TABLE IF NOT EXISTS runs (
 tenant_id TEXT NOT NULL,id TEXT NOT NULL,workflow_id TEXT NOT NULL,submitted_by TEXT NOT NULL,
 idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, status TEXT NOT NULL,
 created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL, budget INTEGER NOT NULL CHECK(budget>=0),
 spent INTEGER NOT NULL DEFAULT 0 CHECK(spent>=0),reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
 priority INTEGER NOT NULL CHECK(priority BETWEEN 0 AND 10),
 CHECK(spent+reserved<=budget), PRIMARY KEY(tenant_id,id), UNIQUE(tenant_id,idempotency_key),
 FOREIGN KEY(tenant_id,workflow_id) REFERENCES workflows(tenant_id,id),
 FOREIGN KEY(tenant_id,submitted_by) REFERENCES users(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS steps (
 tenant_id TEXT NOT NULL,run_id TEXT NOT NULL,key TEXT NOT NULL, capability TEXT NOT NULL,
 args TEXT NOT NULL,depends_on TEXT NOT NULL, digest TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'QUEUED',
 attempts INTEGER NOT NULL DEFAULT 0, fence INTEGER NOT NULL DEFAULT 0,
 worker_id TEXT, lease_until DOUBLE PRECISION, reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved>=0),
 result TEXT,error TEXT,
 PRIMARY KEY(tenant_id,run_id,key), FOREIGN KEY(tenant_id,run_id) REFERENCES runs(tenant_id,id),
 rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX IF NOT EXISTS step_queue ON steps(status,lease_until);
CREATE INDEX IF NOT EXISTS tenant_runs ON runs(tenant_id,created_at);
CREATE TABLE IF NOT EXISTS approvals (
 tenant_id TEXT NOT NULL,id TEXT NOT NULL,run_id TEXT NOT NULL,step_key TEXT NOT NULL,
 digest TEXT NOT NULL,policy_version INTEGER NOT NULL,status TEXT NOT NULL,expires_at DOUBLE PRECISION NOT NULL,
 decided_by TEXT, PRIMARY KEY(tenant_id,id),
 FOREIGN KEY(tenant_id,run_id,step_key) REFERENCES steps(tenant_id,run_id,key),
 FOREIGN KEY(tenant_id,decided_by) REFERENCES users(tenant_id,id)
);
CREATE INDEX IF NOT EXISTS approval_step ON approvals(tenant_id,run_id,step_key);
CREATE TABLE IF NOT EXISTS ledger (
 tenant_id TEXT NOT NULL,run_id TEXT NOT NULL,step_key TEXT NOT NULL,reference TEXT NOT NULL,amount INTEGER NOT NULL,
 PRIMARY KEY(tenant_id,run_id,step_key), FOREIGN KEY(tenant_id,run_id,step_key) REFERENCES steps(tenant_id,run_id,key)
);
CREATE TABLE IF NOT EXISTS workers (
 id TEXT PRIMARY KEY,last_seen DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
 tenant_id TEXT NOT NULL REFERENCES tenants(id),seq INTEGER NOT NULL,kind TEXT NOT NULL,
 time DOUBLE PRECISION NOT NULL,run_id TEXT,details TEXT NOT NULL,prev_hash TEXT NOT NULL,hash TEXT NOT NULL,
 PRIMARY KEY(tenant_id,seq)
);

CREATE OR REPLACE FUNCTION reject_kernel_update() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'immutable kernel definition' USING ERRCODE='23514'; END; $fn$;
DROP TRIGGER IF EXISTS agent_immutable ON agents;
CREATE TRIGGER agent_immutable BEFORE UPDATE ON agents FOR EACH ROW EXECUTE FUNCTION reject_kernel_update();
DROP TRIGGER IF EXISTS flow_immutable ON workflows;
CREATE TRIGGER flow_immutable BEFORE UPDATE ON workflows FOR EACH ROW EXECUTE FUNCTION reject_kernel_update();
DROP TRIGGER IF EXISTS step_action_immutable ON steps;
CREATE TRIGGER step_action_immutable BEFORE UPDATE OF capability,args,depends_on,digest,tenant_id,run_id,key ON steps FOR EACH ROW EXECUTE FUNCTION reject_kernel_update();

CREATE TABLE IF NOT EXISTS rate_limit_events (
    digest TEXT NOT NULL,
    occurred_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_limit_digest ON rate_limit_events(digest);
CREATE INDEX IF NOT EXISTS rate_limit_expiry ON rate_limit_events(occurred_at);

CREATE TABLE IF NOT EXISTS invitations (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(id),
 username TEXT NOT NULL, digest TEXT UNIQUE, expires_at DOUBLE PRECISION NOT NULL,
 UNIQUE(tenant_id,username)
);

CREATE TABLE IF NOT EXISTS audit_heads (
 tenant_id TEXT PRIMARY KEY REFERENCES tenants(id), signature TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oidc_identities (
 issuer TEXT NOT NULL, subject TEXT NOT NULL, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,
 PRIMARY KEY(issuer,subject), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);

CREATE TABLE IF NOT EXISTS enrolled_approvers (
 tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,
 PRIMARY KEY(tenant_id,user_id), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);

CREATE TABLE IF NOT EXISTS agent_loops (
 tenant_id TEXT NOT NULL, run_id TEXT NOT NULL, config TEXT NOT NULL,
 deadline DOUBLE PRECISION NOT NULL, manifest TEXT NOT NULL,
 PRIMARY KEY(tenant_id,run_id), FOREIGN KEY(tenant_id,run_id) REFERENCES runs(tenant_id,id)
);
CREATE TABLE IF NOT EXISTS deferred_steps (
 tenant_id TEXT NOT NULL, run_id TEXT NOT NULL, step_key TEXT NOT NULL, template TEXT NOT NULL,
 PRIMARY KEY(tenant_id,run_id,step_key), FOREIGN KEY(tenant_id,run_id) REFERENCES runs(tenant_id,id)
);

CREATE TABLE IF NOT EXISTS agent_memory (
 tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,style TEXT NOT NULL,
 expires_at DOUBLE PRECISION NOT NULL,source TEXT NOT NULL,
 PRIMARY KEY(tenant_id,user_id), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id)
);
