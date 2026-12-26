CREATE TABLE samples (
    network text NOT NULL,
    store text NOT NULL,
    sku text NOT NULL,
    starts timestamptz NOT NULL,
    received timestamptz NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network, store, sku, starts),
    FOREIGN KEY (network, store) REFERENCES stores
);
SELECT ds_protect('samples');
CREATE INDEX samples_by_store ON samples(network,store,starts);
GRANT SELECT, INSERT ON samples TO ds_app;
GRANT SELECT ON samples TO ds_training;
REVOKE SELECT ON snapshots FROM ds_training;
