"""Parsing the JSON yc prints for instances, addresses, subnets and quotas."""

import re
from collections.abc import Callable
from ipaddress import IPv4Network

import pytest

from mechane_yc_vpn.messages import JsonValue
from mechane_yc_vpn.resources import (
    Address,
    Disk,
    Instance,
    Network,
    Quota,
    Subnet,
    YcOutputError,
    Zone,
    parse_address,
    parse_disk,
    parse_folder_cloud_id,
    parse_instance,
    parse_list,
    parse_network,
    parse_quota_limits,
    parse_subnet,
    parse_zone,
)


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
    ("limit", "shown"),
    [
        pytest.param(True, "True", id="bool"),
        pytest.param("many", "many", id="word"),
        pytest.param(1.5, "1.5", id="fraction"),
    ],
)
def test_quota_that_is_not_a_count_raises_showing_the_value(
    limit: JsonValue, shown: str
) -> None:
    with pytest.raises(YcOutputError) as caught:
        _ = parse_quota_limits(quota(limit))

    assert "quota limits" in str(caught.value)
    assert shown in str(caught.value)


def test_quota_without_an_id_raises() -> None:
    document: JsonValue = {"quota_limits": [{"limit": 32, "usage": 3}]}

    with pytest.raises(YcOutputError, match="without a string quota_id"):
        _ = parse_quota_limits(document)


def test_quota_limits_ignore_fields_the_schema_does_not_declare() -> None:
    document: JsonValue = {
        "quota_limits": [
            {"quota_id": "a", "limit": 1, "usage": 0, "unit": "count"},
            {"quota_id": "b", "limit": "2", "usage": "1", "tags": [1, None]},
        ],
        "next_page_token": "",
    }

    assert parse_quota_limits(document) == {"a": Quota(1, 0), "b": Quota(2, 1)}


def test_quota_document_without_limits_is_empty() -> None:
    assert parse_quota_limits({}) == {}


def test_parse_list_of_nothing_is_empty() -> None:
    assert parse_list(None, parse_zone, "zones") == ()


def test_parse_list_of_something_else_raises() -> None:
    with pytest.raises(YcOutputError, match="zones in an unexpected shape"):
        _ = parse_list({"id": "ru-central1-a"}, parse_zone, "zones")


@pytest.mark.parametrize(
    "item",
    [
        pytest.param(1, id="number"),
        pytest.param("ru-central1-a", id="string"),
        pytest.param(None, id="null"),
        pytest.param(["ru-central1-a"], id="list"),
    ],
)
def test_parse_list_with_an_item_that_is_not_an_object_raises(item: JsonValue) -> None:
    items: JsonValue = [{"id": "ru-central1-b", "status": "UP"}, item]

    with pytest.raises(YcOutputError, match="zone"):
        _ = parse_list(items, parse_zone, "zones")


def test_parse_list_reads_every_item_in_order() -> None:
    items: JsonValue = [
        {"id": "ru-central1-b", "status": "UP"},
        {"id": "ru-central1-a", "status": "UP"},
    ]

    zones = parse_list(items, parse_zone, "zones")

    assert [zone.zone_id for zone in zones] == ["ru-central1-b", "ru-central1-a"]


def test_a_zone_with_a_status_this_tool_does_not_list_is_read_as_it_is() -> None:
    document: JsonValue = {
        "id": "ru-central1-z",
        "status": "SOMETHING_ADDED_LATER",
        "region_id": "ru-central1",
        "labels": {"a": "b"},
    }

    assert parse_zone(document) == Zone("ru-central1-z", "SOMETHING_ADDED_LATER")


def test_an_instance_with_unknown_fields_and_status_is_read_as_it_is() -> None:
    document: JsonValue = {
        "id": "fhm1",
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "SOMETHING_ADDED_LATER",
        "platform_id": "standard-v3",
        "resources": {"memory": "1073741824", "cores": "2"},
        "boot_disk": None,
        "secondary_disks": [{"disk_id": "x"}],
        "network_interfaces": [
            {
                "index": "0",
                "primary_v4_address": {
                    "address": "10.128.0.5",
                    "one_to_one_nat": {"address": "203.0.113.7", "ip_version": "IPV4"},
                    "dns_records": [{"fqdn": "a."}],
                },
            }
        ],
    }

    assert parse_instance(document) == Instance(
        instance_id="fhm1",
        name="yc-vpn",
        zone_id="ru-central1-a",
        status="SOMETHING_ADDED_LATER",
        nat_address="203.0.113.7",
    )


@pytest.mark.parametrize(
    "interfaces",
    [
        pytest.param([{}], id="empty interface"),
        pytest.param([{"primary_v4_address": {"address": "10.0.0.5"}}], id="no nat"),
        pytest.param(
            [{"primary_v4_address": {"one_to_one_nat": {"address": ""}}}], id="blank"
        ),
        pytest.param(
            [
                {"primary_v4_address": {"address": "10.0.0.5"}},
                {"primary_v4_address": {"one_to_one_nat": {"address": "203.0.113.9"}}},
            ],
            id="only the second has one",
        ),
        pytest.param(None, id="null"),
    ],
)
def test_an_instance_whose_first_interface_has_no_nat_address_has_none(
    interfaces: JsonValue,
) -> None:
    document: JsonValue = {
        "id": "fhm1",
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
        "network_interfaces": interfaces,
    }

    assert parse_instance(document).nat_address is None


type Labelled = Instance | Address | Disk


def labelled(labels: JsonValue) -> JsonValue:
    return {
        "id": "x1",
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
        "labels": labels,
    }


LABELLED_PARSERS = pytest.mark.parametrize(
    "parse",
    [parse_instance, parse_address, parse_disk],
    ids=["instance", "address", "disk"],
)


@LABELLED_PARSERS
@pytest.mark.parametrize(
    "labels",
    [
        pytest.param({"managed-by": 1}, id="number"),
        pytest.param({"managed-by": True}, id="boolean"),
        pytest.param({"managed-by": ["yc-vpn"]}, id="list"),
        pytest.param({"managed-by": {"by": "yc-vpn"}}, id="object"),
        pytest.param(["managed-by"], id="labels a list"),
    ],
)
def test_labels_that_are_not_strings_are_rejected(
    parse: Callable[[JsonValue], Labelled], labels: JsonValue
) -> None:
    with pytest.raises(YcOutputError, match="schema rejects"):
        _ = parse(labelled(labels))


@LABELLED_PARSERS
@pytest.mark.parametrize("labels", [None, {}], ids=["null", "empty"])
def test_labels_that_are_null_or_empty_read_as_no_labels(
    parse: Callable[[JsonValue], Labelled], labels: JsonValue
) -> None:
    assert parse(labelled(labels)).labels == {}


@pytest.mark.parametrize(
    "identifier",
    [
        pytest.param(5, id="number"),
        pytest.param(True, id="boolean"),
        pytest.param(["a"], id="list"),
        pytest.param({"a": "b"}, id="object"),
    ],
)
def test_an_id_that_is_not_a_string_is_a_yc_output_error(
    identifier: JsonValue,
) -> None:
    document: JsonValue = {
        "id": identifier,
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
    }

    with pytest.raises(YcOutputError, match="instance"):
        _ = parse_instance(document)


type Parsed = Zone | Instance | Address | Disk | Network | Subnet


@pytest.mark.parametrize(
    "parse",
    [
        parse_zone,
        parse_instance,
        parse_address,
        parse_disk,
        parse_network,
        parse_subnet,
    ],
    ids=["zone", "instance", "address", "disk", "network", "subnet"],
)
@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="array"),
        pytest.param("RUNNING", id="string"),
        pytest.param(7, id="number"),
        pytest.param(None, id="null"),
    ],
)
def test_something_that_is_not_an_object_is_a_yc_output_error(
    parse: Callable[[JsonValue], Parsed], document: JsonValue
) -> None:
    with pytest.raises(YcOutputError):
        _ = parse(document)


def test_a_folder_reads_its_cloud_id_and_ignores_the_rest() -> None:
    document: JsonValue = {
        "id": "b1g1",
        "cloud_id": "b1c1",
        "name": "default",
        "labels": {"a": "b"},
        "status": "ACTIVE",
    }

    assert parse_folder_cloud_id(document) == "b1c1"


def test_a_folder_without_a_cloud_id_raises() -> None:
    with pytest.raises(YcOutputError, match="without a string cloud_id"):
        _ = parse_folder_cloud_id({"id": "b1g1"})


def test_an_address_and_a_disk_ignore_the_fields_they_do_not_declare() -> None:
    address: JsonValue = {
        "id": "e9b1",
        "name": "yc-vpn",
        "reserved": True,
        "type": "EXTERNAL",
        "ip_version": "IPV4",
        "external_ipv4_address": {
            "address": "203.0.113.7",
            "zone_id": "ru-central1-d",
            "requirements": {"ddos_protection_provider": "x"},
        },
    }
    disk: JsonValue = {
        "id": "fhd1",
        "name": "yc-vpn",
        "size": "10737418240",
        "status": "READY",
        "labels": {"managed-by": "yc-vpn"},
    }

    assert parse_address(address) == Address(
        "e9b1", "yc-vpn", "203.0.113.7", "ru-central1-d"
    )
    assert parse_disk(disk) == Disk("fhd1", "yc-vpn", {"managed-by": "yc-vpn"})


INTERNAL_ADDRESS_ID = "e9booc71404vqu2jgenl"
YC_VPN_ADDRESS_ID = "e9bv2mn34km83svec702"


def folder_addresses(*, with_ip: bool) -> JsonValue:
    external: dict[str, JsonValue] = {"zone_id": "ru-central1-a", "requirements": {}}
    if with_ip:
        external["address"] = "203.0.113.7"
    return [
        {
            "id": INTERNAL_ADDRESS_ID,
            "created_at": "2026-12-19T18:34:57Z",
            "internal_ipv4_address": {"subnet_id": "e9b9eiufj2qdterlncee"},
            "used": True,
            "type": "INTERNAL",
            "ip_version": "IPV4",
        },
        {
            "id": YC_VPN_ADDRESS_ID,
            "created_at": "2026-12-19T18:34:44Z",
            "name": "yc-vpn",
            "labels": {"managed-by": "yc-vpn"},
            "external_ipv4_address": external,
            "reserved": True,
            "used": True,
            "type": "EXTERNAL",
            "ip_version": "IPV4",
        },
    ]


@pytest.mark.parametrize(
    ("with_ip", "ip"),
    [
        pytest.param(True, "203.0.113.7", id="listing shows the ip"),
        pytest.param(False, None, id="listing has no ip"),
    ],
)
def test_a_folder_listing_of_addresses_reads_the_unnamed_internal_one_too(
    *, with_ip: bool, ip: str | None
) -> None:
    internal, external = parse_list(
        folder_addresses(with_ip=with_ip), parse_address, "addresses"
    )

    assert internal.address_id == INTERNAL_ADDRESS_ID
    assert not internal.name
    assert internal.ip is None
    assert internal.zone_id is None
    assert internal.labels == {}
    assert external == Address(
        YC_VPN_ADDRESS_ID, "yc-vpn", ip, "ru-central1-a", {"managed-by": "yc-vpn"}
    )


def test_an_instance_without_a_name_is_read_with_its_id() -> None:
    document: JsonValue = {
        "id": "fhm2",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
    }

    instance = parse_instance(document)

    assert instance.instance_id == "fhm2"
    assert not instance.name
    assert instance.zone_id == "ru-central1-a"
    assert instance.status == "RUNNING"


def test_a_disk_without_a_name_is_read_with_its_id() -> None:
    disk = parse_disk({"id": "fhd2", "size": "10737418240", "status": "READY"})

    assert disk.disk_id == "fhd2"
    assert not disk.name
    assert disk.labels == {}


def test_a_network_without_a_name_is_read_with_its_id() -> None:
    network = parse_network({"id": "enp2"})

    assert network.network_id == "enp2"
    assert not network.name


def test_a_subnet_without_a_name_is_read_with_its_id() -> None:
    document: JsonValue = {
        "id": "e2l2",
        "zone_id": "ru-central1-a",
        "network_id": "enp1",
        "v4_cidr_blocks": ["10.128.0.0/24"],
    }

    subnet = parse_subnet(document)

    assert subnet.subnet_id == "e2l2"
    assert not subnet.name


@pytest.mark.parametrize(
    "parse",
    [parse_instance, parse_address, parse_disk, parse_network, parse_subnet],
    ids=["instance", "address", "disk", "network", "subnet"],
)
@pytest.mark.parametrize(
    "identifier",
    [
        pytest.param(None, id="id missing"),
        pytest.param("", id="id empty"),
    ],
)
def test_a_resource_without_an_id_is_rejected_whatever_else_it_has(
    parse: Callable[[JsonValue], Parsed], identifier: str | None
) -> None:
    document: dict[str, JsonValue] = {
        "name": "yc-vpn",
        "zone_id": "ru-central1-a",
        "status": "RUNNING",
        "network_id": "enp1",
    }
    if identifier is not None:
        document["id"] = identifier

    with pytest.raises(YcOutputError, match="string id"):
        _ = parse(document)


def test_a_listing_with_one_address_without_an_id_is_rejected() -> None:
    listing: JsonValue = [
        {"id": INTERNAL_ADDRESS_ID, "type": "INTERNAL"},
        {"name": "yc-vpn", "type": "EXTERNAL"},
    ]

    with pytest.raises(YcOutputError, match="string id"):
        _ = parse_list(listing, parse_address, "addresses")
