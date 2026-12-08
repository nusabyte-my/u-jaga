-- U-Jaga! schema v1. PostgreSQL 14+ (tested on 18).
-- Design rules: small, every column earns its place, constraints enforce the state machine,
-- no raw video, plates, faces or per-frame tracks stored (privacy by design).
-- Reversible: see 001_init.down.sql.

BEGIN;

CREATE TABLE sites (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per incident. `label` says where the data came from so synthetic runs are never mistaken for real ones.
CREATE TABLE incidents (
    id            text PRIMARY KEY,                                   -- e.g. INC-001 (assigned by the engine)
    site_id       text NOT NULL REFERENCES sites(id),
    scenario_id   text,                                               -- set for simulator runs
    label         text NOT NULL CHECK (label IN ('SYNTHETIC', 'STAGED', 'REAL')),
    source        text NOT NULL CHECK (source IN ('sim', 'video', 'phone')),
    state         text NOT NULL CHECK (state IN ('INCIDENT', 'RESPONSE', 'CLEARED', 'DISMISSED')),
    urgency       text NOT NULL CHECK (urgency IN ('low', 'medium', 'high')),
    score         numeric(4,3) NOT NULL CHECK (score >= 0 AND score <= 1),
    factors       jsonb NOT NULL,                                     -- {dwell, queue, crossing, emergency_access}
    zone          text NOT NULL,
    loc_x         numeric(7,2) NOT NULL,
    loc_y         numeric(7,2) NOT NULL,
    brief         text NOT NULL,
    diversion     jsonb,                                              -- proposed route and rejected routes with reasons
    telemetry     jsonb,                                              -- speed_series, queue_series (compact, per incident)
    opened_at     timestamptz NOT NULL DEFAULT now(),
    confirmed_at  timestamptz,
    approved_at   timestamptz,
    dispatched_at timestamptz,
    closed_at     timestamptz,
    CONSTRAINT closed_after_open CHECK (closed_at IS NULL OR closed_at >= opened_at),
    CONSTRAINT closed_matches_state CHECK ((state IN ('CLEARED', 'DISMISSED')) = (closed_at IS NOT NULL)),
    -- legal order: confirm -> approve diversion -> dispatch -> clear
    CONSTRAINT approve_needs_confirm CHECK (approved_at IS NULL OR confirmed_at IS NOT NULL),
    CONSTRAINT dispatch_needs_approve CHECK (dispatched_at IS NULL OR approved_at IS NOT NULL)
);

-- At most one live incident per site (the MVP handles one at a time).
CREATE UNIQUE INDEX one_live_incident_per_site
    ON incidents (site_id) WHERE state IN ('INCIDENT', 'RESPONSE');
CREATE INDEX incidents_recent ON incidents (opened_at DESC);

-- Timeline and audit trail in one table. Append only.
CREATE TABLE incident_events (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id  text NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    t_sec        numeric(9,2),                                        -- scenario or stream time
    at           timestamptz NOT NULL DEFAULT now(),
    kind         text NOT NULL CHECK (kind IN ('state', 'guard', 'alert', 'operator', 'diversion', 'system')),
    actor        text NOT NULL DEFAULT 'system',                      -- 'system' or an operator name
    text         text NOT NULL
);
CREATE INDEX incident_events_by_incident ON incident_events (incident_id, id);

-- Pointers only. Files live on disk under evidence/. Hash lets us show the file was not altered.
CREATE TABLE evidence (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id  text NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    kind         text NOT NULL CHECK (kind IN ('snapshot', 'clip')),
    uri          text NOT NULL,
    sha256       text CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'),
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_by_incident ON evidence (incident_id);

CREATE TABLE eval_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at   timestamptz NOT NULL DEFAULT now(),
    repeat_n     integer NOT NULL CHECK (repeat_n > 0),
    label        text NOT NULL DEFAULT 'SYNTHETIC' CHECK (label IN ('SYNTHETIC', 'STAGED', 'REAL')),
    totals       jsonb NOT NULL                                       -- precision, recall, false_advisories, mean latency
);

CREATE TABLE eval_results (
    run_id               bigint NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    scenario_id          text NOT NULL,
    runs                 integer NOT NULL CHECK (runs > 0),
    advisories           integer NOT NULL CHECK (advisories >= 0),
    expected_advisory    boolean NOT NULL,
    latency_min_s        numeric(7,2),
    latency_mean_s       numeric(7,2),
    latency_max_s        numeric(7,2),
    false_advisories     integer NOT NULL DEFAULT 0 CHECK (false_advisories >= 0),
    unverified_runs      integer NOT NULL DEFAULT 0 CHECK (unverified_runs >= 0),
    passed               boolean NOT NULL,
    PRIMARY KEY (run_id, scenario_id)
);

-- Real network measurements from the phone page. This is the only table holding "real 5G" numbers.
CREATE TABLE netprobes (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at             timestamptz NOT NULL DEFAULT now(),
    network_label  text NOT NULL,                                     -- as typed by the person: "U Mobile 5G", "Wi-Fi"
    rtt_ms         numeric(8,2) NOT NULL CHECK (rtt_ms >= 0),
    uplink_mbps    numeric(8,2) CHECK (uplink_mbps IS NULL OR uplink_mbps >= 0),
    downlink_mbps  numeric(8,2) CHECK (downlink_mbps IS NULL OR downlink_mbps >= 0)
);
CREATE INDEX netprobes_recent ON netprobes (at DESC);

INSERT INTO sites (id, name) VALUES ('site-demo-01', 'Demo junction');

COMMIT;
