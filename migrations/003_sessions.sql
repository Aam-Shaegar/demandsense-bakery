CREATE TABLE sessions (
    digest text PRIMARY KEY,
    account text NOT NULL,
    expires timestamptz NOT NULL,
    revoked boolean NOT NULL DEFAULT false
);

CREATE TABLE attempts (
    digest text NOT NULL,
    minute bigint NOT NULL,
    used integer NOT NULL,
    PRIMARY KEY (digest, minute)
);

CREATE TABLE otp_ticks (
    digest text PRIMARY KEY,
    last_tick bigint NOT NULL
);

DO $$
DECLARE
    tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['sessions','attempts','otp_ticks'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',tab);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',tab);
        EXECUTE format('CREATE POLICY credential ON %I USING (digest=current_setting(''ds.access'',true)) WITH CHECK (digest=current_setting(''ds.access'',true))',tab);
    END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE ON sessions, attempts, otp_ticks TO ds_app;
