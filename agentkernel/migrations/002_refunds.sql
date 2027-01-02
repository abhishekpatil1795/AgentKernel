CREATE TABLE IF NOT EXISTS refund_requests (
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    request_id UUID NOT NULL,
    payment_id TEXT NOT NULL,
    amount BIGINT NOT NULL CHECK(amount > 0),
    status TEXT NOT NULL,
    approval_required BOOLEAN NOT NULL,
    approved_by TEXT,
    provider_refund_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant_id, request_id)
);
ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS provider_binding TEXT;
ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS reason TEXT;
ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS assessment JSONB;

CREATE TABLE IF NOT EXISTS refund_audit (
    tenant_id TEXT NOT NULL,
    seq BIGSERIAL,
    request_id UUID NOT NULL,
    event TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant_id, seq),
    FOREIGN KEY(tenant_id, request_id) REFERENCES refund_requests(tenant_id, request_id)
);
CREATE INDEX IF NOT EXISTS refund_pending ON refund_requests(updated_at)
    WHERE status IN ('ASSESSING','READY','PROCESSING','CHECKING');
CREATE INDEX IF NOT EXISTS refund_payment ON refund_requests(tenant_id, payment_id);
CREATE INDEX IF NOT EXISTS refund_audit_request ON refund_audit(tenant_id, request_id, seq);

-- The local stand-in shares provider state across API, worker and reconciler restarts.
CREATE TABLE IF NOT EXISTS refund_fake_effects (
    idempotency_key TEXT PRIMARY KEY,
    refund_id TEXT NOT NULL UNIQUE,
    payment_id TEXT NOT NULL,
    amount BIGINT NOT NULL
);
