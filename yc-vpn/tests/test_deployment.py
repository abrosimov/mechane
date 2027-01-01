"""Bringing the VPN up, stopping it and tearing it down against a fake cloud.

``FakeYc`` stands in for the yc CLI: it keeps instances, disks, addresses and
subnets as state, answers the commands ``Cloud`` sends, records every call, and
raises an injected ``YcError`` where a test asks for one. Its clock is the
test's fake clock, so the boot reports it prints and the deployment's waiting
share one notion of time.
"""

import base64
import itertools
import json
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Literal, override

import pytest

from mechane_yc_vpn.cloud import Cloud
from mechane_yc_vpn.cloud_init import CLOCK_SKEW, UserDataError
from mechane_yc_vpn.config import Config, ConfigError, ConfigStore
from mechane_yc_vpn.deployment import (
    Deployment,
    Environment,
    ForeignResourceError,
    NoDeployment,
    ServerFailedError,
    StoreChoiceRequiredError,
    Timing,
    UpRequest,
    export_client_config,
    load_client_config,
    move_keys,
    resolve_store,
)
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import JsonValue
from mechane_yc_vpn.resources import Address, Disk, Network
from mechane_yc_vpn.settings import Settings, SettingsOverrides
from mechane_yc_vpn.stores import SecretStore, StoreChoice, StoreError
from mechane_yc_vpn.wireguard import derive_keys
from mechane_yc_vpn.yc import YcError, YcFailure
from mechane_yc_vpn.zones import DEFAULT_ZONES

A, D, E, B = DEFAULT_ZONES
START = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
BANNER = "[    0.000000] Linux version 6.8.0-60-generic (fake)\n"
FAILURE_REASON = "wg-quick@wg0 is failed: x"
MASTER = base64.b64encode(bytes(range(32))).decode()
KEYCHAIN = StoreChoice("keychain")
KEYRING = StoreChoice("keyring")
NETWORK_ID = "enp-default"
INSTANCE_IP = "203.0.113.10"
MUTATING_VERBS = frozenset({"create", "start", "stop", "delete", "add-labels"})
SERIAL_VERB = ("compute", "instance", "get-serial-port-output")

type Boot = Literal["ready", "failed", "banner only", "nothing"]


def managed() -> dict[str, str]:
    return {"managed-by": "yc-vpn"}


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.__start = start
        self.elapsed = 0.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.__start + timedelta(seconds=self.elapsed)

    def monotonic(self) -> float:
        return self.elapsed

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds


@dataclass
class FakeInstance:
    instance_id: str
    zone_id: str
    status: str
    labels: dict[str, str] = field(default_factory=managed)
    nat_address: str | None = INSTANCE_IP
    next_statuses: list[str] = field(default_factory=list)
    name: str | None = "yc-vpn"

    def document(self) -> JsonValue:
        address: dict[str, JsonValue] = {"address": "10.128.0.5"}
        if self.nat_address is not None:
            address["one_to_one_nat"] = {"address": self.nat_address}
        document: dict[str, JsonValue] = {
            "id": self.instance_id,
            "zone_id": self.zone_id,
            "status": self.status,
            "labels": dict(self.labels),
            "network_interfaces": [{"primary_v4_address": address}],
        }
        if self.name is not None:
            document["name"] = self.name
        return document


@dataclass
class FakeAddress:
    address_id: str
    ip: str
    zone_id: str
    labels: dict[str, str] = field(default_factory=managed)

    def document(self) -> JsonValue:
        external: dict[str, JsonValue] = {"zone_id": self.zone_id}
        if self.ip:
            external["address"] = self.ip
        return {
            "id": self.address_id,
            "name": "yc-vpn",
            "external_ipv4_address": external,
            "labels": dict(self.labels),
        }


@dataclass
class FakeInternalAddress(FakeAddress):
    @override
    def document(self) -> JsonValue:
        return {
            "id": self.address_id,
            "created_at": "2026-12-19T18:34:57Z",
            "internal_ipv4_address": {"subnet_id": "e9b9eiufj2qdterlncee"},
            "used": True,
            "type": "INTERNAL",
            "ip_version": "IPV4",
        }


@dataclass
class FakeDisk:
    disk_id: str
    labels: dict[str, str] = field(default_factory=managed)
    name: str | None = "yc-vpn"

    def document(self) -> JsonValue:
        document: dict[str, JsonValue] = {
            "id": self.disk_id,
            "labels": dict(self.labels),
        }
        if self.name is not None:
            document["name"] = self.name
        return document


@dataclass
class FakeSubnet:
    subnet_id: str
    zone_id: str
    cidr: str
    name: str = ""
    unnamed: bool = False

    def document(self) -> JsonValue:
        document: dict[str, JsonValue] = {
            "id": self.subnet_id,
            "zone_id": self.zone_id,
            "network_id": NETWORK_ID,
            "v4_cidr_blocks": [self.cidr],
        }
        if not self.unnamed:
            document["name"] = self.name or f"default-{self.zone_id}"
        return document


@dataclass(frozen=True)
class Injected:
    prefix: tuple[str, ...]
    code: str
    message: str
    zone: str | None = None


def option(args: Sequence[str], name: str) -> str:
    return args[list(args).index(name) + 1]


def zone_of(args: Sequence[str]) -> str | None:
    if "--zone" in args:
        return option(args, "--zone")
    return next(
        (arg.removeprefix("zone=") for arg in args if arg.startswith("zone=")), None
    )


def key_values(text: str) -> dict[str, str]:
    return {
        key: value
        for key, _, value in (part.partition("=") for part in text.split(","))
    }


type TextHandler = Callable[[Sequence[str]], str]
type JsonHandler = Callable[[Sequence[str]], JsonValue]


class FakeYc:
    def __init__(self, clock: FakeClock, events: list[str]) -> None:
        self.__clock = clock
        self.__events = events
        self.__ids = itertools.count(1)
        self.calls: list[tuple[str, ...]] = []
        self.timeouts: list[float] = []
        self.failures: list[Injected] = []
        self.zones: dict[str, str] = dict.fromkeys(DEFAULT_ZONES, "UP")
        self.quotas: dict[str, tuple[int, int]] = {}
        self.instances: list[FakeInstance] = []
        self.addresses: list[FakeAddress] = []
        self.disks: list[FakeDisk] = []
        self.unnamed_networks: list[JsonValue] = []
        self.subnets: list[FakeSubnet] = [
            FakeSubnet(f"subnet-{zone}", zone, cidr)
            for zone, cidr in zip(
                DEFAULT_ZONES,
                ("10.128.0.0/24", "10.130.0.0/24", "10.131.0.0/24", "10.129.0.0/24"),
                strict=True,
            )
        ]
        self.serial: dict[str, str] = {}
        self.serial_polls: list[str] = []
        self.boot: Boot = "ready"
        self.auto_delete_disk = True
        self.user_data: list[str] = []
        self.user_data_modes: list[int] = []
        self.on_instance_create: Callable[[], None] | None = None
        self.__text: dict[tuple[str, ...], TextHandler] = {
            ("config", "get", "folder-id"): lambda _: "b1gfolder\n",
            ("compute", "instance", "get-serial-port-output"): self.__serial,
            ("compute", "instance", "start"): self.__start,
            ("compute", "instance", "stop"): self.__stop,
            ("compute", "instance", "delete"): self.__delete_instance,
            ("compute", "disk", "add-labels"): self.__label_disk,
            ("compute", "disk", "delete"): self.__delete_disk,
            ("vpc", "address", "delete"): self.__delete_address,
            ("vpc", "subnet", "delete"): self.__delete_subnet,
        }
        self.__json: dict[tuple[str, ...], JsonHandler] = {
            ("resource-manager", "folder", "get"): self.__folder,
            ("quota-manager", "quota-limit", "list"): self.__quota_limits,
            ("compute", "zone", "list"): self.__list_zones,
            ("compute", "instance", "list"): self.__list_instances,
            ("compute", "instance", "create"): self.__create_instance,
            ("compute", "disk", "list"): lambda _: [
                disk.document() for disk in self.disks
            ],
            ("vpc", "address", "list"): lambda _: [
                address.document() for address in self.addresses
            ],
            ("vpc", "address", "create"): self.__create_address,
            ("vpc", "network", "list"): lambda _: [
                *self.unnamed_networks,
                {"id": NETWORK_ID, "name": "default"},
            ],
            ("vpc", "subnet", "list"): lambda _: [
                subnet.document() for subnet in self.subnets
            ],
            ("vpc", "subnet", "create"): self.__create_subnet,
        }

    def run(self, args: Sequence[str], *, timeout: float) -> str:
        self.__enter(args, timeout)
        return self.__text[tuple(args[:3])](args)

    def run_json(self, args: Sequence[str], *, timeout: float) -> JsonValue:
        self.__enter(args, timeout)
        return self.__json[tuple(args[:3])](args)

    def mutations(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[2] in MUTATING_VERBS]

    def serial_polled(self) -> int:
        return sum(call[:3] == SERIAL_VERB for call in self.calls)

    def instance(self) -> FakeInstance:
        [instance] = self.instances
        return instance

    def __enter(self, args: Sequence[str], timeout: float) -> None:
        self.calls.append(tuple(args))
        self.timeouts.append(timeout)
        if args[2] in MUTATING_VERBS:
            self.__events.append(" ".join(args[:3]))
        for failure in self.failures:
            matches = tuple(args[: len(failure.prefix)]) == failure.prefix
            if matches and failure.zone in {None, zone_of(args)}:
                raise YcError(args, YcFailure(failure.code, failure.message))

    def __new_id(self, kind: str) -> str:
        return f"{kind}-{next(self.__ids)}"

    def __boot(self, instance: FakeInstance) -> None:
        epoch = int(self.__clock.now().timestamp())
        lines = {
            "ready": f"{BANNER}yc-vpn ready at {epoch}\n",
            "failed": f"{BANNER}yc-vpn failed at {epoch}: {FAILURE_REASON}\n",
            "banner only": BANNER,
            "nothing": "",
        }
        previous = self.serial.get(instance.instance_id, "")
        self.serial[instance.instance_id] = previous + lines[self.boot]

    def __by_id[T](
        self, items: list[T], args: Sequence[str], key: Callable[[T], str]
    ) -> T:
        wanted = option(args, "--id")
        return next(item for item in items if key(item) == wanted)

    def __serial(self, args: Sequence[str]) -> str:
        if self.serial_polls:
            scripted = self.serial_polls[0]
            if len(self.serial_polls) > 1:
                del self.serial_polls[0]
            return scripted
        return self.serial.get(option(args, "--id"), "")

    def __start(self, args: Sequence[str]) -> str:
        instance = self.__by_id(self.instances, args, lambda item: item.instance_id)
        instance.status = "RUNNING"
        self.__boot(instance)
        return ""

    def __stop(self, args: Sequence[str]) -> str:
        instance = self.__by_id(self.instances, args, lambda item: item.instance_id)
        instance.status = "STOPPED"
        return ""

    def __delete_instance(self, args: Sequence[str]) -> str:
        instance = self.__by_id(self.instances, args, lambda item: item.instance_id)
        self.instances.remove(instance)
        if self.auto_delete_disk:
            self.disks.clear()
        return ""

    def __label_disk(self, args: Sequence[str]) -> str:
        disk = self.__by_id(self.disks, args, lambda item: item.disk_id)
        disk.labels |= key_values(option(args, "--labels"))
        return ""

    def __delete_disk(self, args: Sequence[str]) -> str:
        self.disks.remove(self.__by_id(self.disks, args, lambda item: item.disk_id))
        return ""

    def __delete_address(self, args: Sequence[str]) -> str:
        self.addresses.remove(
            self.__by_id(self.addresses, args, lambda item: item.address_id)
        )
        return ""

    def __delete_subnet(self, args: Sequence[str]) -> str:
        self.subnets.remove(
            self.__by_id(self.subnets, args, lambda item: item.subnet_id)
        )
        return ""

    def __folder(self, args: Sequence[str]) -> JsonValue:
        return {"id": args[3], "cloud_id": "b1gcloud"}

    def __quota_limits(self, args: Sequence[str]) -> JsonValue:
        service = option(args, "--service")
        return {
            "quota_limits": [
                {"quota_id": quota_id, "limit": limit, "usage": usage}
                for quota_id, (limit, usage) in self.quotas.items()
                if quota_id.startswith(f"{service}.")
            ]
        }

    def __list_zones(self, _: Sequence[str]) -> JsonValue:
        return [{"id": zone, "status": status} for zone, status in self.zones.items()]

    def __list_instances(self, _: Sequence[str]) -> JsonValue:
        for instance in self.instances:
            if instance.next_statuses:
                instance.status = instance.next_statuses.pop(0)
        return [instance.document() for instance in self.instances]

    def __create_instance(self, args: Sequence[str]) -> JsonValue:
        user_data = Path(
            option(args, "--metadata-from-file").removeprefix("user-data=")
        )
        self.user_data.append(user_data.read_text(encoding="utf-8"))
        self.user_data_modes.append(stat.S_IMODE(user_data.stat().st_mode))
        if self.on_instance_create is not None:
            self.on_instance_create()
        interface = key_values(option(args, "--network-interface"))
        instance = FakeInstance(
            self.__new_id("instance"),
            option(args, "--zone"),
            "RUNNING",
            labels=key_values(option(args, "--labels")),
            nat_address=interface["nat-address"],
        )
        self.instances.append(instance)
        self.disks.append(FakeDisk(self.__new_id("disk"), labels={}))
        self.__boot(instance)
        return instance.document()

    def __create_address(self, args: Sequence[str]) -> JsonValue:
        number = next(self.__ids)
        zone = option(args, "--external-ipv4").removeprefix("zone=")
        address = FakeAddress(
            f"address-{number}",
            f"203.0.113.{number}",
            zone,
            labels=key_values(option(args, "--labels")),
        )
        self.addresses.append(address)
        return address.document()

    def __create_subnet(self, args: Sequence[str]) -> JsonValue:
        subnet = FakeSubnet(
            self.__new_id("subnet"),
            option(args, "--zone"),
            option(args, "--range"),
            name=option(args, "--name"),
        )
        self.subnets.append(subnet)
        return subnet.document()


class FakeStores:
    def __init__(self, events: list[str], settings_directory: Path) -> None:
        self.__events = events
        self.__settings_directory = settings_directory
        self.secrets: dict[StoreChoice, str] = {}
        self.saved: list[str] = []
        self.opened: list[StoreChoice] = []

    def open(self, choice: StoreChoice) -> SecretStore:
        self.opened.append(choice)
        return FakeSecretStore(self, choice)

    def delete(self, choice: StoreChoice) -> None:
        settings = "present" if self.__settings_directory.exists() else "gone"
        self.__events.append(f"store delete, settings {settings}")
        _ = self.secrets.pop(choice, None)


class FakeSecretStore:
    def __init__(self, stores: FakeStores, choice: StoreChoice) -> None:
        self.__stores = stores
        self.__choice = choice

    def load(self) -> str | None:
        return self.__stores.secrets.get(self.__choice)

    def save(self, secret: str) -> None:
        self.__stores.saved.append(secret)
        self.__stores.secrets[self.__choice] = secret

    def delete(self) -> None:
        self.__stores.delete(self.__choice)


@dataclass
class World:
    clock: FakeClock
    yc: FakeYc
    stores: FakeStores
    configs: ConfigStore
    events: list[str]
    said: list[str]
    deployment: Deployment


@pytest.fixture
def world(tmp_path: Path) -> World:
    events: list[str] = []
    said: list[str] = []
    clock = FakeClock(START)
    yc = FakeYc(clock, events)
    configs = ConfigStore(tmp_path / "config" / "yc-vpn")
    stores = FakeStores(events, configs.directory)
    timing = Timing(now=clock.now, monotonic=clock.monotonic, sleep=clock.sleep)
    environment = Environment(
        cloud=Cloud(yc),
        configs=configs,
        open_store=stores.open,
        say=said.append,
        timing=timing,
    )
    return World(clock, yc, stores, configs, events, said, Deployment(environment))


def deploy_existing(
    world: World, status: str, *, settings: Settings | None = None
) -> FakeInstance:
    world.configs.save(
        Config(KEYCHAIN, settings or Settings(), endpoint_ip=INSTANCE_IP)
    )
    world.stores.secrets[KEYCHAIN] = MASTER
    instance = FakeInstance("instance-old", A, status)
    world.yc.instances.append(instance)
    world.yc.disks.append(FakeDisk("disk-old"))
    world.yc.addresses.append(FakeAddress("address-old", INSTANCE_IP, A))
    return instance


def ready_line(at: datetime) -> str:
    return f"yc-vpn ready at {int(at.timestamp())}\n"


def user_data_document(user_data: str) -> Mapping[str, JsonValue]:
    document: JsonValue = json.loads(user_data.removeprefix("#cloud-config\n"))
    match document:
        case {**fields}:
            return fields
        case _:
            pytest.fail("the user data is not a JSON object")


def json_object(value: JsonValue) -> Mapping[str, JsonValue]:
    match value:
        case {**fields}:
            return fields
        case _:
            pytest.fail(f"expected a JSON object, got {value!r}")


def json_array(value: JsonValue) -> Sequence[JsonValue]:
    match value:
        case [*elements]:
            return elements
        case _:
            pytest.fail(f"expected a JSON array, got {value!r}")


def json_string(value: JsonValue) -> str:
    match value:
        case str(content):
            return content
        case _:
            pytest.fail(f"expected a JSON string, got {value!r}")


def written_file(user_data: str, path: str) -> str:
    for entry in json_array(user_data_document(user_data)["write_files"]):
        fields = json_object(entry)
        if json_string(fields["path"]) == path:
            assert fields["encoding"] == "b64"
            return base64.b64decode(
                json_string(fields["content"]), validate=True
            ).decode()
    pytest.fail(f"the user data writes no file {path}")


def finished_line(at: datetime) -> str:
    return (
        f"[   40.649749] cloud-init[677]: Cloud-init v. 26.2-0ubuntu1~26.04.2 "
        f"finished at {format_datetime(at)}. Datasource DataSourceEc2.  "
        "Up 40.64 seconds\n"
    )


def failed_line(at: datetime) -> str:
    return f"yc-vpn failed at {int(at.timestamp())}: {FAILURE_REASON}\n"


def test_resolve_store_takes_the_requested_store_when_none_is_remembered() -> None:
    assert resolve_store(None, KEYCHAIN) == KEYCHAIN


def test_resolve_store_takes_the_remembered_store_when_none_is_requested() -> None:
    assert resolve_store(KEYRING, None) == KEYRING


def test_resolve_store_refuses_to_move_the_keys_to_another_openbao_path() -> None:
    remembered = StoreChoice("openbao", openbao_path="yc-vpn")
    requested = StoreChoice("openbao", openbao_path="other")

    with pytest.raises(YcVpnError) as caught:
        _ = resolve_store(remembered, requested)

    assert str(caught.value) == (
        "the keys of this deployment are kept in OpenBao KV v2 at secret/yc-vpn, "
        "not in OpenBao KV v2 at secret/other; move them there with "
        "`yc-vpn move-keys --store openbao --openbao-mount secret "
        "--openbao-path other`, or run `yc-vpn up` without --store"
    )


def test_resolve_store_points_at_the_flags_of_another_openbao_mount() -> None:
    remembered = StoreChoice("openbao")
    requested = StoreChoice("openbao", openbao_mount="kv")

    with pytest.raises(YcVpnError, match="--openbao-mount kv --openbao-path yc-vpn"):
        _ = resolve_store(remembered, requested)


@pytest.mark.parametrize(
    ("remembered", "requested"),
    [
        (
            StoreChoice("openbao", openbao_mount="secret"),
            StoreChoice("openbao", "secret/"),
        ),
        (StoreChoice("openbao", openbao_path="yc-vpn/"), StoreChoice("openbao")),
        (StoreChoice("openbao", "/secret"), StoreChoice("openbao", "secret")),
    ],
    ids=["trailing slash on the mount", "trailing slash on the path", "leading slash"],
)
def test_resolve_store_treats_slash_variants_of_one_openbao_path_as_one_store(
    remembered: StoreChoice, requested: StoreChoice
) -> None:
    assert resolve_store(remembered, requested) is remembered


def test_resolve_store_names_the_flags_of_a_store_without_options() -> None:
    with pytest.raises(YcVpnError, match="`yc-vpn move-keys --store keyring`, or run"):
        _ = resolve_store(KEYCHAIN, KEYRING)


def test_resolve_store_without_any_choice_asks_for_the_flag() -> None:
    with pytest.raises(StoreChoiceRequiredError, match="--store"):
        _ = resolve_store(None, None)


def test_up_on_a_running_server_with_a_fresh_report_only_waits(world: World) -> None:
    instance = deploy_existing(world, "RUNNING")
    world.yc.serial[instance.instance_id] = BANNER + ready_line(START)

    result = world.deployment.up(UpRequest())

    assert world.yc.mutations() == []
    assert (result.zone, result.endpoint) == (A, f"{INSTANCE_IP}:43517")


def test_up_on_a_running_server_without_a_report_times_out(world: World) -> None:
    instance = deploy_existing(world, "RUNNING")
    world.yc.serial[instance.instance_id] = BANNER

    with pytest.raises(YcVpnError, match="get-serial-port-output") as caught:
        _ = world.deployment.up(UpRequest())

    assert type(caught.value) is YcVpnError
    assert world.clock.monotonic() >= 600
    assert world.yc.mutations() == []


def test_up_on_a_stopped_server_starts_it_and_waits_for_the_new_boot(
    world: World,
) -> None:
    instance = deploy_existing(world, "STOPPED")
    world.yc.serial[instance.instance_id] = BANNER + ready_line(
        START - timedelta(hours=1)
    )

    _ = world.deployment.up(UpRequest())

    assert world.yc.mutations() == [
        ("compute", "instance", "start", "--id", instance.instance_id)
    ]


def test_up_after_a_start_ignores_a_report_older_than_the_start(
    world: World,
) -> None:
    instance = deploy_existing(world, "STOPPED")
    world.yc.serial[instance.instance_id] = BANNER + ready_line(
        START - timedelta(hours=1)
    )
    world.yc.boot = "nothing"

    with pytest.raises(YcVpnError, match="did not report"):
        _ = world.deployment.up(UpRequest())

    assert world.yc.mutations() == [
        ("compute", "instance", "start", "--id", instance.instance_id)
    ]


def test_up_on_a_stopping_server_waits_for_stopped_then_starts(world: World) -> None:
    instance = deploy_existing(world, "STOPPING")
    instance.next_statuses = ["STOPPING", "STOPPING", "STOPPED"]

    _ = world.deployment.up(UpRequest())

    lists_and_starts = [
        call[2] for call in world.yc.calls if call[2] in {"list", "start"}
    ]
    assert lists_and_starts[:4] == ["list", "list", "list", "start"]
    assert world.clock.sleeps == [5.0]


def test_up_on_a_server_in_error_suggests_destroy(world: World) -> None:
    _ = deploy_existing(world, "ERROR")

    with pytest.raises(YcVpnError, match="is ERROR; run `yc-vpn destroy`"):
        _ = world.deployment.up(UpRequest())

    assert world.yc.mutations() == []


def test_up_whose_server_reports_failure_raises_its_reason(world: World) -> None:
    _ = deploy_existing(world, "STOPPED")
    world.yc.boot = "failed"

    with pytest.raises(ServerFailedError, match=re.escape(FAILURE_REASON)):
        _ = world.deployment.up(UpRequest())


def test_up_stops_waiting_after_a_finished_boot_without_a_report_on_two_polls(
    world: World,
) -> None:
    world.yc.boot = "nothing"
    world.yc.serial_polls = [BANNER + finished_line(START + timedelta(seconds=40))]

    with pytest.raises(ServerFailedError, match="finished booting without reporting"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert world.yc.serial_polled() == 2
    assert world.clock.sleeps == [Timing().ready_poll]
    assert world.clock.monotonic() < Timing().ready_timeout


def test_up_does_not_stop_on_the_first_poll_that_shows_a_finished_boot(
    world: World,
) -> None:
    world.yc.boot = "nothing"
    finished = BANNER + finished_line(START + timedelta(seconds=40))
    world.yc.serial_polls = [BANNER, finished]

    with pytest.raises(ServerFailedError, match="finished booting without reporting"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert world.yc.serial_polled() == 3


def test_up_accepts_a_report_that_arrives_one_poll_after_the_finished_line(
    world: World,
) -> None:
    world.yc.boot = "nothing"
    finished = BANNER + finished_line(START + timedelta(seconds=40))
    world.yc.serial_polls = [
        finished,
        finished + ready_line(START + timedelta(seconds=41)),
    ]

    result = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert world.yc.serial_polled() == 2
    assert "WireGuard is up" in world.said
    assert result.endpoint.endswith(":43517")


@pytest.mark.parametrize(
    "polls",
    [
        pytest.param(["finished and failed"], id="one poll"),
        pytest.param(["finished", "finished and failed"], id="report one poll later"),
    ],
)
def test_a_failed_report_beats_a_finished_boot(world: World, polls: list[str]) -> None:
    at = START + timedelta(seconds=40)
    outputs = {
        "finished": BANNER + finished_line(at),
        "finished and failed": BANNER + finished_line(at) + failed_line(at),
    }
    world.yc.boot = "nothing"
    world.yc.serial_polls = [outputs[poll] for poll in polls]

    with pytest.raises(ServerFailedError) as caught:
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert f"the server booted but WireGuard is not up: {FAILURE_REASON}" in str(
        caught.value
    )
    assert "finished booting" not in str(caught.value)
    assert world.yc.serial_polled() == len(polls)


@pytest.mark.parametrize(
    "age",
    [timedelta(hours=1), CLOCK_SKEW + timedelta(seconds=1)],
    ids=["an hour", "beyond the skew"],
)
def test_a_wake_ignores_the_finished_line_of_the_previous_boot(
    world: World, age: timedelta
) -> None:
    instance = deploy_existing(world, "STOPPED")
    world.yc.serial[instance.instance_id] = BANNER + finished_line(START - age)
    world.yc.boot = "nothing"

    with pytest.raises(YcVpnError, match="did not report") as caught:
        _ = world.deployment.up(UpRequest())

    assert type(caught.value) is YcVpnError
    assert world.clock.monotonic() >= Timing().ready_timeout


def previous_boot_split_by_the_skew() -> str:
    return (
        BANNER
        + ready_line(START - CLOCK_SKEW - timedelta(seconds=2))
        + finished_line(START - CLOCK_SKEW + timedelta(seconds=2))
    )


def test_a_wake_whose_previous_boot_reported_just_outside_the_skew_does_not_fail_it(
    world: World,
) -> None:
    instance = deploy_existing(world, "STOPPED")
    world.yc.serial[instance.instance_id] = previous_boot_split_by_the_skew()
    world.yc.boot = "nothing"

    with pytest.raises(YcVpnError, match="did not report") as caught:
        _ = world.deployment.up(UpRequest())

    assert type(caught.value) is YcVpnError
    assert world.clock.monotonic() >= Timing().ready_timeout


def test_a_wake_waits_through_the_previous_boot_for_the_report_of_the_new_one(
    world: World,
) -> None:
    _ = deploy_existing(world, "STOPPED")
    previous = previous_boot_split_by_the_skew()
    world.yc.boot = "nothing"
    world.yc.serial_polls = [
        previous,
        previous,
        previous,
        previous + BANNER + ready_line(START + timedelta(seconds=30)),
    ]

    result = world.deployment.up(UpRequest())

    assert "WireGuard is up" in world.said
    assert world.yc.serial_polled() == 4
    assert result.endpoint.endswith(":43517")


def test_a_wake_whose_new_boot_finishes_without_a_report_fails_early(
    world: World,
) -> None:
    _ = deploy_existing(world, "STOPPED")
    world.yc.boot = "nothing"
    world.yc.serial_polls = [BANNER + finished_line(START + timedelta(seconds=30))]

    with pytest.raises(ServerFailedError, match="finished booting without reporting"):
        _ = world.deployment.up(UpRequest())

    assert world.yc.serial_polled() == 2


def test_up_without_a_deployment_stores_one_new_key_and_remembers_it(
    world: World,
) -> None:
    remembered_at_creation: list[Config | None] = []
    world.yc.on_instance_create = lambda: remembered_at_creation.append(
        world.configs.load()
    )

    result = world.deployment.up(UpRequest(store=KEYRING))

    [master_key] = world.stores.saved
    [address] = world.yc.addresses
    assert len(base64.b64decode(master_key, validate=True)) == 32
    assert world.stores.secrets == {KEYRING: master_key}
    assert remembered_at_creation == [Config(KEYRING, Settings())]
    assert world.configs.load() == Config(KEYRING, Settings(), endpoint_ip=address.ip)
    assert result.endpoint == f"{address.ip}:43517"


def test_user_data_carries_the_server_key_derived_from_the_stored_key(
    world: World,
) -> None:
    _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    [master_key] = world.stores.saved
    [user_data] = world.yc.user_data
    server_key = derive_keys(master_key, 3).server_private_key
    assert f"PrivateKey = {server_key}\n" in written_file(
        user_data, "/etc/wireguard/wg0.conf"
    )


def test_up_reuses_the_key_of_a_remembered_deployment(world: World) -> None:
    world.configs.save(Config(KEYRING, Settings(clients=2)))
    world.stores.secrets[KEYRING] = MASTER

    _ = world.deployment.up(UpRequest())

    [user_data] = world.yc.user_data
    assert world.stores.saved == []
    server_key = derive_keys(MASTER, 2).server_private_key
    assert f"PrivateKey = {server_key}\n" in written_file(
        user_data, "/etc/wireguard/wg0.conf"
    )


def test_up_with_an_instance_but_no_settings_suggests_destroy(world: World) -> None:
    world.yc.instances.append(FakeInstance("instance-old", A, "RUNNING"))

    with pytest.raises(YcVpnError, match="run `yc-vpn destroy`"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert world.yc.mutations() == []


def test_up_with_an_instance_but_no_key_suggests_destroy(world: World) -> None:
    _ = deploy_existing(world, "RUNNING")
    world.stores.secrets.clear()

    with pytest.raises(
        YcVpnError, match="holds no yc-vpn master key; run `yc-vpn destroy`"
    ):
        _ = world.deployment.up(UpRequest())

    assert world.yc.mutations() == []


def test_up_with_another_store_than_remembered_calls_no_cloud(world: World) -> None:
    world.configs.save(Config(KEYCHAIN, Settings()))

    with pytest.raises(
        YcVpnError,
        match=re.escape("move them there with `yc-vpn move-keys --store keyring`"),
    ):
        _ = world.deployment.up(UpRequest(store=KEYRING))

    assert world.yc.calls == []
    assert world.stores.opened == []


def test_up_with_other_settings_than_deployed_lists_the_conflicts(
    world: World,
) -> None:
    _ = deploy_existing(world, "RUNNING")
    request = UpRequest(overrides=SettingsOverrides(idle_timeout_seconds=2700))

    with pytest.raises(
        YcVpnError, match=re.escape("idle timeout: deployed 2h, requested 45m")
    ):
        _ = world.deployment.up(request)

    assert world.yc.mutations() == []


@pytest.mark.parametrize(
    ("auto_delete_disk", "expected"),
    [
        pytest.param(
            True,
            [
                "compute instance delete",
                "vpc address delete",
                "store delete, settings present",
            ],
            id="disk deleted with the instance",
        ),
        pytest.param(
            False,
            [
                "compute instance delete",
                "compute disk delete",
                "vpc address delete",
                "store delete, settings present",
            ],
            id="disk left behind",
        ),
    ],
)
def test_destroy_deletes_cloud_resources_then_the_key_then_the_settings(
    world: World, *, auto_delete_disk: bool, expected: list[str]
) -> None:
    _ = deploy_existing(world, "RUNNING")
    world.yc.auto_delete_disk = auto_delete_disk

    world.deployment.destroy(world.deployment.destroy_plan())

    assert world.events == expected
    assert (world.yc.instances, world.yc.disks, world.yc.addresses) == ([], [], [])
    assert world.stores.secrets == {}
    assert not world.configs.directory.exists()


def test_destroy_with_unreadable_settings_keeps_the_key_and_deletes_the_rest(
    world: World,
) -> None:
    _ = deploy_existing(world, "RUNNING")
    _ = world.configs.path.write_text("{not json", encoding="utf-8")

    plan = world.deployment.destroy_plan()
    world.deployment.destroy(plan)

    assert plan.config is None
    assert any(line.endswith("stays in place") for line in world.said)
    assert world.events == ["compute instance delete", "vpc address delete"]
    assert world.stores.secrets == {KEYCHAIN: MASTER}
    assert not world.configs.directory.exists()


def test_load_client_config_without_settings_says_to_run_up(world: World) -> None:
    with pytest.raises(YcVpnError, match="no deployment is configured"):
        _ = load_client_config(world.configs, world.stores.open, 1)


def test_load_client_config_without_an_endpoint_says_to_run_up(world: World) -> None:
    world.configs.save(Config(KEYCHAIN, Settings()))
    world.stores.secrets[KEYCHAIN] = MASTER

    with pytest.raises(YcVpnError, match="not known yet; run `yc-vpn up`"):
        _ = load_client_config(world.configs, world.stores.open, 1)


@pytest.mark.parametrize("number", [0, 4])
def test_load_client_config_outside_the_clients_raises(
    world: World, number: int
) -> None:
    world.configs.save(Config(KEYCHAIN, Settings(), endpoint_ip=INSTANCE_IP))
    world.stores.secrets[KEYCHAIN] = MASTER

    with pytest.raises(YcVpnError, match=f"client {number} is outside 1-3"):
        _ = load_client_config(world.configs, world.stores.open, number)


def test_load_client_config_builds_the_config_without_the_cloud(world: World) -> None:
    world.configs.save(Config(KEYCHAIN, Settings(), endpoint_ip=INSTANCE_IP))
    world.stores.secrets[KEYCHAIN] = MASTER

    lines = load_client_config(world.configs, world.stores.open, 2).splitlines()

    assert f"PrivateKey = {derive_keys(MASTER, 3).client_private_keys[1]}" in lines
    assert f"Endpoint = {INSTANCE_IP}:43517" in lines
    assert "DNS = 77.88.8.8" in lines
    assert world.yc.calls == []


class RecordingConnect:
    def __init__(self, cloud: Cloud) -> None:
        self.__cloud = cloud
        self.calls = 0

    def __call__(self) -> Cloud:
        self.calls += 1
        return self.__cloud


def test_export_without_a_deployment_returns_no_deployment_and_never_connects(
    world: World,
) -> None:
    connect = RecordingConnect(Cloud(world.yc))

    exported = export_client_config(world.configs, world.stores.open, connect, 1)

    assert exported == NoDeployment(
        f"no deployment is configured in {world.configs.directory}"
    )
    assert connect.calls == 0
    assert world.yc.calls == []
    assert world.stores.opened == []


@pytest.mark.parametrize("number", [0, 4])
def test_export_outside_the_clients_raises_before_connecting(
    world: World, number: int
) -> None:
    world.configs.save(Config(KEYCHAIN, Settings(), endpoint_ip=INSTANCE_IP))
    world.stores.secrets[KEYCHAIN] = MASTER
    connect = RecordingConnect(Cloud(world.yc))

    with pytest.raises(YcVpnError, match=f"client {number} is outside 1-3"):
        _ = export_client_config(world.configs, world.stores.open, connect, number)

    assert connect.calls == 0
    assert world.stores.opened == []


def test_export_without_the_instance_returns_no_deployment_and_opens_no_store(
    world: World,
) -> None:
    world.configs.save(Config(KEYCHAIN, Settings(), endpoint_ip=INSTANCE_IP))
    world.stores.secrets[KEYCHAIN] = MASTER
    world.yc.instances.append(FakeInstance("other", A, "RUNNING", name="web"))
    connect = RecordingConnect(Cloud(world.yc))

    exported = export_client_config(world.configs, world.stores.open, connect, 1)

    assert exported == NoDeployment("no instance named yc-vpn exists in the cloud")
    assert connect.calls == 1
    assert world.stores.opened == []


def test_export_of_an_unlabelled_instance_raises_and_opens_no_store(
    world: World,
) -> None:
    world.configs.save(Config(KEYCHAIN, Settings(), endpoint_ip=INSTANCE_IP))
    world.stores.secrets[KEYCHAIN] = MASTER
    world.yc.instances.append(FakeInstance("instance-old", A, "RUNNING", labels={}))

    with pytest.raises(ForeignResourceError) as caught:
        _ = export_client_config(
            world.configs, world.stores.open, RecordingConnect(Cloud(world.yc)), 1
        )

    assert str(caught.value) == foreign_message("instance")
    assert world.stores.opened == []


@pytest.mark.parametrize("status", ["RUNNING", "STOPPED"])
def test_export_returns_the_stored_client_config_and_only_reads_the_cloud(
    world: World, status: str
) -> None:
    _ = deploy_existing(world, status)

    exported = export_client_config(
        world.configs, world.stores.open, RecordingConnect(Cloud(world.yc)), 2
    )

    assert exported == load_client_config(world.configs, world.stores.open, 2)
    assert world.yc.mutations() == []


def test_a_refused_zone_is_cleaned_up_and_the_next_zone_tried(world: World) -> None:
    world.yc.subnets = [item for item in world.yc.subnets if item.zone_id != A]
    world.yc.failures.append(
        Injected(
            ("compute", "instance", "create"),
            "ResourceExhausted",
            "The limit on cores is exceeded",
            zone=A,
        )
    )

    result = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert result.zone == D
    assert world.events == [
        "vpc subnet create",
        "vpc address create",
        "compute instance create",
        "vpc address delete",
        "vpc subnet delete",
        "vpc address create",
        "compute instance create",
        "compute disk add-labels",
    ]
    assert f"{A}: refused: The limit on cores is exceeded" in world.said
    assert [address.zone_id for address in world.yc.addresses] == [D]
    assert A not in {subnet.zone_id for subnet in world.yc.subnets}


def test_all_zones_refused_lists_each_with_its_reason(world: World) -> None:
    world.yc.failures += [
        Injected(
            ("compute", "instance", "create"),
            "FailedPrecondition",
            f"no capacity in {zone}",
            zone=zone,
        )
        for zone in DEFAULT_ZONES
    ]

    with pytest.raises(YcVpnError, match="no zone could host yc-vpn") as caught:
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    for zone in DEFAULT_ZONES:
        assert f"\n  {zone}: no capacity in {zone}\n" in str(caught.value)
    assert (world.yc.instances, world.yc.addresses) == ([], [])


def test_a_refusal_that_is_not_about_the_zone_cleans_up_and_aborts(
    world: World,
) -> None:
    world.yc.failures.append(
        Injected(
            ("compute", "instance", "create"),
            "PermissionDenied",
            "Permission denied",
            zone=A,
        )
    )

    with pytest.raises(YcError) as caught:
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    creates = [
        call for call in world.yc.calls if call[:3] == ("compute", "instance", "create")
    ]
    assert caught.value.code == "PermissionDenied"
    assert [zone_of(call) for call in creates] == [A]
    assert world.yc.addresses == []


def test_a_zone_without_a_subnet_gets_a_free_slash_24(world: World) -> None:
    world.yc.subnets = [
        FakeSubnet("subnet-d", D, "10.128.0.0/24"),
        FakeSubnet("subnet-b", B, "10.129.0.0/24"),
    ]

    _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    [create] = [
        call for call in world.yc.calls if call[:3] == ("vpc", "subnet", "create")
    ]
    assert option(create, "--name") == "yc-vpn-ru-central1-a"
    assert option(create, "--zone") == A
    assert option(create, "--network-id") == NETWORK_ID
    assert option(create, "--range") == "10.128.1.0/24"
    assert option(create, "--labels") == "managed-by=yc-vpn"


def test_failing_quota_lookup_tries_every_zone(world: World) -> None:
    world.yc.quotas = {"vpc.externalStaticAddresses.count": (1, 1)}
    world.yc.failures.append(
        Injected(("quota-manager",), "PermissionDenied", "Permission denied")
    )

    result = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert result.zone == A
    assert any(
        line.startswith("quotas unavailable (") and line.endswith("trying every zone")
        for line in world.said
    )


def test_labelled_leftovers_are_deleted_before_creation(world: World) -> None:
    world.yc.addresses.append(FakeAddress("address-left", "198.51.100.9", B))
    world.yc.disks.append(FakeDisk("disk-left"))

    _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert world.yc.mutations()[:3] == [
        ("vpc", "address", "delete", "--id", "address-left"),
        ("compute", "disk", "delete", "--id", "disk-left"),
        (
            "vpc",
            "address",
            "create",
            "--name",
            "yc-vpn",
            "--external-ipv4",
            f"zone={A}",
            "--labels",
            "managed-by=yc-vpn",
        ),
    ]


def add_unlabelled_address(yc: FakeYc) -> None:
    yc.addresses.append(FakeAddress("address-x", "198.51.100.9", B, labels={}))


def add_unlabelled_disk(yc: FakeYc) -> None:
    yc.disks.append(FakeDisk("disk-x", labels={}))


def foreign_message(kind: str) -> str:
    return (
        f"the {kind} named yc-vpn exists without the label managed-by=yc-vpn; "
        "yc-vpn did not create it and leaves it alone. Rename or delete it"
    )


@pytest.mark.parametrize(
    ("leftover", "kind"),
    [
        pytest.param(add_unlabelled_address, "static IP", id="address"),
        pytest.param(add_unlabelled_disk, "disk", id="disk"),
    ],
)
def test_unlabelled_leftovers_stop_the_creation(
    world: World, leftover: Callable[[FakeYc], None], kind: str
) -> None:
    leftover(world.yc)

    with pytest.raises(ForeignResourceError) as caught:
        _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    assert str(caught.value) == foreign_message(kind)
    assert world.yc.mutations() == []


def up_with_keychain(deployment: Deployment) -> None:
    _ = deployment.up(UpRequest(store=KEYCHAIN))


def stop(deployment: Deployment) -> None:
    deployment.stop()


def plan_destroy(deployment: Deployment) -> None:
    _ = deployment.destroy_plan()


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(up_with_keychain, id="up"),
        pytest.param(stop, id="stop"),
        pytest.param(plan_destroy, id="destroy"),
    ],
)
def test_an_unlabelled_instance_is_left_alone(
    world: World, command: Callable[[Deployment], None]
) -> None:
    world.yc.instances.append(FakeInstance("instance-x", A, "RUNNING", labels={}))

    with pytest.raises(ForeignResourceError) as caught:
        command(world.deployment)

    assert str(caught.value) == foreign_message("instance")
    assert world.yc.mutations() == []


@pytest.mark.parametrize(
    ("foreign", "kind"),
    [
        pytest.param(add_unlabelled_address, "static IP", id="address"),
        pytest.param(add_unlabelled_disk, "disk", id="disk"),
    ],
)
def test_destroy_leaves_an_unlabelled_address_or_disk_alone(
    world: World, foreign: Callable[[FakeYc], None], kind: str
) -> None:
    foreign(world.yc)

    with pytest.raises(ForeignResourceError) as caught:
        _ = world.deployment.destroy_plan()

    assert str(caught.value) == foreign_message(kind)
    assert world.yc.mutations() == []


INTERNAL_ADDRESS_ID = "e9booc71404vqu2jgenl"
YC_VPN_ADDRESS_ID = "e9bv2mn34km83svec702"

ADDRESS_SHAPES = [
    pytest.param(INSTANCE_IP, id="listing shows the ip"),
    pytest.param("", id="listing has no ip"),
]


def list_folder_addresses(yc: FakeYc, ip: str) -> None:
    yc.addresses[:] = [
        FakeInternalAddress(INTERNAL_ADDRESS_ID, "", ""),
        FakeAddress(YC_VPN_ADDRESS_ID, ip, A),
    ]


@pytest.mark.parametrize("ip", ADDRESS_SHAPES)
def test_cloud_finds_the_yc_vpn_address_beside_an_unnamed_internal_one(
    world: World, ip: str
) -> None:
    list_folder_addresses(world.yc, ip)

    found = Cloud(world.yc).address()

    assert found == Address(YC_VPN_ADDRESS_ID, "yc-vpn", ip or None, A, managed())


def test_cloud_finds_the_yc_vpn_instance_beside_an_unnamed_one(world: World) -> None:
    world.yc.instances[:] = [
        FakeInstance("instance-x", A, "RUNNING", labels={}, name=None),
        FakeInstance("instance-old", D, "STOPPED"),
    ]

    found = Cloud(world.yc).instance()

    assert found is not None
    assert (found.instance_id, found.zone_id, found.status) == (
        "instance-old",
        D,
        "STOPPED",
    )


def test_cloud_finds_the_yc_vpn_disk_beside_an_unnamed_one(world: World) -> None:
    world.yc.disks[:] = [
        FakeDisk("disk-x", labels={}, name=None),
        FakeDisk("disk-old"),
    ]

    found = Cloud(world.yc).disk()

    assert found == Disk("disk-old", "yc-vpn", managed())


def test_cloud_finds_the_network_beside_an_unnamed_one(world: World) -> None:
    world.yc.unnamed_networks.append({"id": "enp-x"})

    found = Cloud(world.yc).network("default")

    assert found == Network(NETWORK_ID, "default")


def test_cloud_lists_the_subnets_of_a_network_including_an_unnamed_one(
    world: World,
) -> None:
    world.yc.subnets.append(FakeSubnet("subnet-x", A, "10.140.0.0/24", unnamed=True))

    subnets = Cloud(world.yc).subnets(NETWORK_ID)

    assert {subnet.subnet_id for subnet in subnets} == {
        "subnet-x",
        *(f"subnet-{zone}" for zone in DEFAULT_ZONES),
    }


@pytest.mark.parametrize("ip", ADDRESS_SHAPES)
def test_destroy_deletes_only_the_yc_vpn_address_of_a_folder_with_an_unnamed_one(
    world: World, ip: str
) -> None:
    _ = deploy_existing(world, "RUNNING")
    list_folder_addresses(world.yc, ip)

    plan = world.deployment.destroy_plan()
    world.deployment.destroy(plan)

    assert plan.address is not None
    assert plan.address.address_id == YC_VPN_ADDRESS_ID
    address_changes = [
        call for call in world.yc.mutations() if call[:2] == ("vpc", "address")
    ]
    assert address_changes == [("vpc", "address", "delete", "--id", YC_VPN_ADDRESS_ID)]
    assert [address.address_id for address in world.yc.addresses] == [
        INTERNAL_ADDRESS_ID
    ]


def test_destroy_leaves_an_unnamed_instance_and_disk_alone(world: World) -> None:
    _ = deploy_existing(world, "RUNNING")
    world.yc.auto_delete_disk = False
    world.yc.instances.insert(
        0, FakeInstance("instance-x", A, "RUNNING", labels={}, name=None)
    )
    world.yc.disks.insert(0, FakeDisk("disk-x", labels={}, name=None))

    plan = world.deployment.destroy_plan()
    world.deployment.destroy(plan)

    assert plan.instance is not None
    assert plan.instance.instance_id == "instance-old"
    assert plan.disk is not None
    assert plan.disk.disk_id == "disk-old"
    assert [instance.instance_id for instance in world.yc.instances] == ["instance-x"]
    assert [disk.disk_id for disk in world.yc.disks] == ["disk-x"]


def test_instance_create_asks_for_the_small_preemptible_vm(world: World) -> None:
    _ = world.deployment.up(UpRequest(store=KEYCHAIN))

    [create] = [
        call for call in world.yc.calls if call[:3] == ("compute", "instance", "create")
    ]
    [address] = world.yc.addresses
    assert "--preemptible" in create
    assert option(create, "--platform") == "standard-v3"
    assert option(create, "--cores") == "2"
    assert option(create, "--core-fraction") == "20"
    assert option(create, "--memory") == "1"
    assert {
        "size=10",
        "image-folder-id=standard-images",
        "image-family=ubuntu-2604-lts",
        "auto-delete=true",
    } <= set(option(create, "--create-boot-disk").split(","))
    assert f"nat-address={address.ip}" in option(create, "--network-interface").split(
        ","
    )
    assert option(create, "--labels") == "managed-by=yc-vpn"
    user_data = Path(option(create, "--metadata-from-file").removeprefix("user-data="))
    assert world.yc.user_data_modes == [0o600]
    assert not user_data.exists()


def test_up_with_more_qr_codes_than_clients_changes_nothing(world: World) -> None:
    with pytest.raises(YcVpnError, match="--qr 4 is outside 0-3"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN, qr_codes=4))

    assert world.yc.mutations() == []
    assert world.stores.saved == []


def test_up_of_a_stopped_server_with_more_qr_codes_than_clients_starts_nothing(
    world: World,
) -> None:
    _ = deploy_existing(world, "STOPPED")

    with pytest.raises(YcVpnError, match="--qr 4 is outside 0-3"):
        _ = world.deployment.up(UpRequest(qr_codes=4))

    assert world.yc.mutations() == []


def test_an_absent_default_ssh_key_is_skipped_with_a_note(
    world: World, tmp_path: Path
) -> None:
    key = tmp_path / "id_ed25519.pub"

    _ = world.deployment.up(UpRequest(store=KEYCHAIN, ssh_key=key))

    [user_data] = world.yc.user_data
    assert f"no SSH public key at {key}; the server gets no SSH user" in world.said
    assert "users" not in user_data_document(user_data)


def test_an_explicit_ssh_key_that_is_missing_raises(
    world: World, tmp_path: Path
) -> None:
    request = UpRequest(
        store=KEYCHAIN, ssh_key=tmp_path / "missing.pub", ssh_key_optional=False
    )

    with pytest.raises(YcVpnError, match="cannot read SSH public key"):
        _ = world.deployment.up(request)

    assert world.yc.mutations() == []


def test_an_ssh_key_file_of_two_lines_raises(world: World, tmp_path: Path) -> None:
    key = tmp_path / "keys.pub"
    _ = key.write_text(
        "ssh-ed25519 AAAAone user@one\nssh-ed25519 AAAAtwo user@two\n",
        encoding="utf-8",
    )

    with pytest.raises(YcVpnError, match="does not hold a single OpenSSH public key"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN, ssh_key=key))

    assert world.yc.mutations() == []


def test_an_ssh_key_with_a_dollar_stops_up_before_anything_is_created(
    world: World, tmp_path: Path
) -> None:
    key = tmp_path / "id_ed25519.pub"
    _ = key.write_text(
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnly me$HOME@laptop\n",
        encoding="utf-8",
    )

    with pytest.raises(UserDataError, match="SSH public key"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN, ssh_key=key))

    assert world.yc.mutations() == []
    assert world.yc.instances == []
    assert world.yc.addresses == []
    assert [subnet.subnet_id for subnet in world.yc.subnets] == [
        f"subnet-{zone}" for zone in DEFAULT_ZONES
    ]
    assert world.yc.user_data == []


def test_an_ssh_key_with_a_dollar_leaves_the_key_config_and_leftovers_untouched(
    world: World, tmp_path: Path
) -> None:
    world.yc.disks.append(FakeDisk("disk-left"))
    key = tmp_path / "id_ed25519.pub"
    _ = key.write_text(
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnly me$HOME\n",
        encoding="utf-8",
    )

    with pytest.raises(UserDataError, match="SSH public key"):
        _ = world.deployment.up(UpRequest(store=KEYCHAIN, ssh_key=key))

    assert world.stores.saved == []
    assert world.stores.secrets == {}
    assert not world.configs.path.exists()
    assert world.yc.mutations() == []
    assert [disk.disk_id for disk in world.yc.disks] == ["disk-left"]


def test_up_on_a_stopped_server_wakes_it_whatever_the_ssh_key_file_holds(
    world: World, tmp_path: Path
) -> None:
    instance = deploy_existing(world, "STOPPED")
    key = tmp_path / "id_ed25519.pub"
    _ = key.write_text(
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnly me$HOME@laptop\n",
        encoding="utf-8",
    )

    result = world.deployment.up(UpRequest(ssh_key=key))

    assert world.yc.mutations() == [
        ("compute", "instance", "start", "--id", instance.instance_id)
    ]
    assert world.yc.user_data == []
    assert result.endpoint == f"{INSTANCE_IP}:43517"


@pytest.mark.parametrize("with_key", [False, True], ids=["no key", "key"])
def test_the_user_data_sent_to_yc_has_no_dollar(
    world: World, tmp_path: Path, *, with_key: bool
) -> None:
    key = tmp_path / "id_ed25519.pub"
    _ = key.write_text(
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnly user@laptop\n",
        encoding="utf-8",
    )

    _ = world.deployment.up(
        UpRequest(store=KEYCHAIN, ssh_key=key if with_key else None)
    )

    [user_data] = world.yc.user_data
    assert ("users" in user_data_document(user_data)) is with_key
    assert "$" not in user_data


OPENBAO = StoreChoice("openbao")
OPENBAO_OTHER_PATH = StoreChoice("openbao", openbao_path="other")
OTHER_MASTER = base64.b64encode(bytes(range(1, 33))).decode()
MOVE_SETTINGS = Settings(port=51821, clients=5)
MOVE_FLAGS = "--store openbao --openbao-mount secret --openbao-path yc-vpn"


def store_name(choice: StoreChoice) -> str:
    return "/".join(choice.location)


@dataclass
class MoveStore:
    name: str
    events: list[str]
    secret: str | None = None
    saved: list[str] = field(default_factory=list)
    load_error: YcVpnError | None = None
    save_error: YcVpnError | None = None
    delete_error: YcVpnError | None = None
    read_back: Callable[[str], str | None] | None = None

    def load(self) -> str | None:
        self.events.append(f"load {self.name}")
        if self.load_error is not None:
            raise self.load_error
        if self.read_back is not None and self.saved:
            return self.read_back(self.saved[-1])
        return self.secret

    def save(self, secret: str) -> None:
        self.events.append(f"save {self.name}")
        if self.save_error is not None:
            raise self.save_error
        self.saved.append(secret)
        self.secret = secret

    def delete(self) -> None:
        self.events.append(f"delete {self.name}")
        if self.delete_error is not None:
            raise self.delete_error
        self.secret = None


class MoveConfigs(ConfigStore):
    def __init__(self, directory: Path, events: list[str]) -> None:
        super().__init__(directory)
        self.__events = events
        self.failure: ConfigError | None = None

    @override
    def save(self, config: Config) -> None:
        self.__events.append("save config")
        if self.failure is not None:
            raise self.failure
        super().save(config)


@dataclass
class MoveWorld:
    configs: MoveConfigs
    events: list[str]
    said: list[str] = field(default_factory=list)
    stores: dict[tuple[str, ...], MoveStore] = field(default_factory=dict)
    opened: list[StoreChoice] = field(default_factory=list)

    def store(self, choice: StoreChoice) -> MoveStore:
        if choice.location not in self.stores:
            self.stores[choice.location] = MoveStore(store_name(choice), self.events)
        return self.stores[choice.location]

    def open(self, choice: StoreChoice, /) -> SecretStore:
        self.opened.append(choice)
        return self.store(choice)

    def move(self, target: StoreChoice) -> None:
        move_keys(self.configs, self.open, target, self.said.append)

    def named(self) -> StoreChoice:
        config = self.configs.load()
        assert config is not None
        return config.store

    def config_bytes(self) -> bytes:
        return self.configs.path.read_bytes()


@pytest.fixture
def move_world(tmp_path: Path) -> Callable[[StoreChoice], MoveWorld]:
    def build(source: StoreChoice) -> MoveWorld:
        directory = tmp_path / "config" / "yc-vpn"
        ConfigStore(directory).save(
            Config(source, MOVE_SETTINGS, endpoint_ip=INSTANCE_IP)
        )
        events: list[str] = []
        world = MoveWorld(MoveConfigs(directory, events), events)
        world.store(source).secret = MASTER
        return world

    return build


def assert_no_master_key(world: MoveWorld, *texts: str) -> None:
    for key in (MASTER, OTHER_MASTER):
        assert all(key not in line for line in world.said)
        assert all(key not in text for text in texts)


def assert_the_named_store_holds_the_key(world: MoveWorld) -> None:
    assert world.store(world.named()).secret == MASTER


def test_move_keys_without_a_config_says_to_run_up(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    world.configs.remove()

    with pytest.raises(YcVpnError, match=re.escape("run `yc-vpn up`")):
        world.move(OPENBAO)

    assert world.opened == []
    assert world.events == []


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (KEYCHAIN, KEYCHAIN),
        (KEYRING, KEYRING),
        (OPENBAO, StoreChoice("openbao")),
        (OPENBAO, StoreChoice("openbao", "secret/", "yc-vpn/")),
        (StoreChoice("openbao", "secret/"), OPENBAO),
        (StoreChoice("openbao", "/secret"), OPENBAO),
    ],
    ids=[
        "keychain",
        "keyring",
        "openbao",
        "slashes on the target",
        "slash on the source mount",
        "leading slash on the source mount",
    ],
)
def test_move_keys_to_the_store_already_in_use_has_nothing_to_move(
    move_world: Callable[[StoreChoice], MoveWorld],
    source: StoreChoice,
    target: StoreChoice,
) -> None:
    world = move_world(source)
    before = world.config_bytes()

    world.move(target)

    assert len(world.said) == 1
    assert "nothing to move" in world.said[0]
    assert world.opened == []
    assert world.events == []
    assert world.config_bytes() == before


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (KEYCHAIN, OPENBAO),
        (KEYCHAIN, KEYRING),
        (KEYRING, KEYCHAIN),
        (KEYRING, OPENBAO),
        (OPENBAO, KEYCHAIN),
        (OPENBAO, KEYRING),
        (OPENBAO, OPENBAO_OTHER_PATH),
        (StoreChoice("openbao", "secret/"), OPENBAO_OTHER_PATH),
    ],
    ids=[
        "keychain to openbao",
        "keychain to keyring",
        "keyring to keychain",
        "keyring to openbao",
        "openbao to keychain",
        "openbao to keyring",
        "openbao to another path",
        "openbao with a slash to another path",
    ],
)
def test_move_keys_copies_reads_back_switches_the_config_then_deletes_the_old_copy(
    move_world: Callable[[StoreChoice], MoveWorld],
    source: StoreChoice,
    target: StoreChoice,
) -> None:
    world = move_world(source)
    old, new = store_name(source), store_name(target)

    world.move(target)

    assert world.events == [
        f"load {old}",
        f"load {new}",
        f"save {new}",
        f"load {new}",
        "save config",
        f"delete {old}",
    ]
    assert world.store(target).secret == MASTER
    assert world.store(source).secret is None
    assert world.configs.load() == Config(
        target, MOVE_SETTINGS, endpoint_ip=INSTANCE_IP
    )
    assert any(source.describe() in line for line in world.said)
    assert any(target.describe() in line for line in world.said)
    assert_no_master_key(world)


def test_move_keys_twice_in_a_row_finds_nothing_to_move_the_second_time(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    world.move(OPENBAO)
    world.events.clear()

    world.move(OPENBAO)

    assert world.events == []
    assert world.store(OPENBAO).secret == MASTER


def test_move_keys_from_a_store_without_a_key_changes_nothing_and_names_the_config(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    world.store(KEYCHAIN).secret = None
    before = world.config_bytes()

    with pytest.raises(YcVpnError) as caught:
        world.move(OPENBAO)

    assert world.events == ["load keychain"]
    assert world.opened == [KEYCHAIN]
    assert world.config_bytes() == before
    assert world.store(OPENBAO).saved == []
    assert str(caught.value) == (
        f"{KEYCHAIN.describe()} holds no yc-vpn master key, so there is nothing "
        f"to move; {world.configs.path} still names it"
    )


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "not base64!",
        base64.b64encode(bytes(range(16))).decode(),
        base64.b64encode(bytes(range(33))).decode(),
    ],
    ids=["empty", "not base64", "16 bytes", "33 bytes"],
)
def test_move_keys_refuses_a_source_key_that_is_not_a_32_byte_key(
    move_world: Callable[[StoreChoice], MoveWorld], stored: str
) -> None:
    world = move_world(KEYCHAIN)
    world.store(KEYCHAIN).secret = stored
    before = world.config_bytes()

    with pytest.raises(YcVpnError, match="holds an unusable key") as caught:
        world.move(OPENBAO)

    assert world.events == ["load keychain"]
    assert world.opened == [KEYCHAIN]
    assert world.config_bytes() == before
    assert world.store(OPENBAO).saved == []
    assert world.said == []
    assert not stored or stored not in str(caught.value)


def test_move_keys_never_overwrites_another_key_in_the_target(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    world.store(OPENBAO).secret = OTHER_MASTER
    before = world.config_bytes()

    with pytest.raises(YcVpnError, match="already holds another yc-vpn master key") as (
        caught
    ):
        world.move(OPENBAO)

    assert world.store(OPENBAO).saved == []
    assert world.store(OPENBAO).secret == OTHER_MASTER
    assert world.store(KEYCHAIN).secret == MASTER
    assert world.config_bytes() == before
    assert world.events == ["load keychain", "load openbao/secret/yc-vpn"]
    assert OPENBAO.describe() in str(caught.value)
    assert_no_master_key(world, str(caught.value))


def reads_back_nothing(written: str) -> str | None:
    _ = written
    return None


def reads_back_another_key(written: str) -> str | None:
    _ = written
    return OTHER_MASTER


@pytest.mark.parametrize(
    "read_back",
    [reads_back_nothing, reads_back_another_key],
    ids=["nothing", "another key"],
)
def test_move_keys_does_not_switch_when_the_target_returns_something_else(
    move_world: Callable[[StoreChoice], MoveWorld],
    read_back: Callable[[str], str | None],
) -> None:
    world = move_world(KEYCHAIN)
    world.store(OPENBAO).read_back = read_back
    before = world.config_bytes()

    with pytest.raises(YcVpnError, match="did not return the master key") as caught:
        world.move(OPENBAO)

    assert world.config_bytes() == before
    assert "save config" not in world.events
    assert "delete keychain" not in world.events
    assert world.store(KEYCHAIN).secret == MASTER
    assert str(caught.value).endswith(f"{KEYCHAIN.describe()} still holds the key")
    assert_no_master_key(world, str(caught.value))


@pytest.mark.parametrize(
    "step",
    ["target load", "target save"],
)
def test_move_keys_with_a_failing_target_changes_neither_config_nor_source(
    move_world: Callable[[StoreChoice], MoveWorld], step: str
) -> None:
    world = move_world(KEYCHAIN)
    failure = StoreError("OpenBao is unreachable")
    if step == "target load":
        world.store(OPENBAO).load_error = failure
    else:
        world.store(OPENBAO).save_error = failure
    before = world.config_bytes()

    with pytest.raises(StoreError) as caught:
        world.move(OPENBAO)

    assert caught.value is failure
    assert world.config_bytes() == before
    assert "save config" not in world.events
    assert "delete keychain" not in world.events
    assert_the_named_store_holds_the_key(world)


def test_move_keys_with_a_failing_source_changes_nothing(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    failure = StoreError("the keychain is locked")
    world.store(KEYCHAIN).load_error = failure
    before = world.config_bytes()

    with pytest.raises(StoreError) as caught:
        world.move(OPENBAO)

    assert caught.value is failure
    assert world.events == ["load keychain"]
    assert world.config_bytes() == before


def test_move_keys_whose_config_cannot_be_saved_keeps_the_source_and_says_to_rerun(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    failure = ConfigError("cannot write config.json: no space left on device")
    world.configs.failure = failure
    before = world.config_bytes()

    with pytest.raises(YcVpnError) as caught:
        world.move(OPENBAO)

    assert caught.value.__cause__ is failure
    assert str(caught.value) == (
        f"{failure}; it still names {KEYCHAIN.describe()}, which keeps the key, "
        f"and {OPENBAO.describe()} holds a copy; run "
        f"`yc-vpn move-keys {MOVE_FLAGS}` again"
    )
    assert world.events[-1] == "save config"
    assert world.store(KEYCHAIN).secret == MASTER
    assert world.config_bytes() == before
    assert_the_named_store_holds_the_key(world)
    assert_no_master_key(world, str(caught.value))


def test_move_keys_run_again_after_a_failed_config_save_completes_the_move(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    world.configs.failure = ConfigError("cannot write config.json: disk full")
    with pytest.raises(YcVpnError):
        world.move(OPENBAO)
    world.configs.failure = None
    world.events.clear()

    world.move(OPENBAO)

    assert world.events == [
        "load keychain",
        "load openbao/secret/yc-vpn",
        "save config",
        "delete keychain",
    ]
    assert world.named() == OPENBAO
    assert world.store(OPENBAO).secret == MASTER
    assert world.store(KEYCHAIN).secret is None


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (KEYCHAIN, OPENBAO),
        (KEYRING, OPENBAO),
        (OPENBAO, KEYCHAIN),
        (OPENBAO, KEYRING),
        (OPENBAO, OPENBAO_OTHER_PATH),
    ],
    ids=[
        "keychain to openbao",
        "keyring to openbao",
        "openbao to keychain",
        "openbao to keyring",
        "openbao to another path",
    ],
)
def test_move_keys_to_a_target_with_the_same_key_writes_nothing_and_deletes_source(
    move_world: Callable[[StoreChoice], MoveWorld],
    source: StoreChoice,
    target: StoreChoice,
) -> None:
    world = move_world(source)
    world.store(target).secret = MASTER
    old, new = store_name(source), store_name(target)

    world.move(target)

    assert world.store(target).saved == []
    assert world.events == [
        f"load {old}",
        f"load {new}",
        "save config",
        f"delete {old}",
    ]
    assert world.named() == target
    assert world.store(target).secret == MASTER
    assert world.store(source).secret is None
    assert any("already holds this master key" in line for line in world.said)
    assert_no_master_key(world)


@pytest.mark.parametrize(
    ("source", "target"),
    [(KEYCHAIN, KEYRING), (KEYRING, KEYCHAIN)],
    ids=["keychain to keyring", "keyring to keychain"],
)
def test_move_keys_between_keychain_and_keyring_keeps_the_old_copy_of_a_shared_key(
    move_world: Callable[[StoreChoice], MoveWorld],
    source: StoreChoice,
    target: StoreChoice,
) -> None:
    world = move_world(source)
    world.store(target).secret = MASTER
    old, new = store_name(source), store_name(target)

    world.move(target)

    assert world.events == [f"load {old}", f"load {new}", "save config"]
    assert world.named() == target
    assert world.store(source).secret == MASTER
    assert world.store(target).secret == MASTER
    [kept] = [line for line in world.said if "kept the master key in" in line]
    assert source.describe() in kept
    assert target.describe() in kept
    assert not any("deleted the master key" in line for line in world.said)
    assert_no_master_key(world)


@pytest.mark.parametrize(
    ("source", "target"),
    [(KEYCHAIN, KEYRING), (KEYRING, KEYCHAIN)],
    ids=["keychain to keyring", "keyring to keychain"],
)
def test_move_keys_between_keychain_and_keyring_deletes_the_source_after_a_real_copy(
    move_world: Callable[[StoreChoice], MoveWorld],
    source: StoreChoice,
    target: StoreChoice,
) -> None:
    world = move_world(source)

    world.move(target)

    assert world.events[-1] == f"delete {store_name(source)}"
    assert world.store(source).secret is None
    assert world.store(target).secret == MASTER
    assert not any("kept the master key in" in line for line in world.said)


def test_move_keys_whose_old_copy_cannot_be_deleted_fails_after_the_switch(
    move_world: Callable[[StoreChoice], MoveWorld],
) -> None:
    world = move_world(KEYCHAIN)
    failure = StoreError("security exited with status 36")
    world.store(KEYCHAIN).delete_error = failure

    with pytest.raises(YcVpnError) as caught:
        world.move(OPENBAO)

    message = str(caught.value)
    assert caught.value.__cause__ is failure
    assert KEYCHAIN.describe() in message
    assert OPENBAO.describe() in message
    assert str(failure) in message
    assert "delete it there by hand" in message
    assert world.named() == OPENBAO
    assert world.store(OPENBAO).secret == MASTER
    assert_no_master_key(world, message)


STORE_FLAGS = [
    pytest.param(KEYCHAIN, "--store keychain", id="keychain"),
    pytest.param(KEYRING, "--store keyring", id="keyring"),
    pytest.param(OPENBAO, MOVE_FLAGS, id="openbao defaults"),
    pytest.param(
        StoreChoice("openbao", "kv", "vpn/keys"),
        "--store openbao --openbao-mount kv --openbao-path vpn/keys",
        id="openbao custom",
    ),
]


@pytest.mark.parametrize(("requested", "flags"), STORE_FLAGS)
def test_resolve_store_refusal_spells_the_flags_that_select_the_requested_store(
    requested: StoreChoice, flags: str
) -> None:
    remembered = StoreChoice("openbao", "elsewhere", "path")

    with pytest.raises(YcVpnError) as caught:
        _ = resolve_store(remembered, requested)

    assert f"move them there with `yc-vpn move-keys {flags}`, or run" in str(
        caught.value
    )


@pytest.mark.parametrize(("target", "flags"), STORE_FLAGS)
def test_move_keys_config_save_failure_spells_the_flags_that_select_the_target(
    move_world: Callable[[StoreChoice], MoveWorld], target: StoreChoice, flags: str
) -> None:
    world = move_world(StoreChoice("openbao", "elsewhere", "path"))
    world.configs.failure = ConfigError("cannot write config.json: disk full")

    with pytest.raises(YcVpnError) as caught:
        world.move(target)

    assert str(caught.value).endswith(f"run `yc-vpn move-keys {flags}` again")
