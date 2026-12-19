"""The remembered deployment: round trips, file permissions and rejected files."""

import json
import stat
from pathlib import Path

import pytest

from mechane_yc_vpn.config import Config, ConfigError, ConfigStore
from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.stores import StoreChoice
from mechane_yc_vpn.yc import JsonValue


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(Config(StoreChoice("keychain"), Settings()), id="keychain"),
        pytest.param(
            Config(
                StoreChoice("keyring"),
                Settings(port=51820, clients=5, dns="1.1.1.1", idle_timeout_seconds=0),
                endpoint_ip="203.0.113.7",
            ),
            id="keyring with endpoint",
        ),
        pytest.param(
            Config(
                StoreChoice(
                    "openbao", openbao_mount="kv/team", openbao_path="infra/yc-vpn"
                ),
                Settings(network_prefix="10.77.0", idle_timeout_seconds=2700),
            ),
            id="openbao",
        ),
        pytest.param(
            Config(
                StoreChoice("openbao", openbao_mount="kv", openbao_path="vpn"),
                Settings(),
                endpoint_ip="203.0.113.8",
            ),
            id="openbao with endpoint",
        ),
    ],
)
def test_save_then_load_gives_the_same_config(tmp_path: Path, config: Config) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")

    store.save(config)

    assert store.load() == config


@pytest.mark.parametrize("existing_mode", [None, 0o755], ids=["new", "existing 0755"])
def test_save_keeps_the_directory_and_file_private(
    tmp_path: Path, existing_mode: int | None
) -> None:
    directory = tmp_path / "yc-vpn"
    if existing_mode is not None:
        directory.mkdir()
        directory.chmod(existing_mode)
    store = ConfigStore(directory)

    store.save(Config(StoreChoice("keychain"), Settings()))

    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def valid_settings() -> dict[str, JsonValue]:
    return {
        "port": 43517,
        "network_prefix": "192.168.55",
        "clients": 3,
        "dns": "77.88.8.8",
        "idle_timeout_seconds": 7200,
    }


def without_idle_timeout() -> dict[str, JsonValue]:
    settings = valid_settings()
    del settings["idle_timeout_seconds"]
    return settings


def document(
    *,
    version: int = 1,
    store: JsonValue = None,
    settings: JsonValue = None,
) -> dict[str, JsonValue]:
    return {
        "version": version,
        "store": {"kind": "keychain"} if store is None else store,
        "settings": valid_settings() if settings is None else settings,
        "endpoint_ip": None,
    }


def write_document(store: ConfigStore, content: JsonValue) -> None:
    store.directory.mkdir(parents=True)
    _ = store.path.write_text(json.dumps(content), encoding="utf-8")


def test_the_valid_document_the_rejections_start_from_loads(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, document())

    assert store.load() == Config(StoreChoice("keychain"), Settings())


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        pytest.param(document(version=2), "config version 2", id="version 2"),
        pytest.param(
            document(settings=without_idle_timeout()),
            "idle_timeout_seconds",
            id="no idle timeout",
        ),
        pytest.param(
            document(store={"kind": "vault"}), "store 'vault'", id="unknown store"
        ),
        pytest.param(
            document(store={"kind": "openbao", "mount": "secret", "path": "../escape"}),
            "'../escape' is not slash-separated names",
            id="openbao path",
        ),
    ],
)
def test_load_rejects_a_file_naming_the_file(
    tmp_path: Path, content: JsonValue, reason: str
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, content)

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value).startswith(f"{store.path}: ")
    assert reason in str(caught.value)


def test_remove_without_a_directory_does_nothing(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "absent")

    store.remove()

    assert not store.directory.exists()
