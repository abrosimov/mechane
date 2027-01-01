"""Which zones are tried, in which order, and the choice of a free subnet."""

from ipaddress import IPv4Network

from mechane_yc_vpn.resources import Quota, Zone
from mechane_yc_vpn.zones import (
    DEFAULT_ZONES,
    GIB,
    Rejection,
    ZonePlan,
    free_subnet,
    plan_zones,
)

A, D, E, B = DEFAULT_ZONES
ALL_UP = tuple(Zone(zone, "UP") for zone in DEFAULT_ZONES)
ALL_SUBNETS = frozenset(DEFAULT_ZONES)


def test_a_zone_short_of_disk_quota_is_rejected_with_the_amounts() -> None:
    quotas = {f"compute.hddDisks.size.{A}": Quota(20 * GIB, 15 * GIB)}

    plan = plan_zones(DEFAULT_ZONES, ALL_UP, quotas, ALL_SUBNETS)

    assert plan == ZonePlan(
        candidates=(D, E, B),
        rejections=(
            Rejection(
                A, f"quota compute.hddDisks.size.{A} has 5 GiB free, 10 GiB needed"
            ),
        ),
    )


def test_a_zone_that_is_down_or_unlisted_is_rejected() -> None:
    zones = (Zone(A, "DOWN"), Zone(D, "UP"), Zone(B, "UP"))

    plan = plan_zones(DEFAULT_ZONES, zones, {}, ALL_SUBNETS)

    assert plan == ZonePlan(
        candidates=(D, B),
        rejections=(
            Rejection(A, "zone status is DOWN"),
            Rejection(E, "the cloud lists no such zone"),
        ),
    )


def test_without_quotas_every_zone_that_is_up_is_a_candidate() -> None:
    zones = (*ALL_UP[:3], Zone(B, "DOWN"))

    plan = plan_zones(DEFAULT_ZONES, zones, None, frozenset())

    assert plan.candidates == (A, D, E)


def test_a_quota_the_cloud_does_not_list_rejects_nothing() -> None:
    quotas = {"compute.gpus.count": Quota(0, 0)}

    plan = plan_zones(DEFAULT_ZONES, ALL_UP, quotas, frozenset())

    assert plan.candidates == DEFAULT_ZONES


def test_the_subnet_quota_counts_only_for_a_zone_without_a_subnet() -> None:
    quotas = {"vpc.subnets.count": Quota(4, 4)}

    plan = plan_zones(DEFAULT_ZONES, ALL_UP, quotas, frozenset({A, B}))

    assert plan.candidates == (A, B)
    assert [item.zone for item in plan.rejections] == [D, E]
    assert {item.reason for item in plan.rejections} == {
        "quota vpc.subnets.count has 0 free, 1 needed"
    }


def test_no_free_static_address_rejects_every_zone() -> None:
    quotas = {"vpc.externalStaticAddresses.count": Quota(2, 2)}

    plan = plan_zones(DEFAULT_ZONES, ALL_UP, quotas, ALL_SUBNETS)

    assert plan.candidates == ()
    assert [item.zone for item in plan.rejections] == list(DEFAULT_ZONES)


def test_free_subnet_is_the_first_unused_slash_24() -> None:
    taken = [IPv4Network("10.128.0.0/24"), IPv4Network("10.129.0.0/24")]

    assert free_subnet(taken) == IPv4Network("10.128.1.0/24")


def test_free_subnet_skips_a_block_overlapping_a_larger_range() -> None:
    taken = [IPv4Network("10.128.0.0/23")]

    assert free_subnet(taken) == IPv4Network("10.128.2.0/24")


def test_free_subnet_of_a_full_pool_is_none() -> None:
    assert free_subnet([IPv4Network("10.128.0.0/9")]) is None
