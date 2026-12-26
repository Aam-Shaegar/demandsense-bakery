DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ds_app') THEN
        CREATE ROLE ds_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ds_forecast') THEN
        CREATE ROLE ds_forecast NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ds_training') THEN
        CREATE ROLE ds_training NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END $$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE TABLE stores (
    network text NOT NULL,
    store text NOT NULL,
    body jsonb NOT NULL,
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY (network, store),
    CHECK (body->>'id'=store)
);

CREATE TABLE shifts (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    body jsonb NOT NULL,
    generation bigint NOT NULL DEFAULT 0,
    revision integer NOT NULL DEFAULT 0,
    complete_to timestamptz,
    closed_at timestamptz,
    PRIMARY KEY (network, store, id),
    FOREIGN KEY (network, store) REFERENCES stores,
    CHECK (body->>'id'=id AND body->>'store'=store)
);

CREATE TABLE cards (
    network text NOT NULL,
    store text NOT NULL,
    sku text NOT NULL,
    revision integer NOT NULL CHECK (revision>0),
    valid_from timestamptz NOT NULL,
    body jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    PRIMARY KEY (network, store, sku, revision),
    FOREIGN KEY (network, store) REFERENCES stores,
    CHECK (body->>'sku'=sku AND (body->>'version')::integer=revision)
);

CREATE TABLE event_keys (
    network text NOT NULL,
    store text NOT NULL,
    source text NOT NULL,
    external_key text NOT NULL,
    shift text NOT NULL,
    PRIMARY KEY (network, store, source, external_key),
    UNIQUE (network, store, source, external_key, shift),
    FOREIGN KEY (network, store, shift) REFERENCES shifts
);

CREATE TABLE events (
    network text NOT NULL,
    store text NOT NULL,
    source text NOT NULL,
    external_key text NOT NULL,
    revision integer NOT NULL CHECK (revision>0),
    shift text NOT NULL,
    occurred timestamptz NOT NULL,
    received timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network, store, source, external_key, revision),
    FOREIGN KEY (network, store, source, external_key, shift) REFERENCES event_keys (network, store, source, external_key, shift),
    CHECK (body->>'source'=source AND body->>'shift'=shift AND body->>'key'=external_key)
);

CREATE INDEX events_cut ON events (network, store, shift, received, source, external_key, revision DESC);

CREATE TABLE balances (
    network text NOT NULL,
    store text NOT NULL,
    shift text NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network, store, shift),
    FOREIGN KEY (network, store, shift) REFERENCES shifts
);

CREATE TABLE snapshots (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    shift text NOT NULL,
    cut timestamptz NOT NULL,
    object_key text NOT NULL,
    digest text NOT NULL CHECK (length(digest)=64),
    sources jsonb NOT NULL,
    PRIMARY KEY (network, store, id),
    FOREIGN KEY (network, store, shift) REFERENCES shifts
);

CREATE TABLE plans (
    network text NOT NULL,
    store text NOT NULL,
    shift text NOT NULL,
    revision integer NOT NULL CHECK (revision>0),
    body jsonb NOT NULL,
    snapshot text,
    created_at timestamptz NOT NULL,
    PRIMARY KEY (network, store, shift, revision),
    FOREIGN KEY (network, store, shift) REFERENCES shifts,
    FOREIGN KEY (network, store, snapshot) REFERENCES snapshots,
    CHECK ((body->>'revision')::integer=revision AND body->>'shift'=shift)
);

CREATE TABLE jobs (
    network text NOT NULL,
    store text NOT NULL,
    kind text NOT NULL,
    id text NOT NULL,
    body jsonb NOT NULL,
    queued timestamptz NOT NULL,
    due timestamptz NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    owner text,
    done timestamptz,
    receipt text,
    error text,
    PRIMARY KEY (network, store, kind, id),
    FOREIGN KEY (network, store) REFERENCES stores
);

CREATE INDEX jobs_due ON jobs (network, store, due) WHERE done IS NULL;

CREATE TABLE audit (
    network text NOT NULL,
    store text NOT NULL,
    id bigint GENERATED ALWAYS AS IDENTITY,
    actor text NOT NULL,
    at timestamptz NOT NULL,
    operation text NOT NULL,
    subject text NOT NULL,
    details jsonb NOT NULL,
    PRIMARY KEY (network, store, id),
    FOREIGN KEY (network, store) REFERENCES stores
);

CREATE TABLE signals (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    issued timestamptz NOT NULL,
    received timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network, store, id, issued),
    FOREIGN KEY (network, store) REFERENCES stores
);

CREATE FUNCTION ds_protect(tab regclass) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY',tab);
    EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY',tab);
    EXECUTE format('CREATE POLICY scoped ON %s USING (network=current_setting(''ds.network'',true) AND store=current_setting(''ds.store'',true)) WITH CHECK (network=current_setting(''ds.network'',true) AND store=current_setting(''ds.store'',true))',tab);
END $$;

SELECT ds_protect(name::regclass) FROM unnest(ARRAY['stores','shifts','cards','event_keys','events','balances','snapshots','plans','jobs','audit','signals']) AS name;

GRANT SELECT, INSERT ON stores, shifts, cards, event_keys, events, balances, snapshots, plans, jobs, audit, signals TO ds_app;
GRANT UPDATE ON shifts, balances, jobs TO ds_app;
GRANT SELECT ON snapshots TO ds_forecast;
GRANT SELECT ON snapshots, signals TO ds_training;
