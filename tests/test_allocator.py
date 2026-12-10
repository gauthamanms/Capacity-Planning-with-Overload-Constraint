import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from aro import repository as repo  # noqa: E402
from aro.dashboard import build_payload, render  # noqa: E402
from aro.allocator import CapacityLedger, PriorityAllocator  # noqa: E402
from aro.models import Demand, RoutingOption  # noqa: E402
from init_db import init_db  # noqa: E402

PART = 1


def demand(i, qty, prio=10, period=1, part=PART):
    return Demand(i, f"D{i}", part, period, qty, prio)


def route(site, priority, overload=False, period=1, part=PART, component=None):
    return RoutingOption(part, site, f"S{site}", period, priority, overload,
                         component, f"S{component}" if component else None)


def ledger(cap_by_site, per_unit=1.0, periods=(1, 2), level2=None):
    """One resource per site (resource_id == site_id), same capacity every period.
    level2: {site: per_unit} for sites that also make the component (resource 100 + site)."""
    capacity = {(s, p): c for s, c in cap_by_site.items() for p in periods}
    consumption = {(PART, s, 1): [(s, per_unit)] for s in cap_by_site}
    for s, rate in (level2 or {}).items():
        consumption[(PART, s, 2)] = [(s, rate)]
    return CapacityLedger(capacity, consumption)


def rows(result):
    return [(a.demand_id, a.site_id, a.quantity, a.overload_flag) for a in result.allocations]


def legs(result):
    return [(a.routing_priority, a.site_id, a.bom_level, a.quantity, a.overload_flag) for a in result.allocations]


class AllocatorTest(unittest.TestCase):
    def test_fills_sites_in_routing_priority_order(self):
        res = PriorityAllocator(ledger({1: 100, 2: 100})).run(
            [demand(1, 150)], [route(2, priority=2), route(1, priority=1)])
        self.assertEqual(rows(res), [(1, 1, 100, False), (1, 2, 50, False)])

    def test_higher_priority_demand_loads_first(self):
        res = PriorityAllocator(ledger({1: 100, 9: 0})).run(
            [demand(1, 80, prio=50), demand(2, 80, prio=10)], [route(1, 1), route(9, 2, overload=True)])
        self.assertEqual(rows(res), [(2, 1, 80, False), (1, 1, 20, False), (1, 9, 60, True)])

    def test_overflow_goes_to_overload_site_flagged(self):
        res = PriorityAllocator(ledger({1: 100, 2: 100, 3: 50})).run(
            [demand(1, 300)], [route(1, 1), route(2, 2), route(3, 3, overload=True)])
        # overload site's own capacity is used first in priority order, then the rest is overload
        self.assertEqual(rows(res), [(1, 1, 100, False), (1, 2, 100, False), (1, 3, 50, False), (1, 3, 50, True)])
        self.assertFalse(res.exceptions)

    def test_overload_site_can_be_first_priority(self):
        res = PriorityAllocator(ledger({1: 100, 2: 100})).run(
            [demand(1, 250)], [route(1, 1, overload=True), route(2, 2)])
        self.assertEqual(rows(res), [(1, 1, 100, False), (1, 2, 100, False), (1, 1, 50, True)])

    def test_capacity_is_per_period(self):
        res = PriorityAllocator(ledger({1: 100})).run(
            [demand(1, 100, period=1), demand(2, 100, period=2)],
            [route(1, 1, period=1), route(1, 1, period=2)])
        self.assertEqual(rows(res), [(1, 1, 100, False), (2, 1, 100, False)])

    def test_routing_is_per_period(self):
        # Site 1 is only routed in period 1; period-2 demand must go to site 2.
        res = PriorityAllocator(ledger({1: 1000, 2: 1000})).run(
            [demand(1, 10, period=2)], [route(1, 1, period=1), route(2, 1, period=2)])
        self.assertEqual(rows(res), [(1, 2, 10, False)])

    def test_capacity_uses_consumption_rate(self):
        res = PriorityAllocator(ledger({1: 50, 2: 0}, per_unit=0.2)).run(
            [demand(1, 1000)], [route(1, 1), route(2, 2, overload=True)])
        self.assertEqual(rows(res), [(1, 1, 250, False), (1, 2, 750, True)])

    def test_most_constrained_resource_limits_fit(self):
        led = CapacityLedger({(10, 1): 100, (11, 1): 30}, {(PART, 1, 1): [(10, 1.0), (11, 1.0)]})
        res = PriorityAllocator(led).run([demand(1, 50)], [route(1, 1, overload=True)])
        self.assertEqual(rows(res), [(1, 1, 30, False), (1, 1, 20, True)])

    def test_no_routing_is_exception(self):
        res = PriorityAllocator(ledger({1: 100})).run([demand(1, 10)], [])
        self.assertEqual([(e.unrouted_qty, e.reason_code) for e in res.exceptions], [(10, "NO_ROUTING")])

    # -- 2-level BOM: a route names the part's site and its component's site --

    def two_level(self, caps, level2):
        """Sites 1, 2 make the part; 3, 4 make the component (consumption at level 2 only)."""
        capacity = {(s, 1): c for s, c in caps.items()}
        consumption = {(PART, s, 1): [(s, 1.0)] for s in (1, 2)}
        consumption.update({(PART, s, 2): [(s, rate)] for s, rate in level2.items()})
        return CapacityLedger(capacity, consumption)

    def test_route_fits_only_what_both_sites_can_make_and_loads_both(self):
        led = self.two_level({1: 100, 3: 60}, {3: 1.0})
        res = PriorityAllocator(led).run([demand(1, 50)], [route(1, 1, component=3, overload=True)])
        self.assertEqual(legs(res), [(1, 1, 1, 50, False), (1, 3, 2, 50, False)])

    def test_component_capacity_limits_the_route(self):
        # assembly could take 100, the component fab only 60 -> 60 on p1, rest on p2
        led = self.two_level({1: 100, 2: 100, 3: 60, 4: 100}, {3: 1.0, 4: 1.0})
        res = PriorityAllocator(led).run(
            [demand(1, 90)], [route(1, 1, component=3), route(2, 2, component=4, overload=True)])
        self.assertEqual(legs(res), [(1, 1, 1, 60, False), (1, 3, 2, 60, False),
                                     (2, 2, 1, 30, False), (2, 4, 2, 30, False)])

    def test_component_rate_scales_the_fit(self):
        led = self.two_level({1: 1000, 3: 100}, {3: 2.0})   # 2 component hours per finished unit
        res = PriorityAllocator(led).run([demand(1, 80)], [route(1, 1, component=3, overload=True)])
        self.assertEqual(legs(res), [(1, 1, 1, 50, False), (1, 3, 2, 50, False),
                                     (1, 1, 1, 30, True), (1, 3, 2, 30, True)])

    def test_overload_goes_to_every_site_of_the_overload_route(self):
        led = self.two_level({1: 10, 2: 10, 3: 10, 4: 10}, {3: 1.0, 4: 1.0})
        res = PriorityAllocator(led).run(
            [demand(1, 50)], [route(1, 1, component=3, overload=True), route(2, 2, component=4)])
        self.assertEqual(legs(res), [(1, 1, 1, 10, False), (1, 3, 2, 10, False),
                                     (2, 2, 1, 10, False), (2, 4, 2, 10, False),
                                     (1, 1, 1, 30, True), (1, 3, 2, 30, True)])
        self.assertEqual(led.open_capacity(1, 1), -30)
        self.assertEqual(led.open_capacity(3, 1), -30)

    def test_same_site_for_both_levels_adds_up_shared_resource(self):
        # site 1 assembles (1.0/unit) and makes the component (0.5/unit) on the same resource 1
        led = CapacityLedger({(1, 1): 150}, {(PART, 1, 1): [(1, 1.0)], (PART, 1, 2): [(1, 0.5)]})
        res = PriorityAllocator(led).run([demand(1, 200)], [route(1, 1, component=1)])
        self.assertEqual(legs(res), [(1, 1, 1, 100, False), (1, 1, 2, 100, False)])
        self.assertEqual([(e.unrouted_qty, e.reason_code) for e in res.exceptions], [(100, "NO_OVERLOAD_SITE")])

    def test_no_overload_site_is_exception(self):
        res = PriorityAllocator(ledger({1: 100})).run([demand(1, 150)], [route(1, 1)])
        self.assertEqual(rows(res), [(1, 1, 100, False)])
        self.assertEqual([(e.unrouted_qty, e.reason_code) for e in res.exceptions], [(50, "NO_OVERLOAD_SITE")])


class SeedDatabaseTest(unittest.TestCase):
    """End-to-end on the sample data."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        db = Path(cls.tmp.name) / "aro.db"
        init_db(db)
        cls.conn = repo.connect(db)
        result = PriorityAllocator(repo.load_ledger(cls.conn)).run(
            repo.load_demands(cls.conn), repo.load_routing(cls.conn))
        cls.run_id = repo.save_run(cls.conn, result, name="test", started_at=datetime.now())

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    def q(self, sql):
        return [tuple(r) for r in self.conn.execute(sql, (self.run_id,) * sql.count("?"))]

    def test_every_unit_is_allocated_or_excepted(self):
        for demand_id, qty, accounted in self.q("""
            SELECT d.demand_id, d.quantity,
                   COALESCE((SELECT SUM(quantity) FROM routing_allocation
                             WHERE run_id=? AND demand_id=d.demand_id AND bom_level=1),0)
                 + COALESCE((SELECT SUM(unrouted_qty) FROM routing_exception WHERE run_id=? AND demand_id=d.demand_id),0)
            FROM demand d"""):
            self.assertAlmostEqual(qty, accounted, msg=f"demand {demand_id}")

    def test_allocations_only_use_routed_part_site_period(self):
        self.assertEqual(self.q("""
            SELECT a.allocation_id FROM routing_allocation a
            LEFT JOIN routing rt ON rt.part_id = a.part_id AND rt.period_id = a.period_id
                                AND rt.priority = a.routing_priority
            WHERE a.run_id = ? AND (rt.part_id IS NULL
                  OR a.site_id != CASE a.bom_level WHEN 1 THEN rt.site_id ELSE rt.component_site_id END)"""), [])

    def test_both_legs_of_a_route_get_the_same_quantity(self):
        self.assertEqual(self.q("""
            SELECT a.demand_id, a.routing_priority, a.overload_flag
            FROM routing_allocation a
            JOIN routing rt ON rt.part_id = a.part_id AND rt.period_id = a.period_id AND rt.priority = a.routing_priority
            WHERE a.run_id = ? AND rt.component_site_id IS NOT NULL
            GROUP BY a.demand_id, a.routing_priority, a.overload_flag
            HAVING COUNT(*) != 2 OR MIN(a.quantity) != MAX(a.quantity)"""), [])

    def test_only_overload_allocations_exceed_capacity(self):
        self.assertEqual(self.q("""
            SELECT c.resource_id, a.period_id
            FROM routing_allocation a
            JOIN consumption c ON c.part_id = a.part_id AND c.site_id = a.site_id AND c.bom_level = a.bom_level
            JOIN resource_capacity rc ON rc.resource_id = c.resource_id AND rc.period_id = a.period_id
            WHERE a.run_id = ? AND a.overload_flag = 0
            GROUP BY c.resource_id, a.period_id, rc.capacity
            HAVING SUM(a.quantity * c.qty_per_unit) > rc.capacity + 1e-6"""), [])

    def test_overload_only_at_overload_flagged_site(self):
        self.assertEqual(self.q("""
            SELECT a.allocation_id FROM routing_allocation a
            JOIN routing rt ON rt.part_id = a.part_id AND rt.period_id = a.period_id AND rt.priority = a.routing_priority
            WHERE a.run_id = ? AND a.overload_flag = 1 AND rt.overload_flag = 0"""), [])
        refs = {r[0] for r in self.q("""SELECT d.demand_ref FROM routing_allocation a JOIN demand d USING (demand_id)
                                        WHERE a.run_id = ? AND a.overload_flag = 1""")}
        self.assertEqual(refs, {"SO-10007", "SO-10019", "FC-20007", "SO-10020"})

    def test_two_level_part_in_sample(self):
        # SO-10020: p1 PEN+SJC limited by the SJC fab (600), p2 PEN+TPE limited by PEN (400), 200 overload
        self.assertEqual(self.q("""
            SELECT a.routing_priority, s.site_code, a.bom_level, a.quantity, a.overload_flag
            FROM routing_allocation a JOIN demand d USING (demand_id) JOIN site s ON s.site_id = a.site_id
            WHERE a.run_id = ? AND d.demand_ref = 'SO-10020'
            ORDER BY a.overload_flag, a.routing_priority, a.bom_level"""),
            [(1, "PEN", 1, 600, 0), (1, "SJC", 2, 600, 0), (2, "PEN", 1, 400, 0), (2, "TPE", 2, 400, 0),
             (2, "PEN", 1, 200, 1), (2, "TPE", 2, 200, 1)])

    def test_unrouted_part_is_exception(self):
        self.assertEqual(self.q("""SELECT d.demand_ref, e.reason_code FROM routing_exception e
                                   JOIN demand d USING (demand_id) WHERE e.run_id = ?"""),
                         [("SO-10011", "NO_ROUTING")])

    def test_dashboard_payload_splits_normal_and_overload(self):
        payload = build_payload(self.conn, self.run_id)
        mty_w1 = [l for l in payload["loads"] if l["resource_id"] == 9 and l["period_id"] == 1]
        self.assertEqual(sorted((l["qty"], l["overload"]) for l in mty_w1), [(90, 1), (160, 0)])
        self.assertEqual(payload["totals"]["overload"], 405)   # counted once per route, not per site
        html = render(payload)
        self.assertNotIn("/*__DATA__*/", html)
        self.assertIn('"demand_ref": "SO-10019"', html)


if __name__ == "__main__":
    unittest.main()
