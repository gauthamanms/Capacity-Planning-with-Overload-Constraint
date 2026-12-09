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


def route(site, priority, overload=False, period=1, part=PART):
    return RoutingOption(part, site, f"S{site}", period, priority, overload)


def ledger(cap_by_site, per_unit=1.0, periods=(1, 2)):
    """One resource per site (resource_id == site_id), same capacity every period."""
    capacity = {(s, p): c for s, c in cap_by_site.items() for p in periods}
    consumption = {(PART, s): [(s, per_unit)] for s in cap_by_site}
    return CapacityLedger(capacity, consumption)


def rows(result):
    return [(a.demand_id, a.site_id, a.quantity, a.overload_flag) for a in result.allocations]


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
        led = CapacityLedger({(10, 1): 100, (11, 1): 30}, {(PART, 1): [(10, 1.0), (11, 1.0)]})
        res = PriorityAllocator(led).run([demand(1, 50)], [route(1, 1, overload=True)])
        self.assertEqual(rows(res), [(1, 1, 30, False), (1, 1, 20, True)])

    def test_no_routing_is_exception(self):
        res = PriorityAllocator(ledger({1: 100})).run([demand(1, 10)], [])
        self.assertEqual([(e.unrouted_qty, e.reason_code) for e in res.exceptions], [(10, "NO_ROUTING")])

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
                   COALESCE((SELECT SUM(quantity) FROM routing_allocation WHERE run_id=? AND demand_id=d.demand_id),0)
                 + COALESCE((SELECT SUM(unrouted_qty) FROM routing_exception WHERE run_id=? AND demand_id=d.demand_id),0)
            FROM demand d"""):
            self.assertAlmostEqual(qty, accounted, msg=f"demand {demand_id}")

    def test_allocations_only_use_routed_part_site_period(self):
        self.assertEqual(self.q("""
            SELECT a.allocation_id FROM routing_allocation a
            LEFT JOIN routing rt ON rt.part_id = a.part_id AND rt.site_id = a.site_id AND rt.period_id = a.period_id
            WHERE a.run_id = ? AND rt.part_id IS NULL"""), [])

    def test_only_overload_allocations_exceed_capacity(self):
        self.assertEqual(self.q("""
            SELECT c.resource_id, a.period_id
            FROM routing_allocation a
            JOIN consumption c ON c.part_id = a.part_id AND c.site_id = a.site_id
            JOIN resource_capacity rc ON rc.resource_id = c.resource_id AND rc.period_id = a.period_id
            WHERE a.run_id = ? AND a.overload_flag = 0
            GROUP BY c.resource_id, a.period_id, rc.capacity
            HAVING SUM(a.quantity * c.qty_per_unit) > rc.capacity + 1e-6"""), [])

    def test_overload_only_at_overload_flagged_site(self):
        self.assertEqual(self.q("""
            SELECT a.allocation_id FROM routing_allocation a
            JOIN routing rt ON rt.part_id = a.part_id AND rt.site_id = a.site_id AND rt.period_id = a.period_id
            WHERE a.run_id = ? AND a.overload_flag = 1 AND rt.overload_flag = 0"""), [])
        refs = {r[0] for r in self.q("""SELECT d.demand_ref FROM routing_allocation a JOIN demand d USING (demand_id)
                                        WHERE a.run_id = ? AND a.overload_flag = 1""")}
        self.assertEqual(refs, {"SO-10007", "SO-10019", "FC-20007"})

    def test_unrouted_part_is_exception(self):
        self.assertEqual(self.q("""SELECT d.demand_ref, e.reason_code FROM routing_exception e
                                   JOIN demand d USING (demand_id) WHERE e.run_id = ?"""),
                         [("SO-10011", "NO_ROUTING")])

    def test_dashboard_payload_splits_normal_and_overload(self):
        payload = build_payload(self.conn, self.run_id)
        mty_w1 = [l for l in payload["loads"] if l["resource_id"] == 9 and l["period_id"] == 1]
        self.assertEqual(sorted((l["qty"], l["overload"]) for l in mty_w1), [(90, 1), (160, 0)])
        self.assertEqual(payload["totals"]["overload"], 205)
        html = render(payload)
        self.assertNotIn("/*__DATA__*/", html)
        self.assertIn('"demand_ref": "SO-10019"', html)


if __name__ == "__main__":
    unittest.main()
