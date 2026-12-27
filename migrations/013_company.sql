CREATE TABLE companies (
    network text PRIMARY KEY,
    revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0),
    brand jsonb
);

CREATE TABLE personnel (
    network text NOT NULL REFERENCES companies,
    actor text NOT NULL,
    roles text[] NOT NULL,
    locations text[] NOT NULL,
    invitation text UNIQUE,
    expires timestamptz,
    credential text UNIQUE,
    otp text,
    enabled boolean NOT NULL DEFAULT false,
    PRIMARY KEY (network,actor),
    CHECK ((invitation IS NULL) = (expires IS NULL)),
    CHECK (NOT enabled OR (credential IS NOT NULL AND invitation IS NULL AND cardinality(locations)>0))
);

CREATE TABLE channels (
    network text NOT NULL REFERENCES companies,
    store text NOT NULL,
    schedule jsonb NOT NULL,
    token text NOT NULL,
    digest text NOT NULL UNIQUE,
    PRIMARY KEY (network,store),
    FOREIGN KEY (network,store) REFERENCES stores
);

DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['companies','personnel','channels'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',tab);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',tab);
        EXECUTE format('CREATE POLICY company ON %I TO ds_app,ds_custodian USING (network=current_setting(''ds.network'',true)) WITH CHECK (network=current_setting(''ds.network'',true))',tab);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I TO ds_app',tab);
        EXECUTE format('GRANT SELECT, DELETE ON %I TO ds_custodian',tab);
    END LOOP;
END $$;

GRANT UPDATE(body) ON stores TO ds_app;
GRANT SELECT(network,store,digest) ON channels TO ds_forecast;
CREATE POLICY forecast_channel ON channels FOR SELECT TO ds_forecast USING (
    network=current_setting('ds.network',true) AND digest=current_setting('ds.access',true)
);
