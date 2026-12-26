CREATE TABLE bundles (
    network text NOT NULL,
    store text NOT NULL,
    version text NOT NULL,
    registered timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network,store,version),
    FOREIGN KEY (network,store) REFERENCES stores,
    CHECK (body->>'network'=network AND body->>'version'=version)
);
CREATE TABLE deployments (
    network text NOT NULL,
    store text NOT NULL,
    generation bigint NOT NULL,
    changed timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network,store,generation),
    FOREIGN KEY (network,store) REFERENCES stores
);
CREATE TABLE traces (
    network text NOT NULL,
    store text NOT NULL,
    request text NOT NULL,
    mode text NOT NULL,
    generation bigint NOT NULL,
    version text NOT NULL,
    occurred timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network,store,request,mode,generation),
    FOREIGN KEY (network,store) REFERENCES stores
);
CREATE INDEX traces_recent ON traces(network,store,generation,occurred);
SELECT ds_protect(name::regclass) FROM unnest(ARRAY['bundles','deployments','traces']) AS name;
GRANT SELECT, INSERT ON bundles TO ds_training;
GRANT SELECT ON bundles, deployments TO ds_forecast;
GRANT INSERT, SELECT ON traces TO ds_forecast;
GRANT SELECT ON bundles, deployments, traces TO ds_app;
GRANT INSERT ON deployments TO ds_app;
