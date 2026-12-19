"""WireGuard keys and the configuration files of the server and its clients.

Every private key is derived with HKDF-SHA256 from one random 32-byte master
key, so the secret store holds a single short value whatever the number of
clients, and a client added later gets its key without touching the others.
Keys are X25519 in WireGuard's base64 form, computed locally so that the laptop
needs no ``wg`` binary.
"""

import base64
import binascii
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.settings import Settings

KEY_BYTES: Final = 32
_DERIVATION_CONTEXT: Final = "yc-vpn wireguard"
CLIENT_ALLOWED_IPS: Final = "0.0.0.0/0, ::/0"
CLIENT_KEEPALIVE_SECONDS: Final = 25
INTERFACE: Final = "wg0"

# wg-quick runs these through bash; the uplink is whatever carries the default route.
_UPLINK: Final = (
    "$(ip -4 route show default | sed -n 's/.* dev \\([^ ]*\\).*/\\1/p' | head -n 1)"
)
_POST_UP: Final = (
    "iptables -A FORWARD -i %i -j ACCEPT; "
    "iptables -A FORWARD -o %i -j ACCEPT; "
    f'iptables -t nat -A POSTROUTING -o "{_UPLINK}" -j MASQUERADE'
)
_POST_DOWN: Final = (
    "iptables -D FORWARD -i %i -j ACCEPT; "
    "iptables -D FORWARD -o %i -j ACCEPT; "
    f'iptables -t nat -D POSTROUTING -o "{_UPLINK}" -j MASQUERADE'
)


class WireGuardKeyError(YcVpnError):
    pass


@dataclass(frozen=True)
class Keys:
    server_private_key: str
    client_private_keys: tuple[str, ...]

    @property
    def server_public_key(self) -> str:
        return public_key(self.server_private_key)

    def client_public_keys(self) -> tuple[str, ...]:
        return tuple(public_key(key) for key in self.client_private_keys)


def generate_master_key() -> str:
    return base64.b64encode(secrets.token_bytes(KEY_BYTES)).decode()


def _decode_key(text: str, what: str) -> bytes:
    try:
        raw = base64.b64decode(text, validate=True)
    except binascii.Error as err:
        msg = f"the {what} is not base64"
        raise WireGuardKeyError(msg) from err
    if len(raw) != KEY_BYTES:
        msg = f"the {what} is {len(raw)} bytes, not {KEY_BYTES}"
        raise WireGuardKeyError(msg)
    return raw


def check_master_key(master_key: str) -> None:
    _ = _decode_key(master_key, "stored master key")


def _derive_private_key(master: bytes, label: str) -> str:
    raw = HKDF(
        algorithm=SHA256(),
        length=KEY_BYTES,
        salt=None,
        info=f"{_DERIVATION_CONTEXT} {label}".encode(),
    ).derive(master)
    return base64.b64encode(raw).decode()


def derive_keys(master_key: str, clients: int) -> Keys:
    master = _decode_key(master_key, "stored master key")
    return Keys(
        server_private_key=_derive_private_key(master, "server"),
        client_private_keys=tuple(
            _derive_private_key(master, f"client {number}")
            for number in range(1, clients + 1)
        ),
    )


def public_key(private_key: str) -> str:
    raw = _decode_key(private_key, "WireGuard private key")
    public = X25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw()
    return base64.b64encode(public).decode()


def server_config(
    settings: Settings, server_private_key: str, client_public_keys: Sequence[str]
) -> str:
    lines = [
        "[Interface]",
        f"PrivateKey = {server_private_key}",
        f"ListenPort = {settings.port}",
        f"Address = {settings.server_address()}/{settings.network.prefixlen}",
        f"PostUp = {_POST_UP}",
        f"PostDown = {_POST_DOWN}",
    ]
    for number, client_key in enumerate(client_public_keys, start=1):
        lines += [
            "",
            "[Peer]",
            f"PublicKey = {client_key}",
            f"AllowedIPs = {settings.client_address(number)}/32",
        ]
    return "\n".join(lines) + "\n"


def client_config(
    settings: Settings,
    number: int,
    client_private_key: str,
    server_public_key: str,
    endpoint_ip: str,
) -> str:
    lines = [
        "[Interface]",
        f"PrivateKey = {client_private_key}",
        f"Address = {settings.client_address(number)}/{settings.network.prefixlen}",
        f"DNS = {settings.dns}",
        "",
        "[Peer]",
        f"PublicKey = {server_public_key}",
        f"AllowedIPs = {CLIENT_ALLOWED_IPS}",
        f"Endpoint = {endpoint_ip}:{settings.port}",
        f"PersistentKeepalive = {CLIENT_KEEPALIVE_SECONDS}",
    ]
    return "\n".join(lines) + "\n"
