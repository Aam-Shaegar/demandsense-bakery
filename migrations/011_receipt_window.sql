ALTER TABLE exceptions ADD COLUMN first_received timestamptz;
CREATE INDEX exception_window ON exceptions(network,store,first_received);
CREATE INDEX pos_window ON events(network,store,received,external_key,revision) WHERE source='pos';
