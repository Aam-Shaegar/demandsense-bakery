CREATE TABLE calculations (
    network text NOT NULL,
    store text NOT NULL,
    shift text NOT NULL,
    operation text NOT NULL,
    generation integer NOT NULL,
    revision integer NOT NULL,
    started_at timestamptz NOT NULL,
    elapsed_ms integer NOT NULL CHECK(elapsed_ms>=0),
    PRIMARY KEY (network, store, shift, operation),
    UNIQUE (network, store, shift, revision),
    FOREIGN KEY (network, store, shift, revision) REFERENCES plans
);
SELECT ds_protect('calculations');
GRANT SELECT, INSERT ON calculations TO ds_app;
CREATE INDEX calculations_recent ON calculations(network,store,started_at);
