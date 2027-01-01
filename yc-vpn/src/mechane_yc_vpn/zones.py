"""Which zones to try, in which order, and what each needs from the cloud's quotas.

A zone the cloud reports as UP can still refuse a VM, and quotas differ per
zone, so the decision is made from the zone list and the quota limits before
anything is created; whatever the decision lets through is then tried in order.
A quota the cloud does not list for a zone is unknown rather than zero, so
such a zone is tried.
"""

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from ipaddress import IPv4Network
from typing import Final

from mechane_yc_vpn.resources import Quota, Zone

DEFAULT_ZONES: Final = (
    "ru-central1-a",
    "ru-central1-d",
    "ru-central1-e",
    "ru-central1-b",
)

GIB: Final = 1024**3
INSTANCE_CORES: Final = 2
INSTANCE_CORE_FRACTION: Final = 20
INSTANCE_MEMORY_GIB: Final = 1
BOOT_DISK_GIB: Final = 10

# Next to the subnets YC creates in a default network, which start at 10.128.0.0/24.
SUBNET_POOL: Final = IPv4Network("10.128.0.0/9")
SUBNET_PREFIX: Final = 24


@dataclass(frozen=True)
class Requirement:
    quota_id: str
    amount: int
    in_bytes: bool = False


@dataclass(frozen=True)
class Rejection:
    zone: str
    reason: str


@dataclass(frozen=True)
class ZonePlan:
    candidates: tuple[str, ...]
    rejections: tuple[Rejection, ...]


def requirements(zone: str, *, needs_subnet: bool) -> tuple[Requirement, ...]:
    needed = (
        Requirement("compute.instances.count", 1),
        Requirement(f"compute.instanceCores.count.{zone}", INSTANCE_CORES),
        Requirement(
            f"compute.instanceMemory.size.{zone}",
            INSTANCE_MEMORY_GIB * GIB,
            in_bytes=True,
        ),
        Requirement("compute.disks.count", 1),
        Requirement(
            f"compute.hddDisks.size.{zone}", BOOT_DISK_GIB * GIB, in_bytes=True
        ),
        Requirement("vpc.externalStaticAddresses.count", 1),
    )
    if needs_subnet:
        return (*needed, Requirement("vpc.subnets.count", 1))
    return needed


def _amount(value: int, *, in_bytes: bool) -> str:
    if in_bytes:
        return f"{value / GIB:g} GiB"
    return str(value)


def quota_shortfall(
    requirement: Requirement, quotas: Mapping[str, Quota]
) -> str | None:
    quota = quotas.get(requirement.quota_id)
    if quota is None:
        return None
    free = max(quota.limit - quota.usage, 0)
    if free >= requirement.amount:
        return None
    return (
        f"quota {requirement.quota_id} has "
        f"{_amount(free, in_bytes=requirement.in_bytes)} free, "
        f"{_amount(requirement.amount, in_bytes=requirement.in_bytes)} needed"
    )


def plan_zones(
    order: Sequence[str],
    zones: Iterable[Zone],
    quotas: Mapping[str, Quota] | None,
    zones_with_subnet: AbstractSet[str],
) -> ZonePlan:
    status_of = {zone.zone_id: zone.status for zone in zones}
    candidates: list[str] = []
    rejections: list[Rejection] = []
    for zone in order:
        reason = _rejection_reason(zone, status_of, quotas, zones_with_subnet)
        if reason is None:
            candidates.append(zone)
        else:
            rejections.append(Rejection(zone, reason))
    return ZonePlan(tuple(candidates), tuple(rejections))


def _rejection_reason(
    zone: str,
    status_of: Mapping[str, str],
    quotas: Mapping[str, Quota] | None,
    zones_with_subnet: AbstractSet[str],
) -> str | None:
    status = status_of.get(zone)
    if status is None:
        return "the cloud lists no such zone"
    if status != "UP":
        return f"zone status is {status}"
    if quotas is None:
        return None
    needed = requirements(zone, needs_subnet=zone not in zones_with_subnet)
    shortfalls = [
        shortfall
        for requirement in needed
        if (shortfall := quota_shortfall(requirement, quotas)) is not None
    ]
    return "; ".join(shortfalls) if shortfalls else None


def free_subnet(taken: Iterable[IPv4Network]) -> IPv4Network | None:
    occupied = tuple(taken)
    return next(
        (
            candidate
            for candidate in SUBNET_POOL.subnets(new_prefix=SUBNET_PREFIX)
            if not any(candidate.overlaps(network) for network in occupied)
        ),
        None,
    )
