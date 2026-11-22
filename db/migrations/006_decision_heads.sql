-- The decision in force per shipment, kept by a trigger instead of computed per query.
--
-- `current_decisions` used to be DISTINCT ON over the whole append-only log, so every
-- queue, options and capacity read cost time in proportion to all decisions ever made.
-- The capacity test found it: after 37k decisions (accept/revoke cycles) it was most of
-- each request, and adding CPUs to the API didn't help. `decision_heads` holds one row
-- per decided shipment (the latest decision_id), so reads cost what is in force now.
-- The log itself stays append-only and unchanged.
CREATE TABLE decision_heads (
    scenario_id text   NOT NULL,
    shipment_id text   NOT NULL,
    decision_id bigint NOT NULL REFERENCES decisions ON DELETE CASCADE,
    PRIMARY KEY (scenario_id, shipment_id)
);

INSERT INTO decision_heads
SELECT DISTINCT ON (scenario_id, shipment_id) scenario_id, shipment_id, decision_id
FROM decisions
ORDER BY scenario_id, shipment_id, decision_id DESC;

CREATE FUNCTION decision_heads_advance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- Concurrent inserts for one shipment serialize on the primary key; the newest id wins.
    INSERT INTO decision_heads (scenario_id, shipment_id, decision_id)
    VALUES (NEW.scenario_id, NEW.shipment_id, NEW.decision_id)
    ON CONFLICT (scenario_id, shipment_id) DO UPDATE SET decision_id = EXCLUDED.decision_id
    WHERE decision_heads.decision_id < EXCLUDED.decision_id;
    RETURN NULL;
END $$;

CREATE TRIGGER decisions_heads AFTER INSERT ON decisions
FOR EACH ROW EXECUTE FUNCTION decision_heads_advance();

-- Same columns as before, so capacity_holds and every reader keep working unchanged.
CREATE OR REPLACE VIEW current_decisions AS
SELECT d.*
FROM decision_heads h
JOIN decisions d ON d.decision_id = h.decision_id;
