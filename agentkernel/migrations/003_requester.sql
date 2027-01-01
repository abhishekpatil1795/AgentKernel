ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS requested_by TEXT;
ALTER TABLE refund_requests ADD CONSTRAINT refund_requester_fk
    FOREIGN KEY (tenant_id,requested_by) REFERENCES users(tenant_id,id);
