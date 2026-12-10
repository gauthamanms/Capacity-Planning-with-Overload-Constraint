-- =====================================================================
-- ARO — sample data: 8 sites, 7 parts, 4 weekly periods (Jan 2027)
-- SKU-700 has a 2-level BOM: assembled at Penang, die made at San Jose or Taipei.
-- =====================================================================

PRAGMA foreign_keys = ON;

INSERT INTO site (site_id, site_code, name) VALUES
 (1, 'ATL', 'Atlanta Plant'),
 (2, 'DAL', 'Dallas Plant'),
 (3, 'RNO', 'Reno Plant'),
 (4, 'CHI', 'Chicago 3PL'),
 (5, 'MTY', 'Monterrey Contract Mfg'),
 (6, 'PEN', 'Penang Assembly & Test'),
 (7, 'SJC', 'San Jose Wafer Fab'),
 (8, 'TPE', 'Taipei Foundry');

INSERT INTO part (part_id, part_number, description) VALUES
 (1, 'SKU-100', 'Widget Standard'),
 (2, 'SKU-200', 'Widget Pro'),
 (3, 'SKU-300', 'Gizmo Small'),
 (4, 'SKU-400', 'Gizmo Large'),
 (5, 'SKU-500', 'Specialty Module'),
 (6, 'SKU-600', 'Prototype (not yet routed)'),
 (7, 'SKU-700', 'Controller Module (2-level BOM)');

INSERT INTO time_period (period_id, period_code, start_date, end_date) VALUES
 (1, '2027-W01', '2027-01-04', '2027-01-10'),
 (2, '2027-W02', '2027-01-11', '2027-01-17'),
 (3, '2027-W03', '2027-01-18', '2027-01-24'),
 (4, '2027-W04', '2027-01-25', '2027-01-31');

-- Resources -----------------------------------------------------------
INSERT INTO resource (resource_id, site_id, resource_code, name, capacity_uom) VALUES
 (1, 1, 'ATL-L1',   'Atlanta Assembly Line 1', 'HOURS'),
 (2, 1, 'ATL-DOCK', 'Atlanta Outbound Dock',   'UNITS'),
 (3, 2, 'DAL-L1',   'Dallas Assembly Line 1',  'HOURS'),
 (4, 2, 'DAL-L2',   'Dallas Heavy Line',       'HOURS'),
 (5, 2, 'DAL-DOCK', 'Dallas Outbound Dock',    'UNITS'),
 (6, 3, 'RNO-L1',   'Reno Assembly Line 1',    'HOURS'),
 (7, 3, 'RNO-DOCK', 'Reno Outbound Dock',      'UNITS'),
 (8, 4, 'CHI-HAND', 'Chicago 3PL Handling',    'UNITS'),
 (9, 5, 'MTY-L1',   'Monterrey Contract Line', 'HOURS'),
 (10, 6, 'PEN-AT',  'Penang Assembly & Test',  'HOURS'),
 (11, 7, 'SJC-FAB', 'San Jose Fab',            'HOURS'),
 (12, 8, 'TPE-FAB', 'Taipei Fab',              'HOURS');

-- Weekly capacity; Atlanta line has maintenance in W02 (80 h instead of 120).
INSERT INTO resource_capacity (resource_id, period_id, capacity)
SELECT r.resource_id, p.period_id,
       CASE r.resource_code
            WHEN 'ATL-L1'   THEN CASE WHEN p.period_id = 2 THEN 80 ELSE 120 END
            WHEN 'ATL-DOCK' THEN 3000
            WHEN 'DAL-L1'   THEN 100
            WHEN 'DAL-L2'   THEN 80
            WHEN 'DAL-DOCK' THEN 2500
            WHEN 'RNO-L1'   THEN 90
            WHEN 'RNO-DOCK' THEN 2000
            WHEN 'CHI-HAND' THEN 1500
            WHEN 'MTY-L1'   THEN 40
            WHEN 'PEN-AT'   THEN 100
            WHEN 'SJC-FAB'  THEN 60
            WHEN 'TPE-FAB'  THEN 60
       END
FROM resource r CROSS JOIN time_period p;

-- Consumption per unit (part, site, resource, qty_per_unit) -----------
INSERT INTO consumption (part_id, site_id, resource_id, qty_per_unit) VALUES
 (1, 1, 1, 0.050), (1, 1, 2, 1),      -- SKU-100 @ ATL
 (2, 1, 1, 0.080), (2, 1, 2, 1),      -- SKU-200 @ ATL
 (3, 1, 1, 0.020), (3, 1, 2, 1),      -- SKU-300 @ ATL
 (1, 2, 3, 0.045), (1, 2, 5, 1),      -- SKU-100 @ DAL
 (2, 2, 3, 0.085), (2, 2, 5, 1),      -- SKU-200 @ DAL
 (4, 2, 4, 0.200), (4, 2, 5, 1),      -- SKU-400 @ DAL
 (1, 3, 6, 0.055), (1, 3, 7, 1),      -- SKU-100 @ RNO
 (3, 3, 6, 0.018), (3, 3, 7, 1),      -- SKU-300 @ RNO
 (5, 3, 6, 0.400), (5, 3, 7, 1),      -- SKU-500 @ RNO
 (1, 4, 8, 1),                        -- SKU-100 @ CHI
 (3, 4, 8, 1),                        -- SKU-300 @ CHI
 (1, 5, 9, 0.060),                    -- SKU-100 @ MTY
 (2, 5, 9, 0.090),                    -- SKU-200 @ MTY
 (4, 5, 9, 0.250);                    -- SKU-400 @ MTY

-- 2-level BOM: bom_level 2 is the component (die), per unit of SKU-700.
INSERT INTO consumption (part_id, site_id, bom_level, resource_id, qty_per_unit) VALUES
 (7, 6, 1, 10, 0.100),                -- SKU-700 assembly @ PEN
 (7, 7, 2, 11, 0.100),                -- SKU-700 die @ SJC
 (7, 8, 2, 12, 0.125);                -- SKU-700 die @ TPE

-- Routing (part, site, priority, overload_flag), same for every period ---
WITH base(part_id, site_id, priority, overload_flag) AS (VALUES
 (1, 1, 1, 0), (1, 2, 2, 0), (1, 3, 3, 0), (1, 4, 4, 0), (1, 5, 5, 1),   -- SKU-100
 (2, 1, 1, 0), (2, 2, 2, 0), (2, 5, 3, 1),                               -- SKU-200
 (3, 3, 1, 1), (3, 1, 2, 0), (3, 4, 3, 0),                               -- SKU-300 (Reno is overload)
 (4, 2, 1, 0), (4, 5, 2, 1),                                             -- SKU-400
 (5, 3, 1, 1)                                                            -- SKU-500 (single source)
)
INSERT INTO routing (part_id, site_id, period_id, priority, overload_flag)
SELECT b.part_id, b.site_id, p.period_id, b.priority, b.overload_flag
FROM base b CROSS JOIN time_period p;

-- Period-specific change: in W04 Chicago is not qualified for SKU-100.
DELETE FROM routing WHERE part_id = 1 AND site_id = 4 AND period_id = 4;
-- SKU-600 has no routing at all -> its demand is reported as NO_ROUTING.

-- SKU-700 routes name both sites: assembly (level 1) + die fab (level 2).
-- Priority 1 is limited by the SJC fab, priority 2 by PEN assembly; the
-- PEN+TPE route is the overload route.
INSERT INTO routing (part_id, period_id, priority, site_id, component_site_id, overload_flag)
SELECT 7, p.period_id, b.priority, 6, b.component_site_id, b.overload_flag
FROM (SELECT 1 AS priority, 7 AS component_site_id, 0 AS overload_flag
      UNION ALL SELECT 2, 8, 1) b
CROSS JOIN time_period p;

-- Demand ----------------------------------------------------------------
INSERT INTO demand (demand_id, demand_ref, part_id, period_id, quantity, priority, customer) VALUES
 ( 1, 'SO-10001', 1, 1,  800, 10, 'Northeast Retail Co'),
 ( 2, 'SO-10002', 2, 1,  400, 10, 'Northeast Retail Co'),
 ( 3, 'SO-10003', 1, 1, 2000, 50, 'Sunshine Distributors'),
 ( 4, 'SO-10004', 4, 1,  300, 20, 'Gulf Industrial'),
 ( 5, 'SO-10005', 3, 1, 1200, 50, 'Rocky Mtn Supply'),
 ( 6, 'SO-10006', 1, 2,  900, 20, 'Pacific Wholesale'),
 ( 7, 'SO-10007', 5, 2,  250, 20, 'Pacific Wholesale'),
 ( 8, 'SO-10008', 3, 2, 1500, 50, 'Cascade Partners'),
 ( 9, 'SO-10009', 1, 2, 1500, 10, 'Northeast Retail Co'),
 (10, 'SO-10010', 1, 2,  700, 20, 'Gulf Industrial'),
 (11, 'SO-10011', 6, 2,   50, 20, 'Gulf Industrial'),
 (12, 'FC-20001', 1, 3, 1000, 80, 'Rocky Mtn Supply'),
 (13, 'FC-20002', 2, 3,  500, 80, 'Sunshine Distributors'),
 (14, 'FC-20003', 3, 3, 2000, 80, 'Pacific Wholesale'),
 (15, 'FC-20004', 1, 4,  800, 80, 'Cascade Partners'),
 (16, 'FC-20005', 4, 4,  450, 80, 'Gulf Industrial'),
 (17, 'FC-20006', 3, 4, 1000, 80, 'Northeast Retail Co'),
 (18, 'FC-20007', 4, 4,  200, 80, 'Rocky Mtn Supply'),
 (19, 'SO-10019', 4, 1,  350, 30, 'Rocky Mtn Supply'),
 (20, 'SO-10020', 7, 1, 1200, 20, 'Bayview Electronics'),
 (21, 'FC-20008', 7, 2,  500, 80, 'Bayview Electronics');
