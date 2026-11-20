-- On a backed-up database, run with sqlite3 -bail or Python executescript.
-- Stop and close the connection on the first error.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TEMP TABLE check_corporate_actions_migration (
    legacy_schema INTEGER NOT NULL CHECK (legacy_schema = 1)
);
INSERT INTO check_corporate_actions_migration
SELECT (SELECT count(*) FROM pragma_table_info('corporate_actions')) = 7
    AND NOT EXISTS (
        SELECT 1 FROM pragma_table_info('corporate_actions')
        WHERE name IN ('observation_payload', 'observation_ordinal')
    );
DROP TABLE check_corporate_actions_migration;

ALTER TABLE corporate_actions RENAME TO corporate_actions_previous;
CREATE TABLE IF NOT EXISTS corporate_actions (
    instrument_id INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    action_date DATE NOT NULL,
    knowledge_date DATE NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    description TEXT,
    source_observation_id TEXT NOT NULL DEFAULT 'unattributed',
    source_available_on DATE CHECK (
        source_observation_id = 'unattributed' OR source_available_on IS NOT NULL
    ),
    observation_payload TEXT NOT NULL DEFAULT '',
    observation_ordinal INTEGER NOT NULL DEFAULT 1 CHECK (observation_ordinal > 0),
    PRIMARY KEY (
        instrument_id, action_type, action_date, effective_from,
        source_observation_id, observation_payload, observation_ordinal
    ),
    FOREIGN KEY (instrument_id) REFERENCES instrument(instrument_id)
);

INSERT INTO corporate_actions (
    instrument_id, action_type, action_date, knowledge_date, effective_from,
    effective_to, description, source_observation_id,
    observation_payload, observation_ordinal
)
SELECT instrument_id, action_type, action_date, knowledge_date, effective_from,
       effective_to, description, 'unattributed',
       json_array(knowledge_date, effective_to, description), 1
FROM corporate_actions_previous;

DROP TABLE corporate_actions_previous;
CREATE INDEX IF NOT EXISTS idx_corporate_actions_pit
    ON corporate_actions(instrument_id, effective_from, effective_to);
COMMIT;
