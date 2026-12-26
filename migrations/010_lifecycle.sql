DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ds_custodian') THEN
        CREATE ROLE ds_custodian NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END $$;

ALTER TABLE sessions ADD COLUMN network text;
CREATE INDEX sessions_network ON sessions(network,account);
CREATE POLICY credential_owner ON sessions TO ds_custodian
    USING (network=current_setting('ds.network',true))
    WITH CHECK (network=current_setting('ds.network',true));
GRANT SELECT, DELETE, UPDATE(revoked) ON sessions TO ds_custodian;
GRANT SELECT(network,store,active) ON stores TO ds_training, ds_forecast;
CREATE POLICY enabled ON stores AS RESTRICTIVE TO ds_app,ds_training,ds_forecast
    USING (active) WITH CHECK (active);
GRANT UPDATE(active) ON stores TO ds_custodian;

DO $$
DECLARE
    tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY[
        'stores','shifts','cards','event_keys','events','balances','snapshots','plans','jobs',
        'audit','signals','mappings','imports','exceptions','samples','forecasts','calculations',
        'health_checks','trials','trial_results','terms','charges','bundles','deployments','traces'
    ] LOOP
        EXECUTE format('GRANT SELECT,DELETE ON %I TO ds_custodian',tab);
        EXECUTE format('CREATE POLICY lifecycle ON %I TO ds_custodian USING (network=current_setting(''ds.network'',true)) WITH CHECK (network=current_setting(''ds.network'',true))',tab);
        IF tab <> 'stores' THEN
            EXECUTE format('CREATE POLICY enabled ON %I AS RESTRICTIVE TO ds_app,ds_training,ds_forecast USING (EXISTS (SELECT 1 FROM stores WHERE network=current_setting(''ds.network'',true) AND store=current_setting(''ds.store'',true) AND active))',tab);
        END IF;
    END LOOP;
END $$;
