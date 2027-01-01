"""Key derivation from the master key and the server and client config files."""

import base64

import pytest

from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.wireguard import (
    WireGuardKeyError,
    client_config,
    derive_keys,
    public_key,
    server_config,
)

MASTER = base64.b64encode(bytes(range(32))).decode()
OTHER_MASTER = base64.b64encode(bytes(range(1, 33))).decode()

type Section = tuple[str, dict[str, str]]


def sections(text: str) -> list[Section]:
    parsed: list[Section] = []
    for line in text.splitlines():
        if line.startswith("[") and line.endswith("]"):
            parsed.append((line[1:-1], {}))
        elif line:
            key, _, value = line.partition(" = ")
            parsed[-1][1][key] = value
    return parsed


def test_derive_keys_gives_distinct_keys_with_valid_public_keys() -> None:
    keys = derive_keys(MASTER, 3)

    every = (keys.server_private_key, *keys.client_private_keys)
    assert keys == derive_keys(MASTER, 3)
    assert len(keys.client_private_keys) == 3
    assert len(set(every)) == 4
    publics = [public_key(private) for private in every]
    assert len(set(publics)) == 4
    for public in publics:
        assert len(public) == 44
        assert len(base64.b64decode(public, validate=True)) == 32


def test_derive_keys_for_more_clients_keeps_the_earlier_keys() -> None:
    fewer = derive_keys(MASTER, 3)
    more = derive_keys(MASTER, 5)

    assert more.server_private_key == fewer.server_private_key
    assert more.client_private_keys[:3] == fewer.client_private_keys
    assert len(more.client_private_keys) == 5


def test_a_different_master_key_gives_different_keys() -> None:
    keys = derive_keys(MASTER, 3)
    other = derive_keys(OTHER_MASTER, 3)

    assert other.server_private_key != keys.server_private_key
    assert set(other.client_private_keys).isdisjoint(keys.client_private_keys)


@pytest.mark.parametrize(
    ("master_key", "message"),
    [
        pytest.param("not base64!", "is not base64", id="not base64"),
        pytest.param(
            base64.b64encode(bytes(31)).decode(), "is 31 bytes, not 32", id="31 bytes"
        ),
    ],
)
def test_derive_keys_rejects_a_master_key_that_is_not_32_base64_bytes(
    master_key: str, message: str
) -> None:
    with pytest.raises(WireGuardKeyError, match=message):
        _ = derive_keys(master_key, 3)


def test_server_config_has_one_peer_per_client_at_its_address() -> None:
    settings = Settings(port=51820, network_prefix="10.77.0", clients=3)
    keys = derive_keys(MASTER, 3)

    text = server_config(settings, keys.server_private_key, keys.client_public_keys())

    (name, interface), *peers = sections(text)
    assert name == "Interface"
    assert interface["PrivateKey"] == keys.server_private_key
    assert interface["ListenPort"] == "51820"
    assert interface["Address"] == "10.77.0.1/24"
    assert peers == [
        (
            "Peer",
            {
                "PublicKey": public_key(keys.client_private_keys[number - 1]),
                "AllowedIPs": f"10.77.0.{number + 1}/32",
            },
        )
        for number in (1, 2, 3)
    ]


@pytest.mark.parametrize(
    ("prefix", "network"),
    [("192.168.55", "192.168.55.0/24"), ("10.9.8", "10.9.8.0/24")],
)
def test_server_config_masquerades_the_tunnel_network_with_only_iptables(
    prefix: str, network: str
) -> None:
    keys = derive_keys(MASTER, 1)

    text = server_config(
        Settings(clients=1, network_prefix=prefix),
        keys.server_private_key,
        keys.client_public_keys(),
    )

    interface = sections(text)[0][1]
    for hook, action in (("PostUp", "-A"), ("PostDown", "-D")):
        assert interface[hook].endswith(
            f"iptables -t nat {action} POSTROUTING -s {network} ! -o %i -j MASQUERADE"
        )
        commands = interface[hook].split("; ")
        assert [command.split()[0] for command in commands] == ["iptables"] * 3
        assert f"iptables {action} FORWARD -i %i -j ACCEPT" in commands
        assert f"iptables {action} FORWARD -o %i -j ACCEPT" in commands
        assert not {"sed", "head"} & set(interface[hook].replace(";", " ").split())
    assert "$" not in text


def test_client_config_sends_everything_to_the_endpoint() -> None:
    keys = derive_keys(MASTER, 3)

    text = client_config(
        Settings(),
        2,
        keys.client_private_keys[1],
        keys.server_public_key,
        "203.0.113.7",
    )

    assert sections(text) == [
        (
            "Interface",
            {
                "PrivateKey": keys.client_private_keys[1],
                "Address": "192.168.55.3/24",
                "DNS": "77.88.8.8",
            },
        ),
        (
            "Peer",
            {
                "PublicKey": keys.server_public_key,
                "AllowedIPs": "0.0.0.0/0, ::/0",
                "Endpoint": "203.0.113.7:43517",
                "PersistentKeepalive": "25",
            },
        ),
    ]
