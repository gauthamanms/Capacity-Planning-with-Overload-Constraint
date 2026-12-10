"""Priority-based allocator.

1. Demand is processed one line at a time, most important first
   (demand.priority ascending, then period, then id).
2. The routing table gives the routes the part may run on in the demand's
   period, tried in routing priority order (1 first). A route is one site
   (single-level BOM) or two: the site that makes the part (BOM level 1) and
   the site that makes its component (BOM level 2), with no lead time.
3. On each route the allocator checks the open capacity, in that period, of
   every resource the part consumes at every site of the route. The quantity
   that fits is the minimum across all those resources, so a route only takes
   what both BOM levels can make. It allocates what fits to every site of the
   route and moves on to the next priority route with the remainder.
4. When every route has been tried and quantity is left over, the remainder
   goes to the route with overload_flag = 1, ignoring capacity, and is loaded
   on every site of that route flagged as overload. Its capacity is still
   consumed, so the resources show above 100% load.
5. With no routing at all, or no overload route, the remainder is recorded as
   a routing exception.
"""
from __future__ import annotations

import math
from collections import defaultdict

from .models import Allocation, Demand, RoutingException, RoutingOption, RoutingResult

EPS = 1e-9


class CapacityLedger:
    """Open capacity per (resource, period), drawn down as allocations are made."""

    def __init__(self, capacity: dict[tuple[int, int], float],
                 consumption: dict[tuple[int, int, int], list[tuple[int, float]]]):
        self._open = dict(capacity)          # (resource_id, period_id) -> open capacity
        self._consumption = consumption      # (part_id, site_id, bom_level) -> [(resource_id, qty_per_unit)]

    def open_capacity(self, resource_id: int, period_id: int) -> float:
        return self._open.get((resource_id, period_id), 0.0)

    def rates(self, part_id: int, legs: list[tuple[int, int]]) -> dict[int, float]:
        """Resource used per unit of the part across every (site, bom_level) leg of a route.
        A resource used by both legs counts both rates."""
        rates: dict[int, float] = defaultdict(float)
        for site_id, level in legs:
            for resource_id, per_unit in self._consumption.get((part_id, site_id, level), []):
                rates[resource_id] += per_unit
        return rates

    def units_that_fit(self, part_id: int, legs: list[tuple[int, int]], period_id: int) -> float:
        fit = math.inf                       # no consumption rows = unconstrained
        for resource_id, per_unit in self.rates(part_id, legs).items():
            fit = min(fit, max(0.0, self.open_capacity(resource_id, period_id)) / per_unit)
        return fit

    def full_resources(self, part_id: int, legs: list[tuple[int, int]], period_id: int) -> list[int]:
        return [r for r in self.rates(part_id, legs) if self.open_capacity(r, period_id) <= EPS]

    def consume(self, part_id: int, legs: list[tuple[int, int]], period_id: int, qty: float) -> None:
        for resource_id, per_unit in self.rates(part_id, legs).items():
            # Overload may take open capacity below zero; that is intended.
            self._open[(resource_id, period_id)] = self.open_capacity(resource_id, period_id) - qty * per_unit


class PriorityAllocator:
    def __init__(self, ledger: CapacityLedger, period_codes: dict[int, str] | None = None):
        self.ledger = ledger
        self.period_codes = period_codes or {}

    def run(self, demands: list[Demand], routing: list[RoutingOption]) -> RoutingResult:
        by_part_period: dict[tuple[int, int], list[RoutingOption]] = defaultdict(list)
        for r in routing:
            by_part_period[(r.part_id, r.period_id)].append(r)
        for options in by_part_period.values():
            options.sort(key=lambda r: r.priority)

        result = RoutingResult()
        for d in sorted(demands, key=lambda d: (d.priority, d.period_id, d.demand_id)):
            self._allocate(d, by_part_period.get((d.part_id, d.period_id), []), result)
        return result

    def _allocate(self, d: Demand, options: list[RoutingOption], result: RoutingResult) -> None:
        log = result.log
        period = self.period_codes.get(d.period_id, d.period_id)
        log.append(f"{d.demand_ref} prio={d.priority} part={d.part_id} period={period} qty={d.quantity:g}")

        if not options:
            result.exceptions.append(RoutingException(
                d.demand_id, d.quantity, "NO_ROUTING", "part has no routing in this period"))
            log.append("  ! NO_ROUTING")
            return

        remaining = d.quantity

        # Pass 1: routes in priority order, within the capacity of every site on the route.
        for r in options:
            if remaining <= EPS:
                break
            fit = self.ledger.units_that_fit(d.part_id, r.legs, d.period_id)
            qty = remaining if fit == math.inf else min(remaining, math.floor(fit + EPS))
            tag = f"  p{r.priority} {r.label}"
            if qty <= 0:
                full = self.ledger.full_resources(d.part_id, r.legs, d.period_id)
                log.append(f"{tag}: no open capacity (full resources: {full}), next")
                continue
            self._place(d, r, qty, overload=False, result=result)
            remaining -= qty
            log.append(f"{tag}: allocated {qty:g}, remaining {remaining:g}")

        if remaining <= EPS:
            return

        # Pass 2: all routes tried -> the overload route takes the rest.
        overload = next((r for r in options if r.overload_flag), None)
        if overload is None:
            result.exceptions.append(RoutingException(
                d.demand_id, remaining, "NO_OVERLOAD_SITE", "capacity exhausted and no overload route in routing"))
            log.append(f"  ! NO_OVERLOAD_SITE: {remaining:g} unrouted")
            return
        self._place(d, overload, remaining, overload=True, result=result)
        log.append(f"  OVERLOAD {overload.label}: allocated {remaining:g} beyond capacity")

    def _place(self, d: Demand, r: RoutingOption, qty: float, *, overload: bool, result: RoutingResult) -> None:
        """Load qty on every site of the route: one allocation per BOM level."""
        self.ledger.consume(d.part_id, r.legs, d.period_id, qty)
        for site_id, level in r.legs:
            result.allocations.append(Allocation(
                demand_id=d.demand_id, part_id=d.part_id, site_id=site_id, period_id=d.period_id,
                quantity=qty, routing_priority=r.priority, overload_flag=overload, bom_level=level))
