"""The cloud operations this tool performs, as typed calls over the yc runner.

Every resource it creates is named ``yc-vpn`` (subnets ``yc-vpn-<zone>``)
and labelled ``managed-by=yc-vpn``; the label is what tells a resource of
this tool from someone else's resource of the same name.
"""

from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from pathlib import Path
from typing import Final

from mechane_yc_vpn import zones
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.resources import (
    Address,
    Disk,
    Instance,
    Network,
    Quota,
    Subnet,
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
from mechane_yc_vpn.yc import CHANGE_TIMEOUT, READ_TIMEOUT, Yc, YcError

NAME: Final = "yc-vpn"
LABEL_KEY: Final = "managed-by"
LABEL_VALUE: Final = "yc-vpn"
NETWORK_NAME: Final = "default"
PLATFORM: Final = "standard-v3"
DISK_TYPE: Final = "network-hdd"
IMAGE_FAMILY: Final = "ubuntu-2604-lts"
IMAGE_FOLDER: Final = "standard-images"
QUOTA_SERVICES: Final = ("compute", "vpc")

_LABELS: Final = f"{LABEL_KEY}={LABEL_VALUE}"


def is_managed(labels: Mapping[str, str]) -> bool:
    return labels.get(LABEL_KEY) == LABEL_VALUE


def subnet_name(zone: str) -> str:
    return f"{NAME}-{zone}"


class Cloud:
    def __init__(self, yc: Yc) -> None:
        self.__yc = yc

    def folder_id(self) -> str:
        msg = (
            "yc has no folder-id configured; run `yc init` or "
            "`yc config set folder-id <folder id>`"
        )
        try:
            output = self.__yc.run(["config", "get", "folder-id"], timeout=READ_TIMEOUT)
        except YcError as err:
            raise YcVpnError(msg) from err
        folder_id = output.strip()
        if not folder_id:
            raise YcVpnError(msg)
        return folder_id

    def cloud_id(self, folder_id: str) -> str:
        folder = self.__yc.run_json(
            ["resource-manager", "folder", "get", folder_id], timeout=READ_TIMEOUT
        )
        return parse_folder_cloud_id(folder)

    def quotas(self, cloud_id: str) -> dict[str, Quota]:
        limits: dict[str, Quota] = {}
        for service in QUOTA_SERVICES:
            document = self.__yc.run_json(
                [
                    "quota-manager",
                    "quota-limit",
                    "list",
                    "--service",
                    service,
                    "--resource-type",
                    "resource-manager.cloud",
                    "--resource-id",
                    cloud_id,
                ],
                timeout=READ_TIMEOUT,
            )
            limits |= parse_quota_limits(document)
        return limits

    def zones(self) -> tuple[Zone, ...]:
        listed = self.__yc.run_json(["compute", "zone", "list"], timeout=READ_TIMEOUT)
        return parse_list(listed, parse_zone, "zones")

    def instance(self) -> Instance | None:
        listed = self.__yc.run_json(
            ["compute", "instance", "list"], timeout=READ_TIMEOUT
        )
        instances = parse_list(listed, parse_instance, "instances")
        return next((item for item in instances if item.name == NAME), None)

    def address(self) -> Address | None:
        listed = self.__yc.run_json(["vpc", "address", "list"], timeout=READ_TIMEOUT)
        addresses = parse_list(listed, parse_address, "addresses")
        return next((item for item in addresses if item.name == NAME), None)

    def disk(self) -> Disk | None:
        listed = self.__yc.run_json(["compute", "disk", "list"], timeout=READ_TIMEOUT)
        disks = parse_list(listed, parse_disk, "disks")
        return next((item for item in disks if item.name == NAME), None)

    def network(self, name: str) -> Network | None:
        listed = self.__yc.run_json(["vpc", "network", "list"], timeout=READ_TIMEOUT)
        networks = parse_list(listed, parse_network, "networks")
        return next((item for item in networks if item.name == name), None)

    def subnets(self, network_id: str) -> tuple[Subnet, ...]:
        listed = self.__yc.run_json(["vpc", "subnet", "list"], timeout=READ_TIMEOUT)
        subnets = parse_list(listed, parse_subnet, "subnets")
        return tuple(item for item in subnets if item.network_id == network_id)

    def create_subnet(self, zone: str, network_id: str, cidr: IPv4Network) -> Subnet:
        created = self.__yc.run_json(
            [
                "vpc",
                "subnet",
                "create",
                "--name",
                subnet_name(zone),
                "--zone",
                zone,
                "--network-id",
                network_id,
                "--range",
                str(cidr),
                "--labels",
                _LABELS,
            ],
            timeout=CHANGE_TIMEOUT,
        )
        return parse_subnet(created)

    def create_address(self, zone: str) -> Address:
        created = self.__yc.run_json(
            [
                "vpc",
                "address",
                "create",
                "--name",
                NAME,
                "--external-ipv4",
                f"zone={zone}",
                "--labels",
                _LABELS,
            ],
            timeout=CHANGE_TIMEOUT,
        )
        return parse_address(created)

    def create_instance(
        self, zone: str, subnet_id: str, ip: str, user_data: Path
    ) -> Instance:
        boot_disk = ",".join(
            (
                f"name={NAME}",
                f"type={DISK_TYPE}",
                f"size={zones.BOOT_DISK_GIB}",
                f"image-folder-id={IMAGE_FOLDER}",
                f"image-family={IMAGE_FAMILY}",
                "auto-delete=true",
            )
        )
        created = self.__yc.run_json(
            [
                "compute",
                "instance",
                "create",
                "--name",
                NAME,
                "--hostname",
                NAME,
                "--zone",
                zone,
                "--platform",
                PLATFORM,
                "--cores",
                str(zones.INSTANCE_CORES),
                "--core-fraction",
                str(zones.INSTANCE_CORE_FRACTION),
                "--memory",
                str(zones.INSTANCE_MEMORY_GIB),
                "--preemptible",
                "--create-boot-disk",
                boot_disk,
                "--network-interface",
                f"subnet-id={subnet_id},nat-ip-version=ipv4,nat-address={ip}",
                "--metadata-from-file",
                f"user-data={user_data}",
                "--labels",
                _LABELS,
            ],
            timeout=CHANGE_TIMEOUT,
        )
        return parse_instance(created)

    def label_disk(self, disk_id: str) -> None:
        self.__change(
            ["compute", "disk", "add-labels", "--id", disk_id, "--labels", _LABELS]
        )

    def start_instance(self, instance_id: str) -> None:
        self.__change(["compute", "instance", "start", "--id", instance_id])

    def stop_instance(self, instance_id: str) -> None:
        self.__change(["compute", "instance", "stop", "--id", instance_id])

    def delete_instance(self, instance_id: str) -> None:
        self.__change(["compute", "instance", "delete", "--id", instance_id])

    def delete_disk(self, disk_id: str) -> None:
        self.__change(["compute", "disk", "delete", "--id", disk_id])

    def delete_address(self, address_id: str) -> None:
        self.__change(["vpc", "address", "delete", "--id", address_id])

    def delete_subnet(self, subnet_id: str) -> None:
        self.__change(["vpc", "subnet", "delete", "--id", subnet_id])

    def serial_output(self, instance_id: str) -> str:
        return self.__yc.run(
            ["compute", "instance", "get-serial-port-output", "--id", instance_id],
            timeout=READ_TIMEOUT,
        )

    def __change(self, args: Sequence[str]) -> None:
        _ = self.__yc.run(args, timeout=CHANGE_TIMEOUT)
