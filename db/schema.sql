-- =====================================================================
-- ARO — Demand Routing Database
-- Routes demand (part x period x qty) to Sites by routing priority,
-- within resource capacity, overflowing to the part's overload site.
--
-- Dialect: SQLite (kept close to ANSI so it ports to PostgreSQL).
-- =====================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------
-- 1. MASTER DATA
-- ---------------------------------------------------------------------

CREATE TABLE site (
    site_id         INTEGER PRIMARY KEY,
    site_code       TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL
);

CREATE TABLE part (
    part_id         INTEGER PRIMARY KEY,
    part_number     TEXT    NOT NULL UNIQUE,
    description     TEXT
);

CREATE TABLE time_period (
    period_id       INTEGER PRIMARY KEY,
    period_code     TEXT    NOT NULL UNIQUE,      -- e.g. 2027-W01
    start_date      TEXT    NOT NULL,             -- ISO yyyy-mm-dd, inclusive
    end_date        TEXT    NOT NULL,             -- inclusive
    CHECK (end_date >= start_date)
);

-- ---------------------------------------------------------------------
-- 2. CAPACITY
-- ---------------------------------------------------------------------

-- Capacity-limited resources at a site (lines, labour, docks…).
CREATE TABLE resource (
    resource_id     INTEGER PRIMARY KEY,
    site_id         INTEGER NOT NULL REFERENCES site(site_id),
    resource_code   TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    capacity_uom    TEXT    NOT NULL              -- HOURS, UNITS…
);

-- Capacity of each resource in each period. No row = no capacity.
CREATE TABLE resource_capacity (
    resource_id     INTEGER NOT NULL REFERENCES resource(resource_id),
    period_id       INTEGER NOT NULL REFERENCES time_period(period_id),
    capacity        REAL    NOT NULL CHECK (capacity >= 0),
    PRIMARY KEY (resource_id, period_id)
);

-- Resource used per unit of the demanded part at a site (e.g. 0.05 line-hours per unit).
-- bom_level 1: making the part itself (the route's site_id).
-- bom_level 2: making its component (the route's component_site_id), still per
--              unit of the demanded part, so the BOM quantity is folded into
--              qty_per_unit and no dependent demand is created.
-- A part-site-level with no rows here is not capacity-constrained.
CREATE TABLE consumption (
    part_id         INTEGER NOT NULL REFERENCES part(part_id),
    site_id         INTEGER NOT NULL REFERENCES site(site_id),
    bom_level       INTEGER NOT NULL DEFAULT 1 CHECK (bom_level IN (1,2)),
    resource_id     INTEGER NOT NULL REFERENCES resource(resource_id),
    qty_per_unit    REAL    NOT NULL CHECK (qty_per_unit > 0),
    PRIMARY KEY (part_id, site_id, bom_level, resource_id)
);

-- ---------------------------------------------------------------------
-- 3. ROUTING — the only source of routing logic
-- Each row is a route: the site that makes the part (BOM level 1) and,
-- optionally, the site that makes its component (BOM level 2), with no lead
-- time between them. A route fits only what every resource at both sites
-- can take in the period, and what it takes is loaded on both sites.
-- A part may run on a route in a period only if a row exists here.
-- priority: 1 = load first. overload_flag: the route that takes whatever
-- the priority routes cannot fit (one per part and period). The overload
-- route's own capacity is still used in priority order before overloading.
-- ---------------------------------------------------------------------

CREATE TABLE routing (
    part_id           INTEGER NOT NULL REFERENCES part(part_id),
    period_id         INTEGER NOT NULL REFERENCES time_period(period_id),
    priority          INTEGER NOT NULL CHECK (priority >= 1),
    site_id           INTEGER NOT NULL REFERENCES site(site_id),      -- BOM level 1
    component_site_id INTEGER REFERENCES site(site_id),               -- BOM level 2; NULL = single level
    overload_flag     INTEGER NOT NULL DEFAULT 0 CHECK (overload_flag IN (0,1)),
    PRIMARY KEY (part_id, period_id, priority)
);

CREATE UNIQUE INDEX ux_routing_route ON routing(part_id, period_id, site_id, COALESCE(component_site_id, 0));
CREATE UNIQUE INDEX ux_routing_one_overload ON routing(part_id, period_id) WHERE overload_flag = 1;

-- ---------------------------------------------------------------------
-- 4. DEMAND
-- ---------------------------------------------------------------------

CREATE TABLE demand (
    demand_id       INTEGER PRIMARY KEY,
    demand_ref      TEXT    UNIQUE,               -- order / forecast id
    part_id         INTEGER NOT NULL REFERENCES part(part_id),
    period_id       INTEGER NOT NULL REFERENCES time_period(period_id),
    quantity        REAL    NOT NULL CHECK (quantity > 0),
    priority        INTEGER NOT NULL DEFAULT 100, -- lower = allocated first
    customer        TEXT                          -- free text, informational
);

CREATE INDEX ix_demand_part_period ON demand(part_id, period_id);

-- ---------------------------------------------------------------------
-- 5. ROUTING OUTPUT
-- ---------------------------------------------------------------------

CREATE TABLE routing_run (
    run_id          INTEGER PRIMARY KEY,
    run_name        TEXT,
    started_at      TEXT    NOT NULL,
    finished_at     TEXT
);

CREATE TABLE routing_allocation (
    allocation_id   INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES routing_run(run_id) ON DELETE CASCADE,
    demand_id       INTEGER NOT NULL REFERENCES demand(demand_id),
    part_id         INTEGER NOT NULL REFERENCES part(part_id),
    site_id         INTEGER NOT NULL REFERENCES site(site_id),
    bom_level       INTEGER NOT NULL DEFAULT 1 CHECK (bom_level IN (1,2)), -- 1 = part, 2 = component leg of the route
    period_id       INTEGER NOT NULL REFERENCES time_period(period_id),
    quantity        REAL    NOT NULL CHECK (quantity > 0),
    routing_priority INTEGER NOT NULL,            -- priority of the routing row used
    overload_flag   INTEGER NOT NULL DEFAULT 0 CHECK (overload_flag IN (0,1)), -- placed beyond capacity
    UNIQUE (run_id, demand_id, routing_priority, bom_level, overload_flag)
);

CREATE INDEX ix_alloc_run_site_period ON routing_allocation(run_id, site_id, period_id);

CREATE TABLE routing_exception (
    exception_id    INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES routing_run(run_id) ON DELETE CASCADE,
    demand_id       INTEGER NOT NULL REFERENCES demand(demand_id),
    unrouted_qty    REAL    NOT NULL CHECK (unrouted_qty > 0),
    reason_code     TEXT    NOT NULL CHECK (reason_code IN ('NO_ROUTING','NO_OVERLOAD_SITE')),
    details         TEXT
);

-- ---------------------------------------------------------------------
-- 6. VIEWS
-- ---------------------------------------------------------------------

-- Load on each resource per period for each run.
CREATE VIEW v_resource_load AS
SELECT
    a.run_id,
    r.resource_id,
    r.resource_code,
    r.site_id,
    a.period_id,
    COALESCE(rc.capacity, 0)                                 AS capacity,
    SUM(a.quantity * c.qty_per_unit)                         AS used,
    ROUND(SUM(a.quantity * c.qty_per_unit) / NULLIF(rc.capacity, 0), 4) AS utilization
FROM routing_allocation a
JOIN consumption c        ON c.part_id = a.part_id AND c.site_id = a.site_id AND c.bom_level = a.bom_level
JOIN resource r           ON r.resource_id = c.resource_id
LEFT JOIN resource_capacity rc ON rc.resource_id = r.resource_id AND rc.period_id = a.period_id
GROUP BY a.run_id, r.resource_id, r.resource_code, r.site_id, a.period_id, rc.capacity;

-- Demand whose part has no routing in its period (data gap).
CREATE VIEW v_demand_without_routing AS
SELECT d.*
FROM demand d
WHERE NOT EXISTS (SELECT 1 FROM routing rt WHERE rt.part_id = d.part_id AND rt.period_id = d.period_id);
