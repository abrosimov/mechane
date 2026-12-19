"""Parsing the JSON yc prints for instances, addresses, subnets and quotas."""

import re
from ipaddress import IPv4Network

import pytest

from mechane_yc_vpn.resources import (
    Address,
    Instance,
    Quota,
    YcOutputError,
    parse_address,
    parse_instance,
    parse_list,
    parse_quota_limits,
    parse_subnet,
    parse_zone,
)
from mechane_yc_vpn.yc import JsonValue


def test_instance_nat_address_comes_from_the_first_interface() -> None:
    document: JsonValue = {
        "id": "fhm1",
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
        "labels": {"managed-by": "yc-vpn"},
        "network_interfaces": [
            {
                "primary_v4_address": {
                    "address": "10.128.0.5",
                    "one_to_one_nat": {"address": "203.0.113.7", "ip_version": "IPV4"},
                }
            }
        ],
    }

    assert parse_instance(document) == Instance(
        instance_id="fhm1",
        name="yc-vpn",
        zone_id="ru-central1-a",
        status="RUNNING",
        labels={"managed-by": "yc-vpn"},
        nat_address="203.0.113.7",
    )


def test_instance_without_labels_or_interfaces_has_none() -> None:
    document: JsonValue = {
        "id": "fhm1",
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "STOPPED",
    }

    instance = parse_instance(document)

    assert instance.labels == {}
    assert instance.nat_address is None


def test_instance_without_status_raises() -> None:
    with pytest.raises(YcOutputError, match="instance"):
        _ = parse_instance({"id": "fhm1", "name": "yc-vpn", "zone_id": "ru-central1-a"})


def test_address_ip_and_zone_come_from_the_external_address() -> None:
    document: JsonValue = {
        "id": "e9b1",
        "name": "yc-vpn",
        "external_ipv4_address": {"address": "203.0.113.7", "zone_id": "ru-central1-d"},
    }

    assert parse_address(document) == Address(
        address_id="e9b1", name="yc-vpn", ip="203.0.113.7", zone_id="ru-central1-d"
    )


def subnet(blocks: JsonValue) -> JsonValue:
    return {
        "id": "e2l1",
        "name": "default-ru-central1-a",
        "zone_id": "ru-central1-a",
        "network_id": "enp1",
        "v4_cidr_blocks": blocks,
    }


def test_subnet_ranges_are_ipv4_networks() -> None:
    parsed = parse_subnet(subnet(["10.128.0.0/24", "10.200.0.0/16"]))

    assert parsed.ranges == (IPv4Network("10.128.0.0/24"), IPv4Network("10.200.0.0/16"))


def test_subnet_range_that_is_not_cidr_raises() -> None:
    with pytest.raises(YcOutputError, match=re.escape("not IPv4 CIDR: 10.128.0.0/33")):
        _ = parse_subnet(subnet(["10.128.0.0/33"]))


def quota(limit: JsonValue, usage: JsonValue = None) -> JsonValue:
    entry: dict[str, JsonValue] = {"quota_id": "compute.disks.count", "limit": limit}
    if usage is not None:
        entry["usage"] = usage
    return {"quota_limits": [entry]}


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param(quota(32, 3), Quota(32, 3), id="integers"),
        pytest.param(quota(32.0, 3.0), Quota(32, 3), id="integral floats"),
        pytest.param(quota("32", "3"), Quota(32, 3), id="digit strings"),
        pytest.param(quota(32), Quota(32, 0), id="usage missing"),
    ],
)
def test_quota_limit_and_usage_are_counts(document: JsonValue, expected: Quota) -> None:
    assert parse_quota_limits(document) == {"compute.disks.count": expected}


@pytest.mark.parametrize(
    "limit",
    [
        pytest.param(True, id="bool"),
        pytest.param("many", id="word"),
        pytest.param(1.5, id="fraction"),
    ],
)
def test_quota_that_is_not_a_count_raises(limit: JsonValue) -> None:
    with pytest.raises(YcOutputError, match=re.escape("compute.disks.count")):
        _ = parse_quota_limits(quota(limit))


def test_quota_document_without_limits_is_empty() -> None:
    assert parse_quota_limits({}) == {}


def test_parse_list_of_nothing_is_empty() -> None:
    assert parse_list(None, parse_zone, "zones") == ()


def test_parse_list_of_something_else_raises() -> None:
    with pytest.raises(YcOutputError, match="zones in an unexpected shape"):
        _ = parse_list({"id": "ru-central1-a"}, parse_zone, "zones")
