CREATE TABLE forecasts (
    network text NOT NULL,
    store text NOT NULL,
    request_id text NOT NULL,
    snapshot text NOT NULL,
    fingerprint text NOT NULL CHECK (length(fingerprint)=64),
    response jsonb NOT NULL,
    object_key text NOT NULL,
    digest text NOT NULL CHECK (length(digest)=64),
    created_at timestamptz NOT NULL,
    duration_ms integer NOT NULL CHECK (duration_ms>=0),
    PRIMARY KEY (network, request_id),
    FOREIGN KEY (network, store, snapshot) REFERENCES snapshots,
    CHECK (response->>'request_id'=request_id)
);
SELECT ds_protect('forecasts');
CREATE INDEX forecasts_store ON forecasts(network,store,created_at);
GRANT SELECT, INSERT ON forecasts TO ds_forecast;
GRANT SELECT ON forecasts TO ds_app;
GRANT SELECT, INSERT, UPDATE ON attempts TO ds_forecast;
