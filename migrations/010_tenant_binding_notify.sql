-- Low-latency cache invalidation channel for tenant binding changes.
-- Publications go to the tenant_binding_changes channel; consumers
-- invalidate their versioned cache on receipt.
CREATE OR REPLACE FUNCTION tenant_binding_notify()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    channel_name TEXT := 'tenant_binding_changes';
    payload TEXT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        payload = json_build_object(
            'org_id', NEW.org_id,
            'database_id', NEW.database_id,
            'configuration_version', NEW.configuration_version,
            'event_type', 'binding.created',
            'status', NEW.status
        )::text;
    ELSIF TG_OP = 'UPDATE' THEN
        payload = json_build_object(
            'org_id', NEW.org_id,
            'database_id', NEW.database_id,
            'configuration_version', NEW.configuration_version,
            'event_type', 'binding.updated',
            'status', NEW.status,
            'old_status', OLD.status
        )::text;
    ELSIF TG_OP = 'DELETE' THEN
        payload = json_build_object(
            'org_id', OLD.org_id,
            'database_id', OLD.database_id,
            'configuration_version', OLD.configuration_version,
            'event_type', 'binding.deleted',
            'status', OLD.status
        )::text;
    END IF;
    PERFORM pg_notify(channel_name, payload);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tenant_binding_notify_trigger ON tenant_database_bindings;
CREATE TRIGGER tenant_binding_notify_trigger
    AFTER INSERT OR UPDATE OR DELETE ON tenant_database_bindings
    FOR EACH ROW EXECUTE FUNCTION tenant_binding_notify();
