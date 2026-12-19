"""Typed records for the cloud resources this tool reads, parsed from yc JSON.

yc prints protobuf messages as JSON, so each object is parsed through the
protobuf JSON mapping as the message of ``mechane.yc_vpn.yc.v1`` that mirrors
it, and turned into a record here. A field left at its default value (an empty
label map, a zero usage) may be missing from the JSON, and reads as that
default. A list command prints a bare JSON array, which no message can stand
for, so ``parse_list`` splits it and parses each item.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Network

from google.protobuf.json_format import ParseError
from google.protobuf.message import Message

from mechane.yc_vpn.yc.v1 import resources_pb2
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import parse_object
from mechane_yc_vpn.yc import JsonValue


class YcOutputError(YcVpnError):
    pass


@dataclass(frozen=True)
class Zone:
    zone_id: str
    status: str


@dataclass(frozen=True)
class Instance:
    instance_id: str
    name: str
    zone_id: str
    status: str
    labels: Mapping[str, str] = field(default_factory=dict)
    nat_address: str | None = None


@dataclass(frozen=True)
class Address:
    address_id: str
    name: str
    ip: str | None
    zone_id: str | None
    labels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Disk:
    disk_id: str
    name: str
    labels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Network:
    network_id: str
    name: str


@dataclass(frozen=True)
class Subnet:
    subnet_id: str
    name: str
    zone_id: str
    network_id: str
    ranges: tuple[IPv4Network, ...]


@dataclass(frozen=True)
class Quota:
    limit: int
    usage: int


def parse_list[T](
    value: JsonValue, parse_item: Callable[[JsonValue], T], what: str
) -> tuple[T, ...]:
    match value:
        case None:
            return ()
        case [*items]:
            return tuple(parse_item(item) for item in items)
        case _:
            msg = f"yc printed {what} in an unexpected shape: expected a list"
            raise YcOutputError(msg)


def _parse[M: Message](value: JsonValue, message: M, what: str) -> M:
    try:
        return parse_object(value, message)
    except ParseError as err:
        name = message.DESCRIPTOR.name
        msg = f"yc printed {what} that the {name} schema rejects: {err}"
        raise YcOutputError(msg) from err


def parse_zone(value: JsonValue) -> Zone:
    zone = _parse(value, resources_pb2.Zone(), "a zone")
    if not (zone.id and zone.status):
        msg = "yc printed a zone without a string id and status"
        raise YcOutputError(msg)
    return Zone(zone_id=zone.id, status=zone.status)


def parse_instance(value: JsonValue) -> Instance:
    instance = _parse(value, resources_pb2.Instance(), "an instance")
    if not (instance.id and instance.name and instance.zone_id and instance.status):
        msg = "yc printed an instance without a string id, name, zone and status"
        raise YcOutputError(msg)
    return Instance(
        instance_id=instance.id,
        name=instance.name,
        zone_id=instance.zone_id,
        status=instance.status,
        labels=dict(instance.labels),
        nat_address=_first_nat_address(instance),
    )


def _first_nat_address(instance: resources_pb2.Instance) -> str | None:
    if not instance.network_interfaces:
        return None
    first = instance.network_interfaces[0]
    return first.primary_v4_address.one_to_one_nat.address or None


def parse_address(value: JsonValue) -> Address:
    address = _parse(value, resources_pb2.Address(), "an address")
    if not (address.id and address.name):
        msg = "yc printed an address without a string id and name"
        raise YcOutputError(msg)
    external = address.external_ipv4_address
    return Address(
        address_id=address.id,
        name=address.name,
        ip=external.address or None,
        zone_id=external.zone_id or None,
        labels=dict(address.labels),
    )


def parse_disk(value: JsonValue) -> Disk:
    disk = _parse(value, resources_pb2.Disk(), "a disk")
    if not (disk.id and disk.name):
        msg = "yc printed a disk without a string id and name"
        raise YcOutputError(msg)
    return Disk(disk_id=disk.id, name=disk.name, labels=dict(disk.labels))


def parse_network(value: JsonValue) -> Network:
    network = _parse(value, resources_pb2.Network(), "a network")
    if not (network.id and network.name):
        msg = "yc printed a network without a string id and name"
        raise YcOutputError(msg)
    return Network(network_id=network.id, name=network.name)


def parse_subnet(value: JsonValue) -> Subnet:
    subnet = _parse(value, resources_pb2.Subnet(), "a subnet")
    if not (subnet.id and subnet.zone_id and subnet.network_id):
        msg = "yc printed a subnet without a string id, zone and network"
        raise YcOutputError(msg)
    return Subnet(
        subnet_id=subnet.id,
        name=subnet.name,
        zone_id=subnet.zone_id,
        network_id=subnet.network_id,
        ranges=tuple(_parse_range(cidr) for cidr in subnet.v4_cidr_blocks),
    )


def _parse_range(cidr: str) -> IPv4Network:
    try:
        return IPv4Network(cidr)
    except ValueError as err:
        msg = f"yc printed a subnet range that is not IPv4 CIDR: {cidr}"
        raise YcOutputError(msg) from err


def parse_folder_cloud_id(value: JsonValue) -> str:
    folder = _parse(value, resources_pb2.Folder(), "a folder")
    if not folder.cloud_id:
        msg = "yc printed a folder without a string cloud_id"
        raise YcOutputError(msg)
    return folder.cloud_id


def parse_quota_limits(value: JsonValue) -> dict[str, Quota]:
    response = _parse(value, resources_pb2.ListQuotaLimitsResponse(), "quota limits")
    return dict(_quota(limit) for limit in response.quota_limits)


def _quota(limit: resources_pb2.QuotaLimit) -> tuple[str, Quota]:
    if not limit.quota_id:
        msg = "yc printed a quota limit without a string quota_id"
        raise YcOutputError(msg)
    return limit.quota_id, Quota(limit=limit.limit, usage=limit.usage)
