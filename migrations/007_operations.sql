ALTER TABLE shifts ADD COLUMN cash_paused boolean NOT NULL DEFAULT false;
CREATE INDEX job_kinds ON jobs(network,store,kind,due) WHERE done IS NULL;
CREATE INDEX audit_time ON audit(network,store,at);
CREATE INDEX imports_time ON imports(network,store,shift);
CREATE TABLE health_checks (
    network text NOT NULL,
    store text NOT NULL,
    minute bigint NOT NULL,
    available boolean NOT NULL,
    elapsed_ms integer NOT NULL,
    PRIMARY KEY (network,store,minute),
    FOREIGN KEY (network,store) REFERENCES stores
);
SELECT ds_protect('health_checks');
GRANT SELECT, INSERT ON health_checks TO ds_app;
