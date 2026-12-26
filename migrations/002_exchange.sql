CREATE TABLE mappings (
    network text NOT NULL,
    store text NOT NULL,
    code text NOT NULL,
    unit text NOT NULL,
    sku text NOT NULL,
    factor integer NOT NULL CHECK (factor>0),
    PRIMARY KEY (network, store, code, unit),
    FOREIGN KEY (network, store) REFERENCES stores
);

CREATE TABLE imports (
    network text NOT NULL,
    store text NOT NULL,
    shift text NOT NULL,
    digest text NOT NULL,
    object_key text NOT NULL,
    received timestamptz NOT NULL,
    total integer NOT NULL,
    unmatched integer NOT NULL,
    complete_to timestamptz,
    PRIMARY KEY (network, store, shift, digest),
    FOREIGN KEY (network, store, shift) REFERENCES shifts
);

CREATE TABLE exceptions (
    network text NOT NULL,
    store text NOT NULL,
    shift text NOT NULL,
    external_key text NOT NULL,
    revision integer NOT NULL,
    reason text NOT NULL,
    body jsonb NOT NULL,
    resolved timestamptz,
    PRIMARY KEY (network, store, shift, external_key, revision),
    FOREIGN KEY (network, store, shift) REFERENCES shifts
);

SELECT ds_protect('mappings');
SELECT ds_protect('imports');
SELECT ds_protect('exceptions');
GRANT SELECT, INSERT, UPDATE ON mappings, imports, exceptions TO ds_app;
