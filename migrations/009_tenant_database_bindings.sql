-- Durable control-plane tenant/database registry. No credentials are stored here.
CREATE TABLE IF NOT EXISTS tenant_database_bindings (
    org_id TEXT NOT NULL,
    database_id TEXT NOT NULL,
    connector_type TEXT NOT NULL,
    target TEXT NOT NULL,
    secret_ref TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'provisioning',
    configuration_version BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, database_id),
    CONSTRAINT tenant_database_bindings_org_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT tenant_database_bindings_database_nonempty CHECK (btrim(database_id) <> ''),
    CONSTRAINT tenant_database_bindings_connector_nonempty CHECK (btrim(connector_type) <> ''),
    CONSTRAINT tenant_database_bindings_target_nonempty CHECK (btrim(target) <> ''),
    CONSTRAINT tenant_database_bindings_secret_nonempty CHECK (btrim(secret_ref) <> ''),
    CONSTRAINT tenant_database_bindings_status_valid
        CHECK (status IN ('provisioning', 'active', 'disabled', 'retiring')),
    CONSTRAINT tenant_database_bindings_version_positive CHECK (configuration_version > 0),
    CONSTRAINT tenant_database_bindings_no_credentials
        CHECK (target !~* '(^|://)[^/@:]+:[^/@]+@')
);
CREATE UNIQUE INDEX IF NOT EXISTS tenant_database_bindings_secret_ref_idx
    ON tenant_database_bindings (secret_ref);
CREATE INDEX IF NOT EXISTS tenant_database_bindings_org_status_idx
    ON tenant_database_bindings (org_id, database_id, status);

CREATE TABLE IF NOT EXISTS tenant_binding_events (
    event_id BIGSERIAL PRIMARY KEY,
    org_id TEXT NOT NULL,
    database_id TEXT NOT NULL,
    configuration_version BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (org_id, database_id, configuration_version)
);
CREATE INDEX IF NOT EXISTS tenant_binding_events_org_version_idx
    ON tenant_binding_events (org_id, configuration_version);

CREATE OR REPLACE FUNCTION notify_tenant_binding_event()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'tenant_binding_events',
        json_build_object(
            'event_id', NEW.event_id,
            'org_id', NEW.org_id,
            'database_id', NEW.database_id,
            'configuration_version', NEW.configuration_version,
            'event_type', NEW.event_type,
            'occurred_at', NEW.occurred_at
        )::text
    );
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS tenant_binding_event_notify ON tenant_binding_events;
CREATE TRIGGER tenant_binding_event_notify
    AFTER INSERT ON tenant_binding_events
    FOR EACH ROW EXECUTE FUNCTION notify_tenant_binding_event();

CREATE OR REPLACE FUNCTION tenant_binding_version_guard()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.configuration_version <= OLD.configuration_version THEN
            RAISE EXCEPTION 'tenant binding configuration_version must increase';
        END IF;
        NEW.updated_at := now();
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS tenant_binding_version_guard ON tenant_database_bindings;
CREATE TRIGGER tenant_binding_version_guard
    BEFORE UPDATE ON tenant_database_bindings
    FOR EACH ROW EXECUTE FUNCTION tenant_binding_version_guard();

ALTER TABLE tenant_database_bindings ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_database_bindings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_database_bindings_tenant_isolation ON tenant_database_bindings;
CREATE POLICY tenant_database_bindings_tenant_isolation ON tenant_database_bindings
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

ALTER TABLE tenant_binding_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_binding_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_binding_events_tenant_isolation ON tenant_binding_events;
CREATE POLICY tenant_binding_events_tenant_isolation ON tenant_binding_events
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
