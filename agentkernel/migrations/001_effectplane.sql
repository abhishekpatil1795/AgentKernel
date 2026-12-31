-- Additive EffectPlane ledger schema. Safe to apply repeatedly.
CREATE TABLE IF NOT EXISTS effect_contracts (
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    contract_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    status TEXT NOT NULL CHECK (status IN ('draft','active','deprecated')),
    effect_class TEXT NOT NULL CHECK (effect_class IN ('READ','LOCAL_TX','IDEMPOTENT_WRITE','REVERSIBLE_VIA_COMPENSATION','IRREVERSIBLE')),
    contract_json JSONB NOT NULL,
    schema_sha256 CHAR(64) NOT NULL CHECK (schema_sha256 ~ '^[0-9a-f]{64}$'),
    created_by TEXT NOT NULL,
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, contract_id, version),
    FOREIGN KEY (tenant_id, created_by) REFERENCES users(tenant_id, id),
    FOREIGN KEY (tenant_id, approved_by) REFERENCES users(tenant_id, id)
);

CREATE OR REPLACE FUNCTION trg_effect_contract_invariants_fn() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.contract_id IS DISTINCT FROM OLD.contract_id
       OR NEW.version IS DISTINCT FROM OLD.version
       OR NEW.effect_class IS DISTINCT FROM OLD.effect_class
       OR NEW.contract_json IS DISTINCT FROM OLD.contract_json
       OR NEW.schema_sha256 IS DISTINCT FROM OLD.schema_sha256
       OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
        RAISE EXCEPTION 'effect contract version is immutable' USING ERRCODE='23514';
    END IF;
    IF OLD.status='active' AND NEW.status NOT IN ('active','deprecated') THEN
        RAISE EXCEPTION 'active effect contract cannot be rewound' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$fn$;
DROP TRIGGER IF EXISTS trg_effect_contract_invariants ON effect_contracts;
CREATE TRIGGER trg_effect_contract_invariants BEFORE UPDATE ON effect_contracts
    FOR EACH ROW EXECUTE FUNCTION trg_effect_contract_invariants_fn();

CREATE TABLE IF NOT EXISTS effect_intents (
    intent_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    contract_id TEXT NOT NULL,
    contract_version INTEGER NOT NULL,
    effect_class TEXT NOT NULL CHECK (effect_class IN ('READ','LOCAL_TX','IDEMPOTENT_WRITE','REVERSIBLE_VIA_COMPENSATION','IRREVERSIBLE')),
    operation_handler TEXT NOT NULL,
    idempotency_key TEXT,
    idempotency_expires_at TIMESTAMPTZ,
    canonical_payload_sha256 CHAR(64) NOT NULL CHECK (canonical_payload_sha256 ~ '^[0-9a-f]{64}$'),
    canonical_args JSONB NOT NULL,
    target_resource_id TEXT NOT NULL,
    approval_digest_sha256 CHAR(64) CHECK (approval_digest_sha256 IS NULL OR approval_digest_sha256 ~ '^[0-9a-f]{64}$'),
    precondition_etag TEXT,
    fencing_token BIGINT NOT NULL DEFAULT 0 CHECK (fencing_token >= 0),
    outcome_state TEXT NOT NULL CHECK (outcome_state IN ('NOT_DISPATCHED','REJECTED_NO_EFFECT','INDETERMINATE','CONFIRMED','PARTIAL_OR_CONFLICT')),
    dispatch_phase TEXT NOT NULL CHECK (dispatch_phase IN ('PLANNED','AWAITING_APPROVAL','DISPATCHED','RECONCILING','COMPENSATING','ESCALATED','FINALIZED')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_reconcile_at TIMESTAMPTZ,
    reconcile_worker_id TEXT,
    reconcile_lease_until TIMESTAMPTZ,
    compensation_parent_intent_id UUID,
    compensation_parent_fencing_token BIGINT,
    external_ref TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, run_id, node_id),
    UNIQUE (tenant_id, idempotency_key),
    UNIQUE (tenant_id, intent_id),
    CHECK (dispatch_phase NOT IN ('DISPATCHED','RECONCILING','COMPENSATING','ESCALATED') OR outcome_state <> 'NOT_DISPATCHED'),
    CHECK (dispatch_phase <> 'COMPENSATING' OR outcome_state = 'CONFIRMED'),
    CHECK (dispatch_phase <> 'FINALIZED' OR outcome_state <> 'INDETERMINATE'),
    FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id),
    FOREIGN KEY (tenant_id, compensation_parent_intent_id) REFERENCES effect_intents(tenant_id, intent_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, contract_id, contract_version) REFERENCES effect_contracts(tenant_id, contract_id, version)
);
CREATE INDEX IF NOT EXISTS effect_intents_reconcile_queue
    ON effect_intents(next_reconcile_at)
    WHERE dispatch_phase IN ('DISPATCHED','RECONCILING','COMPENSATING');
CREATE INDEX IF NOT EXISTS effect_intents_tenant_phase_updated
    ON effect_intents(tenant_id, dispatch_phase, updated_at DESC);

-- Action approvals are digest-bound and may be consumed exactly once at dispatch.
CREATE TABLE IF NOT EXISTS effect_action_approvals (
    approval_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    canonical_payload_sha256 CHAR(64) NOT NULL CHECK (canonical_payload_sha256 ~ '^[0-9a-f]{64}$'),
    approved_by TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, run_id, node_id, canonical_payload_sha256),
    FOREIGN KEY (tenant_id, run_id) REFERENCES runs(tenant_id, id),
    FOREIGN KEY (tenant_id, approved_by) REFERENCES users(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS effect_action_approvals_pending
    ON effect_action_approvals(tenant_id, run_id, node_id, expires_at) WHERE consumed_at IS NULL;

CREATE OR REPLACE FUNCTION trg_effect_intent_invariants_fn() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NEW.fencing_token < OLD.fencing_token THEN
        RAISE EXCEPTION 'effect intent fencing token cannot decrease' USING ERRCODE='23514';
    END IF;
    IF OLD.dispatch_phase NOT IN ('PLANNED','AWAITING_APPROVAL') THEN
        IF NEW.canonical_payload_sha256 IS DISTINCT FROM OLD.canonical_payload_sha256
           OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
           OR NEW.idempotency_expires_at IS DISTINCT FROM OLD.idempotency_expires_at
           OR NEW.operation_handler IS DISTINCT FROM OLD.operation_handler
           OR NEW.canonical_args IS DISTINCT FROM OLD.canonical_args
           OR NEW.target_resource_id IS DISTINCT FROM OLD.target_resource_id
           OR NEW.contract_id IS DISTINCT FROM OLD.contract_id
           OR NEW.contract_version IS DISTINCT FROM OLD.contract_version
           OR NEW.effect_class IS DISTINCT FROM OLD.effect_class
           OR NEW.approval_digest_sha256 IS DISTINCT FROM OLD.approval_digest_sha256
           OR NEW.precondition_etag IS DISTINCT FROM OLD.precondition_etag THEN
            RAISE EXCEPTION 'effect intent payload, digest, target and idempotency key are immutable after dispatch boundary' USING ERRCODE='23514';
        END IF;
        IF NEW.dispatch_phase IN ('PLANNED','AWAITING_APPROVAL') OR NEW.outcome_state='NOT_DISPATCHED' THEN
            RAISE EXCEPTION 'effect intent state cannot rewind before dispatch' USING ERRCODE='23514';
        END IF;
    END IF;
    IF OLD.dispatch_phase='FINALIZED' AND NEW.dispatch_phase IS DISTINCT FROM 'FINALIZED' THEN
        RAISE EXCEPTION 'finalized effect intent cannot be reopened' USING ERRCODE='23514';
    END IF;
    IF NEW.attempt_count < OLD.attempt_count THEN
        RAISE EXCEPTION 'effect intent attempt count cannot decrease' USING ERRCODE='23514';
    END IF;
    IF OLD.outcome_state='CONFIRMED' AND NEW.outcome_state IN ('NOT_DISPATCHED','REJECTED_NO_EFFECT','INDETERMINATE') THEN
        RAISE EXCEPTION 'confirmed effect outcome cannot be rewound' USING ERRCODE='23514';
    END IF;
    IF OLD.outcome_state='REJECTED_NO_EFFECT' AND NEW.outcome_state IN ('NOT_DISPATCHED','INDETERMINATE','CONFIRMED') THEN
        RAISE EXCEPTION 'rejected effect outcome cannot be retried as the same intent' USING ERRCODE='23514';
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END;
$fn$;
DROP TRIGGER IF EXISTS trg_effect_intent_invariants ON effect_intents;
CREATE TRIGGER trg_effect_intent_invariants
    BEFORE UPDATE ON effect_intents
    FOR EACH ROW EXECUTE FUNCTION trg_effect_intent_invariants_fn();

CREATE TABLE IF NOT EXISTS effect_receipts (
    receipt_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    intent_id UUID NOT NULL,
    receipt_kind TEXT NOT NULL CHECK (receipt_kind IN ('DISPATCH_RESPONSE','TRANSPORT_ERROR','WEBHOOK','LOOKUP','COMPENSATION','HUMAN_RESOLUTION')),
    http_status INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    external_etag TEXT,
    raw_body_sha256 CHAR(64) CHECK (raw_body_sha256 IS NULL OR raw_body_sha256 ~ '^[0-9a-f]{64}$'),
    normalized_evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    dedupe_key TEXT,
    audit_event_ref TEXT,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, intent_id) REFERENCES effect_intents(tenant_id, intent_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS effect_receipts_dedupe_key
    ON effect_receipts(tenant_id, dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS effect_receipts_tenant_intent_observed
    ON effect_receipts(tenant_id, intent_id, observed_at, receipt_id);

CREATE OR REPLACE FUNCTION reject_effect_receipt_mutation_fn() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'effect receipts are append-only' USING ERRCODE='23514';
END;
$fn$;
DROP TRIGGER IF EXISTS effect_receipts_append_only ON effect_receipts;
CREATE TRIGGER effect_receipts_append_only
    BEFORE UPDATE OR DELETE ON effect_receipts
    FOR EACH ROW EXECUTE FUNCTION reject_effect_receipt_mutation_fn();

CREATE TABLE IF NOT EXISTS effect_budget_holds (
    hold_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    intent_id UUID NOT NULL UNIQUE,
    reserved_amount NUMERIC(18,6) NOT NULL CHECK (reserved_amount >= 0),
    settled_amount NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (settled_amount >= 0),
    released_amount NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (released_amount >= 0),
    hold_state TEXT NOT NULL CHECK (hold_state IN ('RESERVED','HELD_INDETERMINATE','SETTLED','RELEASED')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (settled_amount + released_amount <= reserved_amount),
    CHECK (hold_state NOT IN ('SETTLED','RELEASED') OR settled_amount + released_amount = reserved_amount),
    FOREIGN KEY (tenant_id, intent_id) REFERENCES effect_intents(tenant_id, intent_id) ON DELETE RESTRICT
);

CREATE OR REPLACE FUNCTION trg_effect_budget_hold_invariants_fn() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.intent_id IS DISTINCT FROM OLD.intent_id
       OR NEW.reserved_amount IS DISTINCT FROM OLD.reserved_amount THEN
        RAISE EXCEPTION 'effect budget hold identity and reservation are immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.settled_amount < OLD.settled_amount OR NEW.released_amount < OLD.released_amount THEN
        RAISE EXCEPTION 'effect budget settlement and release amounts cannot decrease' USING ERRCODE='23514';
    END IF;
    IF OLD.hold_state='RESERVED' AND NEW.hold_state NOT IN ('RESERVED','HELD_INDETERMINATE','SETTLED','RELEASED') THEN
        RAISE EXCEPTION 'invalid effect budget hold transition' USING ERRCODE='23514';
    END IF;
    IF OLD.hold_state='HELD_INDETERMINATE' AND NEW.hold_state NOT IN ('HELD_INDETERMINATE','SETTLED','RELEASED') THEN
        RAISE EXCEPTION 'held effect budget cannot rewind' USING ERRCODE='23514';
    END IF;
    IF OLD.hold_state IN ('SETTLED','RELEASED') AND NEW.hold_state IS DISTINCT FROM OLD.hold_state THEN
        RAISE EXCEPTION 'terminal effect budget holds cannot change state' USING ERRCODE='23514';
    END IF;
    IF NEW.hold_state IN ('SETTLED','RELEASED')
       AND NEW.settled_amount + NEW.released_amount <> NEW.reserved_amount THEN
        RAISE EXCEPTION 'terminal effect budget hold must conserve reservation' USING ERRCODE='23514';
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END;
$fn$;
DROP TRIGGER IF EXISTS trg_effect_budget_hold_invariants ON effect_budget_holds;
CREATE TRIGGER trg_effect_budget_hold_invariants
    BEFORE UPDATE ON effect_budget_holds
    FOR EACH ROW EXECUTE FUNCTION trg_effect_budget_hold_invariants_fn();

CREATE TABLE IF NOT EXISTS effect_escalations (
    escalation_id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    intent_id UUID NOT NULL,
    reason_code TEXT NOT NULL,
    expected_state JSONB NOT NULL,
    observed_state JSONB NOT NULL,
    resolution_action TEXT CHECK (resolution_action IS NULL OR resolution_action IN ('ACCEPT_REMOTE','EXECUTE_COMPENSATION','QUARANTINE','MANUAL_OVERRIDE')),
    resolved_by TEXT,
    resolution_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    CHECK ((resolved_at IS NULL) = (resolution_action IS NULL)),
    FOREIGN KEY (tenant_id, intent_id) REFERENCES effect_intents(tenant_id, intent_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id, resolved_by) REFERENCES users(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS effect_escalations_tenant_open
    ON effect_escalations(tenant_id, created_at DESC) WHERE resolved_at IS NULL;
