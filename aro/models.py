"""Plain data objects shared by the allocator and the repository."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Demand:
    demand_id: int
    demand_ref: str
    part_id: int
    period_id: int
    quantity: float
    priority: int          # lower = allocated first


@dataclass(frozen=True)
class RoutingOption:
    """One row of the routing table: a route of one or two sites."""
    part_id: int
    site_id: int           # BOM level 1: makes the part
    site_code: str
    period_id: int
    priority: int          # 1 = load first
    overload_flag: bool
    component_site_id: int | None = None     # BOM level 2: makes its component
    component_site_code: str | None = None

    @property
    def legs(self) -> list[tuple[int, int]]:
        """(site_id, bom_level) for every site the route loads."""
        legs = [(self.site_id, 1)]
        if self.component_site_id is not None:
            legs.append((self.component_site_id, 2))
        return legs

    @property
    def label(self) -> str:
        return self.site_code + (f"+{self.component_site_code}" if self.component_site_id is not None else "")


@dataclass
class Allocation:
    demand_id: int
    part_id: int
    site_id: int
    period_id: int
    quantity: float
    routing_priority: int
    overload_flag: bool = False
    bom_level: int = 1     # 1 = the part's site, 2 = the route's component site


@dataclass
class RoutingException:
    demand_id: int
    unrouted_qty: float
    reason_code: str       # NO_ROUTING | NO_OVERLOAD_SITE
    details: str


@dataclass
class RoutingResult:
    allocations: list[Allocation] = field(default_factory=list)
    exceptions: list[RoutingException] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
