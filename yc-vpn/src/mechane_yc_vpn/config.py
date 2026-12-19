"""The remembered, non-secret part of a deployment: store choice, settings, endpoint.

It lives in ``~/.config/yc-vpn/config.json``; the directory is ``0700`` and the
file ``0600``, and the file is replaced atomically. The keys are not in it:
they are derived from the master key held in the chosen secret store.
"""

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.stores import StoreChoice, parse_store_kind
from mechane_yc_vpn.yc import JsonValue

_CONFIG_VERSION: Final = 1
_CONFIG_FILE: Final = "config.json"
_DIRECTORY_MODE: Final = 0o700
_FILE_MODE: Final = 0o600


class ConfigError(YcVpnError):
    pass


@dataclass(frozen=True)
class Config:
    store: StoreChoice
    settings: Settings
    endpoint_ip: str | None = None


def _config_document(config: Config) -> dict[str, JsonValue]:
    store: dict[str, JsonValue] = {"kind": config.store.kind}
    if config.store.kind == "openbao":
        store["mount"] = config.store.openbao_mount
        store["path"] = config.store.openbao_path
    settings = config.settings
    return {
        "version": _CONFIG_VERSION,
        "store": store,
        "settings": {
            "port": settings.port,
            "network_prefix": settings.network_prefix,
            "clients": settings.clients,
            "dns": settings.dns,
            "idle_timeout_seconds": settings.idle_timeout_seconds,
        },
        "endpoint_ip": config.endpoint_ip,
    }


def parse_config(document: JsonValue) -> Config:
    match document:
        case {"version": 1, "store": store, "settings": settings, **rest}:
            endpoint = rest.get("endpoint_ip")
            return Config(
                store=_parse_store(store),
                settings=_parse_settings(settings),
                endpoint_ip=endpoint if isinstance(endpoint, str) else None,
            )
        case {"version": int(version)}:
            msg = f"config version {version} is not supported by this yc-vpn"
            raise ConfigError(msg)
        case _:
            msg = "the file is not a yc-vpn config"
            raise ConfigError(msg)


def _parse_store(value: JsonValue) -> StoreChoice:
    match value:
        case {"kind": "openbao", "mount": str(mount), "path": str(path)}:
            return StoreChoice("openbao", openbao_mount=mount, openbao_path=path)
        case {"kind": str(kind)}:
            return StoreChoice(parse_store_kind(kind))
        case _:
            msg = "the store entry has no string kind"
            raise ConfigError(msg)


def _parse_settings(value: JsonValue) -> Settings:
    match value:
        case {
            "port": int(port),
            "network_prefix": str(network_prefix),
            "clients": int(clients),
            "dns": str(dns),
            "idle_timeout_seconds": int(idle_timeout_seconds),
        }:
            return Settings(
                port=port,
                network_prefix=network_prefix,
                clients=clients,
                dns=dns,
                idle_timeout_seconds=idle_timeout_seconds,
            )
        case _:
            msg = (
                "the settings need an integer port, clients and idle_timeout_seconds "
                "and a string network_prefix and dns"
            )
            raise ConfigError(msg)


def default_config_directory() -> Path:
    return Path.home() / ".config" / "yc-vpn"


class ConfigStore:
    def __init__(self, directory: Path) -> None:
        self.__directory = directory

    @property
    def directory(self) -> Path:
        return self.__directory

    @property
    def path(self) -> Path:
        return self.__directory / _CONFIG_FILE

    def exists(self) -> bool:
        return self.__directory.exists()

    def load(self) -> Config | None:
        path = self.path
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as err:
            msg = f"cannot read {path}: {err}"
            raise ConfigError(msg) from err
        try:
            document: JsonValue = json.loads(text)
        except json.JSONDecodeError as err:
            msg = f"{path} is not valid JSON: {err}"
            raise ConfigError(msg) from err
        try:
            return parse_config(document)
        except YcVpnError as err:
            msg = f"{path}: {err}"
            raise ConfigError(msg) from err

    def save(self, config: Config) -> None:
        self.__write_private(
            self.path, json.dumps(_config_document(config), indent=2) + "\n"
        )

    def remove(self) -> None:
        try:
            shutil.rmtree(self.__directory)
        except FileNotFoundError:
            return
        except OSError as err:
            msg = f"cannot remove {self.__directory}: {err}"
            raise ConfigError(msg) from err

    def __write_private(self, path: Path, content: str) -> None:
        try:
            self.__directory.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)
            self.__directory.chmod(_DIRECTORY_MODE)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    _ = stream.write(content)
                Path(temporary).chmod(_FILE_MODE)
                _ = Path(temporary).replace(path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as err:
            msg = f"cannot write {path}: {err}"
            raise ConfigError(msg) from err
