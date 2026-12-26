CREATE TABLE trials (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    fixed_at timestamptz NOT NULL,
    protocol jsonb NOT NULL,
    PRIMARY KEY (network,store,id),
    FOREIGN KEY (network,store) REFERENCES stores
);
CREATE TABLE trial_results (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    received timestamptz NOT NULL,
    observations jsonb NOT NULL,
    report jsonb NOT NULL,
    PRIMARY KEY (network,store,id),
    FOREIGN KEY (network,store,id) REFERENCES trials
);
CREATE TABLE terms (
    network text NOT NULL,
    store text NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY (network,store),
    FOREIGN KEY (network,store) REFERENCES stores
);
CREATE TABLE charges (
    network text NOT NULL,
    store text NOT NULL,
    id text NOT NULL,
    period date NOT NULL,
    kind text NOT NULL,
    body jsonb NOT NULL,
    reversed_by text,
    PRIMARY KEY (network,store,id),
    FOREIGN KEY (network,store) REFERENCES terms
);
CREATE UNIQUE INDEX one_setup ON charges(network) WHERE kind='setup' AND reversed_by IS NULL;
CREATE UNIQUE INDEX one_month ON charges(network,store,period,kind) WHERE kind IN ('subscription','support') AND reversed_by IS NULL;
SELECT ds_protect(name::regclass) FROM unnest(ARRAY['trials','trial_results','terms','charges']) AS name;
GRANT SELECT, INSERT ON trials,trial_results,terms,charges TO ds_app;
GRANT UPDATE(reversed_by) ON charges TO ds_app;
