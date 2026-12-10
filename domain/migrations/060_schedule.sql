CREATE TABLE schedule_runs (
    beam TEXT NOT NULL PRIMARY KEY,
    revision INTEGER NOT NULL CHECK(revision > 0),
    windows INTEGER NOT NULL CHECK (windows BETWEEN 1 AND 512),
    window_hours INTEGER NOT NULL CHECK (window_hours BETWEEN 1 AND 512),
    source TEXT NOT NULL CHECK(length(source) BETWEEN 1 AND 80),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE schedule_assignments (
    beam TEXT NOT NULL REFERENCES schedule_runs (beam) ON DELETE CASCADE,
    proposal TEXT NOT NULL CHECK(length(proposal) BETWEEN 1 AND 80),
    team TEXT NOT NULL CHECK(length(team) BETWEEN 1 AND 80),
    position INTEGER NOT NULL CHECK (position >= 0),
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    slots INTEGER NOT NULL CHECK (slots >= 0),
    window INTEGER CHECK (window >= 0),
    slot INTEGER CHECK (slot IN (0,1)),
    checked_in INTEGER NOT NULL DEFAULT 0 CHECK (checked_in IN (0,1)),
    PRIMARY KEY (beam, proposal)
);
CREATE INDEX schedule_assignments_by_proposal ON schedule_assignments (proposal);
