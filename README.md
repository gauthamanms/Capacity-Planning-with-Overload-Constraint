# ARO — Demand Routing

Routes demand (part × period × quantity) to Sites by routing priority, within resource capacity. What no priority site can fit goes to the part's overload site, flagged as overload.

## Setup

```bash
python3 scripts/init_db.py                # builds data/aro.db with schema + sample data
python3 scripts/init_db.py --no-seed      # schema only
python3 -m aro run --name "Jan plan" -v   # allocate demand, save a run, print report (-v: decision log)
python3 -m aro report [--run 3]           # re-print a run (default: latest)
python3 -m aro dashboard --open           # HTML dashboard for the latest run -> data/dashboard.html
python3 -m unittest discover -s tests     # tests
```

## Tables

| Table | Purpose |
|---|---|
| `site`, `part`, `time_period` | Master data |
| `resource` | Capacity-limited resources at a site (lines, docks…) |
| `resource_capacity` | Capacity per resource per period |
| `consumption` | Resource used per unit of a part at a site |
| `routing` | **Routing logic**: `part_id, site_id, period_id, priority, overload_flag`. A part-site-period not listed here is not qualified. One overload site per part and period. |
| `demand` | `part_id, period_id, quantity, priority`, optional `customer` text |
| `routing_run`, `routing_allocation`, `routing_exception` | Results of each run |

Views: `v_resource_load` (load vs capacity per run), `v_demand_without_routing` (data gaps).

## How it allocates ([aro/allocator.py](aro/allocator.py))

1. Demand lines are processed most important first (`demand.priority`, then period).
2. Each line tries the sites routed for its part in its period, in routing `priority` order.
3. At each site it checks the open capacity of every resource the part consumes there in that period. It allocates what fits and moves to the next priority site with the remainder.
4. Whatever is left after all sites goes to the site with `overload_flag = 1`, ignoring capacity, and that allocation has `overload_flag = 1`. The overload site's real capacity is used first, in its priority position.
5. No routing for the part/period, or no overload site, becomes a `routing_exception`.

## Dashboard

`python3 -m aro dashboard` writes a self-contained HTML file (no server needed):
- Utilization grid by site → resource × period. Blue shades show 0–100%; red ⚠ cells are over capacity; ◆ marks cells that include overload quantity.
- Click a cell to see the parts loaded on that resource in that period, with normal and overload quantities in separate columns and a capacity bar.
- Totals for demand, normal, overload and unrouted quantity, plus the unrouted demand list.
