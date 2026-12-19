"""The settings a deployment is created with and keeps until it is destroyed.

The port, the tunnel network, the number of clients, the DNS server and the
idle timeout are baked into the server's cloud-init user data, which runs once
per instance, so they cannot change on an existing deployment.
"""

import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_address
from typing import Final

from mechane_yc_vpn.errors import YcVpnError

DEFAULT_PORT: Final = 43517
DEFAULT_NETWORK_PREFIX: Final = "192.168.55"
DEFAULT_CLIENTS: Final = 3
DEFAULT_DNS: Final = "77.88.8.8"
SECONDS_PER_MINUTE: Final = 60
SECONDS_PER_HOUR: Final = 60 * SECONDS_PER_MINUTE
DEFAULT_IDLE_TIMEOUT_SECONDS: Final = 2 * SECONDS_PER_HOUR
# The server checks for idleness every five minutes, so a shorter limit means nothing.
MIN_IDLE_TIMEOUT_SECONDS: Final = 5 * SECONDS_PER_MINUTE

MAX_PORT: Final = 65535
# The server takes .1 and client n takes .(n + 1); .255 is the broadcast address.
MAX_CLIENTS: Final = 253

_DURATION: Final = re.compile(r"(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?(?:(?P<s>\d+)s)?")


class SettingsError(YcVpnError):
    pass


def parse_duration(text: str) -> int:
    if text.strip() == "0":
        return 0
    match = _DURATION.fullmatch(text.strip())
    if match is None or not any(match.groups()):
        msg = f"duration {text!r} is not like 45m, 2h or 1h30m (0 turns it off)"
        raise SettingsError(msg)
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * SECONDS_PER_HOUR + minutes * SECONDS_PER_MINUTE + seconds


def format_duration(seconds: int) -> str:
    if seconds == 0:
        return "never"
    if seconds < 0:
        return f"{seconds}s"
    hours, rest = divmod(seconds, SECONDS_PER_HOUR)
    minutes, rest = divmod(rest, SECONDS_PER_MINUTE)
    parts = (f"{hours}h" if hours else "", f"{minutes}m" if minutes else "")
    return "".join(parts) + (f"{rest}s" if rest else "")


def _check_network_prefix(prefix: str) -> None:
    try:
        network = IPv4Network(f"{prefix}.0/24")
    except ValueError as err:
        msg = f"network prefix {prefix!r} is not three IPv4 octets such as 192.168.55"
        raise SettingsError(msg) from err
    if not network.is_private:
        msg = f"network prefix {prefix} is not in a private IPv4 range"
        raise SettingsError(msg)


@dataclass(frozen=True)
class Settings:
    port: int = DEFAULT_PORT
    network_prefix: str = DEFAULT_NETWORK_PREFIX
    clients: int = DEFAULT_CLIENTS
    dns: str = DEFAULT_DNS
    idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not 1 <= self.port <= MAX_PORT:
            msg = f"port {self.port} is outside 1-{MAX_PORT}"
            raise SettingsError(msg)
        if not 1 <= self.clients <= MAX_CLIENTS:
            msg = f"client count {self.clients} is outside 1-{MAX_CLIENTS}"
            raise SettingsError(msg)
        if self.idle_timeout_seconds != 0 and (
            self.idle_timeout_seconds < MIN_IDLE_TIMEOUT_SECONDS
        ):
            msg = (
                f"idle timeout {format_duration(self.idle_timeout_seconds)} is "
                f"neither 0 nor at least {format_duration(MIN_IDLE_TIMEOUT_SECONDS)}"
            )
            raise SettingsError(msg)
        _check_network_prefix(self.network_prefix)
        try:
            _ = ip_address(self.dns)
        except ValueError as err:
            msg = f"DNS server {self.dns!r} is not an IP address"
            raise SettingsError(msg) from err

    @property
    def network(self) -> IPv4Network:
        return IPv4Network(f"{self.network_prefix}.0/24")

    def server_address(self) -> IPv4Address:
        return IPv4Address(f"{self.network_prefix}.1")

    def client_address(self, number: int) -> IPv4Address:
        return IPv4Address(f"{self.network_prefix}.{number + 1}")


@dataclass(frozen=True)
class SettingsOverrides:
    port: int | None = None
    network_prefix: str | None = None
    clients: int | None = None
    dns: str | None = None
    idle_timeout_seconds: int | None = None

    def apply(self, base: Settings) -> Settings:
        return Settings(
            port=base.port if self.port is None else self.port,
            network_prefix=base.network_prefix
            if self.network_prefix is None
            else self.network_prefix,
            clients=base.clients if self.clients is None else self.clients,
            dns=base.dns if self.dns is None else self.dns,
            idle_timeout_seconds=base.idle_timeout_seconds
            if self.idle_timeout_seconds is None
            else self.idle_timeout_seconds,
        )

    def conflicts(self, deployed: Settings) -> tuple[str, ...]:
        requested = self.apply(deployed)
        changes = (
            ("port", str(deployed.port), str(requested.port)),
            ("network prefix", deployed.network_prefix, requested.network_prefix),
            ("clients", str(deployed.clients), str(requested.clients)),
            ("DNS", deployed.dns, requested.dns),
            (
                "idle timeout",
                format_duration(deployed.idle_timeout_seconds),
                format_duration(requested.idle_timeout_seconds),
            ),
        )
        return tuple(
            f"{name}: deployed {old}, requested {new}"
            for name, old, new in changes
            if old != new
        )
