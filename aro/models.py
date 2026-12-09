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
    """One row of the routing table."""
    part_id: int
    site_id: int
    site_code: str
    period_id: int
    priority: int          # 1 = load first
    overload_flag: bool


@dataclass
class Allocation:
    demand_id: int
    part_id: int
    site_id: int
    period_id: int
    quantity: float
    routing_priority: int
    overload_flag: bool = False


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
