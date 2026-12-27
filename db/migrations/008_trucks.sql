-- Trucks: which vehicle runs each trip, and when a vehicle is off the road.
--
-- `trucks` and `trip_trucks` are worked out from the timetable (simulator/trucks.py). The
-- API fills them in on start for scenarios saved before this migration (Repo.backfill_trucks).
CREATE TABLE trucks (
    scenario_id  text NOT NULL REFERENCES scenarios ON DELETE CASCADE,
    truck_id     text NOT NULL,
    plate        text NOT NULL,
    vehicle_type text NOT NULL,
    home_hub     text NOT NULL,
    PRIMARY KEY (scenario_id, truck_id),
    UNIQUE (scenario_id, plate),
    FOREIGN KEY (scenario_id, home_hub) REFERENCES hubs ON DELETE CASCADE
);

CREATE TABLE trip_trucks (
    scenario_id text NOT NULL,
    trip_id     text NOT NULL,
    truck_id    text NOT NULL,
    PRIMARY KEY (scenario_id, trip_id),
    FOREIGN KEY (scenario_id, trip_id) REFERENCES trips ON DELETE CASCADE,
    FOREIGN KEY (scenario_id, truck_id) REFERENCES trucks ON DELETE CASCADE
);
CREATE INDEX trip_trucks_truck ON trip_trucks (scenario_id, truck_id);

-- A truck off the road between two times. Rows are never deleted: a truck that comes back
-- early (or was reported by mistake) gets `ended_at`, and the outage stops counting.
CREATE TABLE truck_outages (
    outage_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scenario_id text NOT NULL,
    truck_id    text NOT NULL,
    from_h      double precision NOT NULL,
    until_h     double precision NOT NULL,
    reason      text NOT NULL DEFAULT '',
    reported_by text NOT NULL,
    reported_at timestamptz NOT NULL DEFAULT now(),
    ended_at    timestamptz,
    ended_by    text,
    FOREIGN KEY (scenario_id, truck_id) REFERENCES trucks ON DELETE CASCADE,
    CHECK (until_h > from_h),
    CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE INDEX truck_outages_truck ON truck_outages (scenario_id, truck_id);

-- Tell operator consoles, like decisions and plans (004_live_events.sql).
CREATE FUNCTION piggyback_notify_truck() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('piggyback_events', json_build_object(
        'type', 'truck', 'scenario_id', NEW.scenario_id, 'truck_id', NEW.truck_id,
        'outage_id', NEW.outage_id, 'off_road', NEW.ended_at IS NULL,
        'by', coalesce(NEW.ended_by, NEW.reported_by))::text);
    RETURN NULL;
END $$;

CREATE TRIGGER truck_outages_notify AFTER INSERT OR UPDATE ON truck_outages
    FOR EACH ROW EXECUTE FUNCTION piggyback_notify_truck();
