-- Demo mode: visitors try the console as a guest, each in a private copy of a template
-- scenario that expires on its own.
--
-- A sandbox copies only what its own plans and decisions need (the timetable, the
-- shipments and the template's plans); the operator view, scans and ground truth are
-- identical to the template's and are read from it. Deleting the sandbox's scenario
-- row removes everything it wrote (every table cascades from `scenarios`).
ALTER TABLE users DROP CONSTRAINT users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('operator', 'viewer', 'guest'));

CREATE TABLE demo_sandboxes (
    scenario_id text PRIMARY KEY REFERENCES scenarios ON DELETE CASCADE,
    template    text NOT NULL REFERENCES scenarios ON DELETE CASCADE,
    username    text NOT NULL UNIQUE REFERENCES users ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE INDEX demo_sandboxes_expiry ON demo_sandboxes (expires_at);
