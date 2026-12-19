"""Typed records for the cloud resources this tool reads, parsed from yc JSON.

yc prints protobuf messages as JSON: fields left at their default value (an
empty label map, a zero usage) may be missing, and 64-bit integers may arrive as
strings. The parsers accept both and reject any other shape with a message that
names the resource.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Network

from mechane_yc_vpn.errors import YcVpnError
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


def parse_zone(value: JsonValue) -> Zone:
    match value:
        case {"id": str(zone_id), "status": str(status)}:
            return Zone(zone_id=zone_id, status=status)
        case _:
            msg = "yc printed a zone without a string id and status"
            raise YcOutputError(msg)


def parse_instance(value: JsonValue) -> Instance:
    match value:
        case {
            "id": str(instance_id),
            "name": str(name),
            "zone_id": str(zone_id),
            "status": str(status),
            **rest,
        }:
            return Instance(
                instance_id=instance_id,
                name=name,
                zone_id=zone_id,
                status=status,
                labels=parse_labels(rest.get("labels")),
                nat_address=_first_nat_address(rest.get("network_interfaces")),
            )
        case _:
            msg = "yc printed an instance without a string id, name, zone and status"
            raise YcOutputError(msg)


def _first_nat_address(value: JsonValue) -> str | None:
    match value:
        case [first, *_]:
            return _interface_nat_address(first)
        case _:
            return None


def _interface_nat_address(value: JsonValue) -> str | None:
    match value:
        case {"primary_v4_address": primary}:
            return _one_to_one_nat_address(primary)
        case _:
            return None


def _one_to_one_nat_address(value: JsonValue) -> str | None:
    match value:
        case {"one_to_one_nat": nat}:
            return _address_field(nat)
        case _:
            return None


def _address_field(value: JsonValue) -> str | None:
    match value:
        case {"address": str(address)}:
            return address
        case _:
            return None


def parse_address(value: JsonValue) -> Address:
    match value:
        case {"id": str(address_id), "name": str(name), **rest}:
            external = rest.get("external_ipv4_address")
            return Address(
                address_id=address_id,
                name=name,
                ip=_address_field(external),
                zone_id=_zone_field(external),
                labels=parse_labels(rest.get("labels")),
            )
        case _:
            msg = "yc printed an address without a string id and name"
            raise YcOutputError(msg)


def _zone_field(value: JsonValue) -> str | None:
    match value:
        case {"zone_id": str(zone_id)}:
            return zone_id
        case _:
            return None


def parse_disk(value: JsonValue) -> Disk:
    match value:
        case {"id": str(disk_id), "name": str(name), **rest}:
            return Disk(
                disk_id=disk_id, name=name, labels=parse_labels(rest.get("labels"))
            )
        case _:
            msg = "yc printed a disk without a string id and name"
            raise YcOutputError(msg)


def parse_network(value: JsonValue) -> Network:
    match value:
        case {"id": str(network_id), "name": str(name)}:
            return Network(network_id=network_id, name=name)
        case _:
            msg = "yc printed a network without a string id and name"
            raise YcOutputError(msg)


def parse_subnet(value: JsonValue) -> Subnet:
    match value:
        case {
            "id": str(subnet_id),
            "zone_id": str(zone_id),
            "network_id": str(network_id),
            **rest,
        }:
            name = rest.get("name")
            return Subnet(
                subnet_id=subnet_id,
                name=name if isinstance(name, str) else "",
                zone_id=zone_id,
                network_id=network_id,
                ranges=parse_list(rest.get("v4_cidr_blocks"), _parse_range, "ranges"),
            )
        case _:
            msg = "yc printed a subnet without a string id, zone and network"
            raise YcOutputError(msg)


def _parse_range(value: JsonValue) -> IPv4Network:
    match value:
        case str(cidr):
            try:
                return IPv4Network(cidr)
            except ValueError as err:
                msg = f"yc printed a subnet range that is not IPv4 CIDR: {cidr}"
                raise YcOutputError(msg) from err
        case _:
            msg = "yc printed a subnet range that is not a string"
            raise YcOutputError(msg)


def parse_labels(value: JsonValue) -> Mapping[str, str]:
    match value:
        case None:
            return {}
        case {**labels}:
            return {key: text for key, text in labels.items() if isinstance(text, str)}
        case _:
            msg = "yc printed labels that are not a map"
            raise YcOutputError(msg)


def parse_folder_cloud_id(value: JsonValue) -> str:
    match value:
        case {"cloud_id": str(cloud_id)}:
            return cloud_id
        case _:
            msg = "yc printed a folder without a string cloud_id"
            raise YcOutputError(msg)


def parse_quota_limits(value: JsonValue) -> dict[str, Quota]:
    match value:
        case {"quota_limits": limits}:
            return dict(parse_list(limits, _parse_quota_limit, "quota limits"))
        case {}:
            return {}
        case _:
            msg = "yc printed quota limits that are not a map"
            raise YcOutputError(msg)


def _parse_quota_limit(value: JsonValue) -> tuple[str, Quota]:
    match value:
        case {"quota_id": str(quota_id), **rest}:
            return quota_id, Quota(
                limit=_count(rest.get("limit"), quota_id),
                usage=_count(rest.get("usage"), quota_id),
            )
        case _:
            msg = "yc printed a quota limit without a string quota_id"
            raise YcOutputError(msg)


def _count(value: JsonValue, quota_id: str) -> int:
    match value:
        case None:
            return 0
        case bool():
            pass
        case int(number):
            return number
        case float(number) if number.is_integer():
            return int(number)
        case str(text) if text.isdigit():
            return int(text)
        case _:
            pass
    msg = f"yc printed a quota {quota_id} whose limit or usage is not a number"
    raise YcOutputError(msg)
