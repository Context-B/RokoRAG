-- migrate:up
-- Receipts only: the source history remains owned and expired by Keycloak.
CREATE TABLE admin.keycloak_audit_receipts (
    source_kind text NOT NULL CHECK (source_kind IN ('user', 'admin')),
    realm_id text NOT NULL,
    source_id text NOT NULL,
    event_uuid uuid NOT NULL,
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_kind, realm_id, source_id)
);
CREATE TABLE admin.keycloak_audit_status (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    checked_at timestamptz,
    last_delivery_at timestamptz,
    outage_since timestamptz,
    pending_count bigint NOT NULL DEFAULT 0,
    oldest_pending_at timestamptz,
    error_code text NOT NULL DEFAULT '',
    probe_client_id text,
    possible_history_loss boolean NOT NULL DEFAULT false
);
INSERT INTO admin.keycloak_audit_status(singleton) VALUES (true);
-- migrate:down
-- Forward-only: preserve delivery receipts and outage evidence.
