# Capacity Planning with Overload Constraint

ARO routes demand to manufacturing sites by priority and capacity. Demand that no site can fit in its period goes to a designated **overload** site, where it is flagged. The overload that remains measures the true capacity shortage: where extra capacity (capex) is needed to avoid pushing demand out.

## The problem

Supply chains with many parts and deep bills of material, such as semiconductors, depend on capacity planning to answer one question: **where is capacity actually short, and where should we invest so demand isn't pushed out?**

The two standard ways of simulating a supply plan both give the wrong answer.

Example: a part has a demand of **100** units in one period. It can be made at **Site A** (preferred, capacity 50) or **Site B** (capacity 25). Total capacity is 75, so the true shortage is **25**.

| Scenario | Site A (cap 50) | Site B (cap 25) | Shortage reported | Verdict |
|---|---|---|---|---|
| **Constrained**: respect capacity and push excess into later periods | 50 now, 25 pushed to next period | 25 | **None** | Shortage hidden: the plan simply pushes demand out |
| **Unconstrained**: assume infinite capacity and load the preferred site | 100 (50 over capacity) | 0 (25 idle) | **50** | Shortage overstated: Site B's free capacity is never used |
| **Overload constraint** (this application) | 50 + **25 overload** | 25 | **25** | Correct |

### Why the usual approaches fail

- **Constrained planning** keeps every resource within capacity by moving supply into later periods. Utilization never goes above 100%, so the shortage never shows up. It appears only as late demand.
- **Unconstrained planning** (infinite capacity) is the usual way to find capacity gaps during S&OP. But the planning engine sends all supply to the single most favorable site even when other sites have capacity free. A site looks overloaded when the problem could be solved by moving supply to another site, so true over-utilization is hard to tell apart and investment decisions rest on inflated numbers.

### The approach: an overload constraint

Each part has an **overload site**: a defined buffer that is allowed to go above its normal capacity. Overload is used **only** when:

> there is no capacity left after the demand has been spread across **all** qualified sites, in priority order, **without shifting supply dates** to meet the demand.

The overload left after that is the real capacity shortage: it can't be fixed by moving supply to another site or by pushing it later. This is the number to base capacity-investment decisions on.

## How ARO implements it

### Allocation logic ([aro/allocator.py](aro/allocator.py))

1. Demand lines are processed most important first (`demand.priority`, then period).
2. Each line tries the routes for its part in its period, in routing `priority` order. A route is one site, or for a 2-level BOM two sites: the site that makes the part (level 1) and the site that makes its component (level 2).
3. On each route it checks the open capacity, in that period, of every resource the part uses at **every site of the route**. Only the quantity that all of them can take fits, and it is loaded on every site of the route. The rest moves to the next route.
4. Whatever is left after all routes goes to the part's overload route (`overload_flag = 1`), regardless of capacity, and is recorded as overload on every site of that route. The overload route's own capacity is used first, in its priority position.
5. Supply dates are never shifted: demand is only loaded in its own period, at both BOM levels.
6. Demand whose part has no routing, or no overload route, is reported as an exception.

#### Two-level BOM without dependent demand

The component is not planned as demand of its own. Its capacity use is written in `consumption` with `bom_level = 2`, as resource used **per unit of the finished part** (so the BOM quantity is folded into `qty_per_unit`). The two levels are checked together, in the same period, as one route. A route is only as big as its tighter level, so a component shortage can't be hidden by spare assembly capacity, or the reverse.

Example from the sample data, SKU-700 in 2027-W01, demand 1,200:

| Route | Assembly PEN (1,000 free) | Die fab | Fits | Limited by |
|---|---|---|---|---|
| p1 PEN + SJC | 600 | SJC: 600 free | **600** | SJC fab |
| p2 PEN + TPE (overload route) | 400 left | TPE: 480 free | **400** | PEN assembly |
| overload on PEN + TPE | | | **200** | |

### Data model ([db/schema.sql](db/schema.sql), SQLite)

| Table | Purpose |
|---|---|
| `site`, `part`, `time_period` | Master data |
| `resource` | Capacity-limited resources at a site (lines, docks…) |
| `resource_capacity` | Capacity per resource per period |
| `consumption` | Resource used per unit of a part at a site, per `bom_level` (1 = the part, 2 = its component, still per unit of the part) |
| `routing` | **The routing logic**: `part_id, period_id, priority, site_id, component_site_id, overload_flag`. Each row is a route; `component_site_id` is the level-2 site, blank for a single-level part. A part can't run on a route in a period unless a row exists here. One row per priority, one overload route per part and period. |
| `demand` | `part_id, period_id, quantity, priority`, optional `customer` text |
| `routing_run`, `routing_allocation`, `routing_exception` | Results of each run: one allocation per site of the route used (`bom_level`), each normal or overload. Count units with `bom_level = 1` |

Views: `v_resource_load` (load vs capacity per run) and `v_demand_without_routing` (demand with no routing).

### Dashboard

`python3 -m aro dashboard` writes a single HTML file that needs no server:
- A utilization grid by site and resource, one column per period. Blue shades show 0–100%; red ⚠ cells are over capacity; ◆ marks cells that include overload quantity.
- Click a cell to see the parts loaded on that resource in that period. Normal and overload quantities appear in separate columns, with a bar comparing load to capacity.
- Totals for demand, normal, overload and unrouted quantity, plus the list of unrouted demand.

![ARO dashboard: utilization grid by site and resource, with Monterrey's line selected in week 1](docs/dashboard.png)

*The dashboard for the sample data. Monterrey's contract line (MTY-L1) in week 1 is selected: order SO-10019 used the line's full 40 hours of normal capacity (160 units), and the remaining 90 units were placed there as overload, for 156% utilization.*

### Web app: load data from Excel

`python3 -m aro serve --open` starts a local web app at http://localhost:8000:

1. **Download** the sample workbook (the sample data below, from `db/seed.sql`) or the data currently in the database.
2. **Upload** an `.xlsx` workbook with one worksheet per input table: `site`, `part`, `time_period`, `resource`, `resource_capacity`, `consumption`, `routing`, `demand`. Rows refer to each other by code (`site_code`, `part_number`, `period_code`, `resource_code`), not by database id. The workbook's `README` sheet lists every column.
3. **Run routing** and open the dashboard for the run.

The import checks the whole workbook first: types, required columns, unknown codes, duplicate keys, one overload route per part and period, resources belonging to the site they are consumed at. If there is any problem, nothing is written and each problem is listed with its sheet, row and column. Demand rows with quantity 0 are left out (listed as a warning, not an error). A valid import replaces all input data and clears earlier runs. Ids are given in row order, so the order of the `demand` sheet breaks ties between demand of equal priority and period.

## Getting started

Requires Python 3.10+ and nothing else (standard library only, including the .xlsx reader and writer).

```bash
python3 scripts/init_db.py                # build data/aro.db with the schema and sample data
python3 -m aro run --name "Jan plan" -v   # allocate demand, save a run, print the report (-v: decision log)
python3 -m aro report [--run 3]           # re-print a run (default: latest)
python3 -m aro dashboard --open           # HTML dashboard for the latest run -> data/dashboard.html
python3 -m aro serve --open               # web app: upload an Excel workbook, run routing, view the dashboard
python3 -m unittest discover -s tests     # run the tests
```

The sample data has 8 sites, 7 parts and 4 weekly periods. It is set up so some demand overflows to overload routes, one part has no routing, and one part (SKU-700) has a 2-level BOM.
