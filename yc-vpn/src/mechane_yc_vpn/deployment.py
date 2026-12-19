"""Bringing the VPN up, reporting it, stopping it, tearing it down, moving its keys.

There is one deployment: an instance, its boot disk and a static IP, all named
``yc-vpn``. ``up`` wakes it when it exists and creates it otherwise, trying
zones in order and undoing whatever a refused attempt created before moving on.

``move_keys`` copies the master key to the new store and reads it back before
``config.json`` names that store, and deletes the old copy only afterwards, so
an interruption at any step leaves the key in the store the file names.
"""

import hmac
import os
import tempfile
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Final, Protocol

from mechane_yc_vpn import cloud_init, wireguard
from mechane_yc_vpn.cloud import NAME, NETWORK_NAME, Cloud, is_managed
from mechane_yc_vpn.config import Config, ConfigStore
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.resources import (
    Address,
    Disk,
    Instance,
    Network,
    Quota,
    Subnet,
)
from mechane_yc_vpn.settings import Settings, SettingsOverrides, format_duration
from mechane_yc_vpn.stores import SecretStore, StoreChoice
from mechane_yc_vpn.yc import YcError
from mechane_yc_vpn.zones import (
    DEFAULT_ZONES,
    SUBNET_POOL,
    SUBNET_PREFIX,
    Rejection,
    free_subnet,
    plan_zones,
)

# The codes with which YC refuses a zone for this VM rather than the request itself.
REJECTING_CODES: Final = frozenset({"FailedPrecondition", "ResourceExhausted"})
READY_TIMEOUT_SECONDS: Final = 600.0
READY_POLL_SECONDS: Final = 10.0
STATUS_POLL_SECONDS: Final = 5.0

RUNNING: Final = "RUNNING"
STOPPED: Final = "STOPPED"
STOPPING: Final = "STOPPING"
_BOOTING: Final = frozenset({"PROVISIONING", "STARTING", "RESTARTING", "UPDATING"})
_SSH_KEY_PREFIXES: Final = ("ssh-", "ecdsa-", "sk-")


class Say(Protocol):
    def __call__(self, line: str, /) -> None: ...


class OpenStore(Protocol):
    def __call__(self, choice: StoreChoice, /) -> SecretStore: ...


type _UndoStep = tuple[str, Callable[[], None]]

INSTANCE: Final = "instance"
DISK: Final = "disk"
STATIC_IP: Final = "static IP"
STORE_FLAG: Final = "--store keychain|openbao|keyring"


class ZoneRejectedError(YcVpnError):
    def __init__(self, zone: str, reason: str) -> None:
        super().__init__(f"{zone}: {reason}")
        self.zone = zone
        self.reason = reason


class ForeignResourceError(YcVpnError):
    def __init__(self, kind: str) -> None:
        super().__init__(
            f"the {kind} named {NAME} exists without the label managed-by={NAME}; "
            "yc-vpn did not create it and leaves it alone. Rename or delete it"
        )


class StoreChoiceRequiredError(YcVpnError):
    def __init__(self) -> None:
        super().__init__(f"choose where yc-vpn keeps its keys with {STORE_FLAG}")


class ServerFailedError(YcVpnError):
    pass


def _store_flags(choice: StoreChoice) -> str:
    if choice.kind == "openbao":
        return (
            f"--store openbao --openbao-mount {choice.openbao_mount} "
            f"--openbao-path {choice.openbao_path}"
        )
    return f"--store {choice.kind}"


def resolve_store(
    remembered: StoreChoice | None, requested: StoreChoice | None
) -> StoreChoice:
    if (
        remembered is not None
        and requested is not None
        and remembered.location != requested.location
    ):
        msg = (
            f"the keys of this deployment are kept in {remembered.describe()}, "
            f"not in {requested.describe()}; move them there with "
            f"`yc-vpn move-keys {_store_flags(requested)}`, or run `yc-vpn up` "
            "without --store"
        )
        raise YcVpnError(msg)
    chosen = remembered if remembered is not None else requested
    if chosen is None:
        raise StoreChoiceRequiredError
    return chosen


def _load_config(config_store: ConfigStore) -> Config:
    config = config_store.load()
    if config is None:
        msg = (
            f"no deployment is configured in {config_store.directory}; run `yc-vpn up`"
        )
        raise YcVpnError(msg)
    return config


def _same_secret(first: str, second: str) -> bool:
    return hmac.compare_digest(first.encode(), second.encode())


def _may_be_one_item(first: StoreChoice, second: StoreChoice) -> bool:
    # The keyring CLI's macOS backend is the login keychain, under the same names.
    return {first.kind, second.kind} == {"keychain", "keyring"}


def _copy_master_key(
    master_key: str, source: StoreChoice, target: StoreChoice, store: SecretStore
) -> bool:
    existing = store.load()
    if existing is not None:
        if not _same_secret(existing, master_key):
            msg = (
                f"{target.describe()} already holds another yc-vpn master key, "
                "which yc-vpn does not overwrite; nothing was moved. Delete that "
                "key, or choose another store"
            )
            raise YcVpnError(msg)
        return False
    store.save(master_key)
    written = store.load()
    if written is None or not _same_secret(written, master_key):
        msg = (
            f"{target.describe()} did not return the master key written to it; "
            f"nothing was switched, and {source.describe()} still holds the key"
        )
        raise YcVpnError(msg)
    return True


def move_keys(
    config_store: ConfigStore, open_store: OpenStore, target: StoreChoice, say: Say
) -> None:
    config = _load_config(config_store)
    source = config.store
    if source.location == target.location:
        say(f"the keys are already kept in {source.describe()}; nothing to move")
        return
    master_key = open_store(source).load()
    if master_key is None:
        msg = (
            f"{source.describe()} holds no yc-vpn master key, so there is nothing "
            f"to move; {config_store.path} still names it"
        )
        raise YcVpnError(msg)
    try:
        wireguard.check_master_key(master_key)
    except YcVpnError as err:
        msg = f"{source.describe()} holds an unusable key ({err}); nothing was moved"
        raise YcVpnError(msg) from err
    say(f"read the master key from {source.describe()}")
    copied = _copy_master_key(master_key, source, target, open_store(target))
    if copied:
        say(f"wrote the master key to {target.describe()} and read it back")
    else:
        say(f"{target.describe()} already holds this master key")
    try:
        config_store.save(replace(config, store=target))
    except YcVpnError as err:
        msg = (
            f"{err}; it still names {source.describe()}, which keeps the key, and "
            f"{target.describe()} holds a copy; run "
            f"`yc-vpn move-keys {_store_flags(target)}` again"
        )
        raise YcVpnError(msg) from err
    say(f"{config_store.path} now names {target.describe()}")
    if not copied and _may_be_one_item(source, target):
        say(
            f"kept the master key in {source.describe()} as well: "
            f"{target.describe()} held it before the move, and when the keyring "
            "CLI's backend is the login keychain the two are one item, so deleting "
            "it from one would delete it from both"
        )
        return
    try:
        open_store(source).delete()
    except YcVpnError as err:
        msg = (
            f"the keys are now kept in {target.describe()} and "
            f"{config_store.path} names it, but deleting the old copy from "
            f"{source.describe()} failed: {err}; delete it there by hand"
        )
        raise YcVpnError(msg) from err
    say(
        f"deleted the master key from {source.describe()}; the VM, its IP and "
        "the client configs are unchanged"
    )


def _check_client_number(settings: Settings, number: int) -> None:
    if not 1 <= number <= settings.clients:
        msg = f"client {number} is outside 1-{settings.clients}"
        raise YcVpnError(msg)


def client_config(config: Config, keys: wireguard.Keys, number: int) -> str:
    _check_client_number(config.settings, number)
    if config.endpoint_ip is None:
        msg = "the server's IP is not known yet; run `yc-vpn up` first"
        raise YcVpnError(msg)
    return wireguard.client_config(
        config.settings,
        number,
        keys.client_private_keys[number - 1],
        keys.server_public_key,
        config.endpoint_ip,
    )


def _stored_client_config(config: Config, open_store: OpenStore, number: int) -> str:
    master_key = open_store(config.store).load()
    if master_key is None:
        msg = f"{config.store.describe()} holds no yc-vpn master key"
        raise YcVpnError(msg)
    keys = wireguard.derive_keys(master_key, config.settings.clients)
    return client_config(config, keys, number)


def load_client_config(
    config_store: ConfigStore, open_store: OpenStore, number: int
) -> str:
    return _stored_client_config(_load_config(config_store), open_store, number)


@dataclass(frozen=True)
class NoDeployment:
    reason: str


def export_client_config(
    config_store: ConfigStore,
    open_store: OpenStore,
    connect: Callable[[], Cloud],
    number: int,
) -> str | NoDeployment:
    config = config_store.load()
    if config is None:
        return NoDeployment(f"no deployment is configured in {config_store.directory}")
    _check_client_number(config.settings, number)
    instance = connect().instance()
    if instance is None:
        return NoDeployment(f"no instance named {NAME} exists in the cloud")
    if not is_managed(instance.labels):
        raise ForeignResourceError(INSTANCE)
    return _stored_client_config(config, open_store, number)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Timing:
    now: Callable[[], datetime] = _utc_now
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    ready_timeout: float = READY_TIMEOUT_SECONDS
    ready_poll: float = READY_POLL_SECONDS
    status_poll: float = STATUS_POLL_SECONDS


@dataclass(frozen=True)
class UpRequest:
    overrides: SettingsOverrides = field(default_factory=SettingsOverrides)
    zones: tuple[str, ...] = DEFAULT_ZONES
    qr_codes: int = 0
    ssh_key: Path | None = None
    ssh_key_optional: bool = True
    store: StoreChoice | None = None


@dataclass(frozen=True)
class UpResult:
    zone: str
    endpoint: str
    clients: int
    client_configs: tuple[str, ...]
    qr_codes: int


@dataclass(frozen=True)
class DestroyPlan:
    instance: Instance | None
    disk: Disk | None
    address: Address | None
    config: Config | None
    config_directory: Path | None

    @property
    def is_empty(self) -> bool:
        return (
            self.instance is None
            and self.disk is None
            and self.address is None
            and self.config is None
            and self.config_directory is None
        )

    def describe(self) -> tuple[str, ...]:
        lines: list[str] = []
        if self.instance is not None:
            lines.append(f"instance {self.instance.name} ({self.instance.zone_id})")
        if self.disk is not None:
            lines.append(f"disk {self.disk.name}")
        if self.address is not None:
            lines.append(f"static IP {self.address.ip or self.address.name}")
        if self.config is not None:
            lines.append(f"the master key in {self.config.store.describe()}")
        if self.config_directory is not None:
            lines.append(f"the settings in {self.config_directory}")
        return tuple(lines)


@dataclass(frozen=True)
class _Placement:
    instance: Instance
    ip: str


def load_ssh_public_key(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as err:
        msg = f"cannot read SSH public key {path}: {err}"
        raise YcVpnError(msg) from err
    if "\n" in text or not text.startswith(_SSH_KEY_PREFIXES):
        msg = f"{path} does not hold a single OpenSSH public key line"
        raise YcVpnError(msg)
    return text


def _static_ip(address: Address) -> str:
    if address.ip is None:
        msg = "yc created a static address without an IP"
        raise YcVpnError(msg)
    return address.ip


@dataclass(frozen=True)
class Environment:
    cloud: Cloud
    configs: ConfigStore
    open_store: OpenStore
    say: Say
    timing: Timing = field(default_factory=Timing)


class Deployment:
    def __init__(self, environment: Environment) -> None:
        self.__cloud = environment.cloud
        self.__configs = environment.configs
        self.__open_store = environment.open_store
        self.__say = environment.say
        self.__timing = environment.timing

    def up(self, request: UpRequest) -> UpResult:
        config = self.__configs.load()
        choice = resolve_store(
            config.store if config is not None else None, request.store
        )
        store = self.__open_store(choice)
        instance = self.__cloud.instance()
        if instance is None:
            return self.__create(config, choice, store, request)
        return self.__wake(instance, config, store, request)

    def status(self) -> None:
        instance = self.__cloud.instance()
        if instance is None:
            self.__say(f"instance: none named {NAME}")
        else:
            self.__say(f"instance: {instance.status} in {instance.zone_id}")
        address = self.__cloud.address()
        if address is None:
            self.__say("static IP: none")
        else:
            self.__say(f"static IP: {address.ip} in {address.zone_id}")
        config = self.__configs.load()
        if config is None:
            self.__say(f"settings: none in {self.__configs.directory}")
            return
        settings = config.settings
        self.__say(
            f"settings: port {settings.port}, network {settings.network}, "
            f"{settings.clients} clients, DNS {settings.dns}, idle power-off "
            f"{format_duration(settings.idle_timeout_seconds)}"
        )
        self.__say(f"keys: {config.store.describe()}")
        if config.endpoint_ip is not None:
            self.__say(
                f"client configs: `yc-vpn qr N` or `yc-vpn qr N --text`, "
                f"N from 1 to {settings.clients}"
            )

    def stop(self) -> None:
        instance = self.__cloud.instance()
        if instance is None:
            self.__say(f"nothing to stop: no instance named {NAME}")
            return
        if not is_managed(instance.labels):
            raise ForeignResourceError(INSTANCE)
        if instance.status == STOPPED:
            self.__say(f"{NAME} is already stopped")
            return
        self.__say(f"stopping {NAME} in {instance.zone_id}")
        self.__cloud.stop_instance(instance.instance_id)
        self.__say(f"{NAME} stopped; only its disk and static IP are billed now")

    def destroy_plan(self) -> DestroyPlan:
        instance = self.__cloud.instance()
        disk = self.__cloud.disk()
        address = self.__cloud.address()
        if instance is not None and not is_managed(instance.labels):
            raise ForeignResourceError(INSTANCE)
        if disk is not None and not is_managed(disk.labels) and instance is None:
            raise ForeignResourceError(DISK)
        if address is not None and not is_managed(address.labels):
            raise ForeignResourceError(STATIC_IP)
        try:
            config = self.__configs.load()
        except YcVpnError as err:
            self.__say(f"{err}; the master key, wherever it is, stays in place")
            config = None
        directory = self.__configs.directory if self.__configs.exists() else None
        return DestroyPlan(instance, disk, address, config, directory)

    def destroy(self, plan: DestroyPlan) -> None:
        if plan.instance is not None:
            self.__say(f"deleting instance {plan.instance.name}")
            self.__cloud.delete_instance(plan.instance.instance_id)
        if plan.disk is not None:
            disk = self.__cloud.disk()
            if disk is not None:
                self.__say(f"deleting disk {disk.name}")
                self.__cloud.delete_disk(disk.disk_id)
        if plan.address is not None:
            self.__say(f"deleting static IP {plan.address.ip or plan.address.name}")
            self.__cloud.delete_address(plan.address.address_id)
        if plan.config is not None:
            self.__say(f"deleting the master key from {plan.config.store.describe()}")
            self.__open_store(plan.config.store).delete()
        if plan.config_directory is not None:
            self.__say(f"deleting {plan.config_directory}")
            self.__configs.remove()
        self.__say(f"destroyed; subnets named {NAME}-<zone> are left in place")

    def __wake(
        self,
        instance: Instance,
        config: Config | None,
        store: SecretStore,
        request: UpRequest,
    ) -> UpResult:
        if not is_managed(instance.labels):
            raise ForeignResourceError(INSTANCE)
        if config is None:
            msg = (
                f"instance {NAME} exists but {self.__configs.path} does not, so its "
                "keys are unknown; run `yc-vpn destroy`, then `yc-vpn up`"
            )
            raise YcVpnError(msg)
        conflicts = request.overrides.conflicts(config.settings)
        if conflicts:
            msg = (
                "the deployment was created with other settings, which it keeps "
                "until it is destroyed:\n  "
                + "\n  ".join(conflicts)
                + "\nrun `yc-vpn destroy`, then `yc-vpn up` with the new settings"
            )
            raise YcVpnError(msg)
        _check_qr_codes(request.qr_codes, config.settings)
        keys = self.__stored_keys(store, config)
        ip = self.__endpoint_ip(instance)
        if config.endpoint_ip != ip:
            config = replace(config, endpoint_ip=ip)
            self.__configs.save(config)
        if instance.status == RUNNING:
            self.__say(f"{NAME} is running in {instance.zone_id}")
            self.__wait_ready(instance.instance_id, None)
        else:
            since = self.__timing.now()
            self.__start(instance)
            self.__wait_ready(instance.instance_id, since)
        return _result(config, keys, instance.zone_id, request.qr_codes)

    def __stored_keys(self, store: SecretStore, config: Config) -> wireguard.Keys:
        master_key = store.load()
        if master_key is None:
            msg = (
                f"{config.store.describe()} holds no yc-vpn master key; run "
                "`yc-vpn destroy`, then `yc-vpn up`"
            )
            raise YcVpnError(msg)
        return wireguard.derive_keys(master_key, config.settings.clients)

    def __master_key(self, store: SecretStore, choice: StoreChoice) -> str:
        existing = store.load()
        if existing is not None:
            wireguard.check_master_key(existing)
            self.__say(f"using the master key in {choice.describe()}")
            return existing
        master_key = wireguard.generate_master_key()
        store.save(master_key)
        self.__say(f"stored a new master key in {choice.describe()}")
        return master_key

    def __start(self, instance: Instance) -> None:
        status = instance.status
        if status == STOPPING:
            self.__say(f"waiting for {NAME} to finish stopping")
            status = self.__wait_for_status(STOPPED)
        if status == STOPPED:
            self.__say(f"starting {NAME} in {instance.zone_id}")
            self.__cloud.start_instance(instance.instance_id)
        elif status not in _BOOTING:
            msg = (
                f"instance {NAME} is {status}; run `yc-vpn destroy`, then "
                "`yc-vpn up` to recreate it"
            )
            raise YcVpnError(msg)

    def __wait_for_status(self, wanted: str) -> str:
        deadline = self.__timing.monotonic() + self.__timing.ready_timeout
        while True:
            instance = self.__cloud.instance()
            if instance is None:
                msg = f"instance {NAME} disappeared while waiting for it"
                raise YcVpnError(msg)
            if instance.status == wanted:
                return instance.status
            if self.__timing.monotonic() >= deadline:
                msg = f"instance {NAME} is still {instance.status}, not {wanted}"
                raise YcVpnError(msg)
            self.__timing.sleep(self.__timing.status_poll)

    def __endpoint_ip(self, instance: Instance) -> str:
        if instance.nat_address is not None:
            return instance.nat_address
        address = self.__cloud.address()
        if address is not None and address.ip is not None:
            return address.ip
        msg = f"instance {NAME} has no public IP; run `yc-vpn destroy`, then `up`"
        raise YcVpnError(msg)

    def __create(
        self,
        config: Config | None,
        choice: StoreChoice,
        store: SecretStore,
        request: UpRequest,
    ) -> UpResult:
        base = config.settings if config is not None else Settings()
        settings = request.overrides.apply(base)
        _check_qr_codes(request.qr_codes, settings)
        ssh_key = self.__ssh_key(request)
        keys = wireguard.derive_keys(self.__master_key(store, choice), settings.clients)
        config = Config(store=choice, settings=settings)
        self.__configs.save(config)
        self.__remove_leftovers()
        server_config = wireguard.server_config(
            settings, keys.server_private_key, keys.client_public_keys()
        )
        user_data = cloud_init.render_user_data(
            wireguard_config=server_config,
            ssh_public_key=ssh_key,
            idle_timeout_seconds=settings.idle_timeout_seconds,
        )
        since = self.__timing.now()
        with _private_file(user_data) as user_data_path:
            placement = self.__place(request.zones, settings, user_data_path)
        config = replace(config, endpoint_ip=placement.ip)
        self.__configs.save(config)
        self.__wait_ready(placement.instance.instance_id, since)
        return _result(config, keys, placement.instance.zone_id, request.qr_codes)

    def __ssh_key(self, request: UpRequest) -> str | None:
        path = request.ssh_key
        if path is None:
            return None
        if request.ssh_key_optional and not path.exists():
            self.__say(f"no SSH public key at {path}; the server gets no SSH user")
            return None
        key = load_ssh_public_key(path)
        cloud_init.check_ssh_public_key(key)
        return key

    def __remove_leftovers(self) -> None:
        address = self.__cloud.address()
        disk = self.__cloud.disk()
        if address is not None and not is_managed(address.labels):
            raise ForeignResourceError(STATIC_IP)
        if disk is not None and not is_managed(disk.labels):
            raise ForeignResourceError(DISK)
        if address is not None:
            self.__say(f"deleting static IP {address.ip} left by an earlier attempt")
            self.__cloud.delete_address(address.address_id)
        if disk is not None:
            self.__say(f"deleting disk {disk.name} left by an earlier attempt")
            self.__cloud.delete_disk(disk.disk_id)

    def __place(
        self, order: Sequence[str], settings: Settings, user_data: Path
    ) -> _Placement:
        network = self.__cloud.network(NETWORK_NAME)
        if network is None:
            msg = f"the folder has no network named {NETWORK_NAME!r} to put the VM in"
            raise YcVpnError(msg)
        subnets = self.__cloud.subnets(network.network_id)
        plan = plan_zones(
            order,
            self.__cloud.zones(),
            self.__quotas(),
            {subnet.zone_id for subnet in subnets},
        )
        rejections = list(plan.rejections)
        for rejection in plan.rejections:
            self.__say(f"{rejection.zone}: skipped: {rejection.reason}")
        for zone in plan.candidates:
            self.__say(f"{zone}: creating {NAME}")
            try:
                return self.__attempt(zone, network, settings, user_data)
            except ZoneRejectedError as err:
                self.__say(f"{zone}: refused: {err.reason}")
                rejections.append(Rejection(zone, err.reason))
        raise _no_zone_error(rejections)

    def __quotas(self) -> Mapping[str, Quota] | None:
        try:
            return self.__cloud.quotas(self.__cloud.cloud_id(self.__cloud.folder_id()))
        except YcVpnError as err:
            self.__say(f"quotas unavailable ({err}); trying every zone")
            return None

    def __attempt(
        self, zone: str, network: Network, settings: Settings, user_data: Path
    ) -> _Placement:
        undo: list[_UndoStep] = []
        try:
            subnet = self.__subnet_for(zone, network, settings, undo)
            address = self.__cloud.create_address(zone)
            undo.append(
                (
                    f"static IP {address.ip}",
                    partial(self.__cloud.delete_address, address.address_id),
                )
            )
            ip = _static_ip(address)
            instance = self.__cloud.create_instance(
                zone, subnet.subnet_id, ip, user_data
            )
        except YcError as err:
            self.__undo(zone, undo)
            if err.code in REJECTING_CODES:
                raise ZoneRejectedError(zone, err.reason) from err
            raise
        except BaseException:
            self.__undo(zone, undo)
            raise
        self.__label_disk()
        self.__say(f"{zone}: created {NAME} with static IP {ip}")
        return _Placement(instance, ip)

    def __subnet_for(
        self, zone: str, network: Network, settings: Settings, undo: list[_UndoStep]
    ) -> Subnet:
        subnets = self.__cloud.subnets(network.network_id)
        existing = next((item for item in subnets if item.zone_id == zone), None)
        if existing is not None:
            return existing
        taken = [cidr for item in subnets for cidr in item.ranges]
        cidr = free_subnet([*taken, settings.network])
        if cidr is None:
            reason = f"no free /{SUBNET_PREFIX} left in {SUBNET_POOL}"
            raise ZoneRejectedError(zone, reason)
        subnet = self.__cloud.create_subnet(zone, network.network_id, cidr)
        undo.append(
            (
                f"subnet {subnet.name}",
                partial(self.__cloud.delete_subnet, subnet.subnet_id),
            )
        )
        self.__say(f"{zone}: created subnet {subnet.name} ({cidr})")
        return subnet

    def __undo(self, zone: str, undo: Sequence[_UndoStep]) -> None:
        # No instance or disk of this name existed before the attempt: any found is its.
        steps: list[_UndoStep] = []
        try:
            instance = self.__cloud.instance()
            disk = self.__cloud.disk()
        except YcVpnError as err:
            self.__say(f"{zone}: cannot check for a half-created {NAME}: {err}")
        else:
            if instance is not None:
                steps.append(
                    (
                        f"instance {NAME}",
                        partial(self.__cloud.delete_instance, instance.instance_id),
                    )
                )
            if disk is not None:
                steps.append(
                    (f"disk {NAME}", partial(self.__cloud.delete_disk, disk.disk_id))
                )
        for description, step in [*steps, *reversed(undo)]:
            try:
                step()
            except YcVpnError as err:
                self.__say(
                    f"{zone}: could not delete {description}: {err}; "
                    "delete it in the console"
                )
            else:
                self.__say(f"{zone}: deleted {description}")

    def __label_disk(self) -> None:
        try:
            disk = self.__cloud.disk()
            if disk is not None:
                self.__cloud.label_disk(disk.disk_id)
        except YcVpnError as err:
            self.__say(f"could not label disk {NAME}: {err}")

    def __wait_ready(self, instance_id: str, since: datetime | None) -> None:
        timeout = self.__timing.ready_timeout
        self.__say(
            f"waiting up to {timeout / 60:g} min for the server to report "
            "that WireGuard is up"
        )
        deadline = self.__timing.monotonic() + timeout
        last_error = ""
        finished_unreported = False
        while True:
            try:
                output = self.__cloud.serial_output(instance_id)
            except YcError as err:
                last_error = f" (last error: {err.reason})"
            else:
                report = cloud_init.boot_report(output, since)
                if report is not None and report.ready:
                    self.__say("WireGuard is up")
                    return
                if report is not None:
                    msg = (
                        f"the server booted but WireGuard is not up: {report.reason}; "
                        f"see `yc compute instance get-serial-port-output {NAME}`"
                    )
                    raise ServerFailedError(msg)
                if cloud_init.boot_finished(output, since):
                    # One more poll, in case the report is written just after.
                    if finished_unreported:
                        msg = (
                            "the server finished booting without reporting whether "
                            "WireGuard is up; see "
                            f"`yc compute instance get-serial-port-output {NAME}`"
                        )
                        raise ServerFailedError(msg)
                    finished_unreported = True
            if self.__timing.monotonic() >= deadline:
                msg = (
                    f"the server did not report within {timeout / 60:g} min"
                    f"{last_error}; it may still be booting: check "
                    f"`yc compute instance get-serial-port-output {NAME}`"
                )
                raise YcVpnError(msg)
            self.__timing.sleep(self.__timing.ready_poll)


def _result(config: Config, keys: wireguard.Keys, zone: str, qr_codes: int) -> UpResult:
    clients = config.settings.clients
    return UpResult(
        zone=zone,
        endpoint=f"{config.endpoint_ip}:{config.settings.port}",
        clients=clients,
        client_configs=tuple(
            client_config(config, keys, number) for number in range(1, qr_codes + 1)
        ),
        qr_codes=qr_codes,
    )


def _check_qr_codes(qr_codes: int, settings: Settings) -> None:
    if not 0 <= qr_codes <= settings.clients:
        msg = f"--qr {qr_codes} is outside 0-{settings.clients}, the number of clients"
        raise YcVpnError(msg)


def _no_zone_error(rejections: Sequence[Rejection]) -> YcVpnError:
    lines = "\n".join(f"  {item.zone}: {item.reason}" for item in rejections)
    msg = (
        f"no zone could host {NAME}:\n{lines}\n"
        "pick other zones with --zones, or raise the quotas in the cloud console"
    )
    return YcVpnError(msg)


@contextmanager
def _private_file(content: str) -> Generator[Path]:
    descriptor, name = tempfile.mkstemp(prefix="yc-vpn-", suffix=".user-data")
    path = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            _ = stream.write(content)
        yield path
    finally:
        path.unlink(missing_ok=True)
