"""The remembered, non-secret part of a deployment: store choice, settings, endpoint.

It lives in ``config.json`` in the yc-vpn directory of the XDG config home
(``$XDG_CONFIG_HOME``, else ``~/.config``); the directory is ``0700`` and the
file ``0600``, and the file is replaced atomically. The keys are not in it:
they are derived from the master key held in the chosen secret store.

The file is the protobuf JSON form of ``mechane.yc_vpn.config.v1.Config``.
Its version is read on its own first, so a file of another version is named as
such even when the rest of it would not parse as version 1.
"""

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from google.protobuf.json_format import ParseError

from mechane.yc_vpn.config.v1 import config_pb2
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import InvalidJsonError, load_json, parse_object, to_json
from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.stores import StoreChoice, parse_store_kind
from mechane_yc_vpn.yc import JsonValue

_CONFIG_VERSION: Final = 1
_CONFIG_FILE: Final = "config.json"
_APPLICATION_DIRECTORY: Final = "yc-vpn"
_DIRECTORY_MODE: Final = 0o700
_FILE_MODE: Final = 0o600
_SETTINGS_FIELDS: Final = (
    "port",
    "network_prefix",
    "clients",
    "dns",
    "idle_timeout_seconds",
)


class ConfigError(YcVpnError):
    pass


@dataclass(frozen=True)
class Config:
    store: StoreChoice
    settings: Settings
    endpoint_ip: str | None = None


def _config_message(config: Config) -> config_pb2.Config:
    store = config_pb2.Store(kind=config.store.kind)
    if config.store.kind == "openbao":
        store.mount = config.store.openbao_mount
        store.path = config.store.openbao_path
    settings = config.settings
    return config_pb2.Config(
        version=_CONFIG_VERSION,
        store=store,
        settings=config_pb2.Settings(
            port=settings.port,
            network_prefix=settings.network_prefix,
            clients=settings.clients,
            dns=settings.dns,
            idle_timeout_seconds=settings.idle_timeout_seconds,
        ),
        endpoint_ip=config.endpoint_ip,
    )


def parse_config(document: JsonValue) -> Config:
    try:
        header = parse_object(document, config_pb2.ConfigHeader())
    except ParseError as err:
        msg = "the file is not a yc-vpn config"
        raise ConfigError(msg) from err
    if not header.HasField("version"):
        msg = "the file is not a yc-vpn config"
        raise ConfigError(msg)
    version = header.version
    if version != _CONFIG_VERSION:
        msg = f"config version {version} is not supported by this yc-vpn"
        raise ConfigError(msg)
    try:
        message = parse_object(document, config_pb2.Config())
    except ParseError as err:
        msg = f"the file does not match the version {version} config: {err}"
        raise ConfigError(msg) from err
    if not message.HasField("store") or not message.HasField("settings"):
        msg = "the file is not a yc-vpn config"
        raise ConfigError(msg)
    return Config(
        store=_store_choice(message.store),
        settings=_settings(message.settings),
        endpoint_ip=message.endpoint_ip if message.HasField("endpoint_ip") else None,
    )


def _store_choice(store: config_pb2.Store) -> StoreChoice:
    if not store.kind:
        msg = "the store entry has no string kind"
        raise ConfigError(msg)
    kind = parse_store_kind(store.kind)
    if kind == "openbao" and store.HasField("mount") and store.HasField("path"):
        return StoreChoice(kind, openbao_mount=store.mount, openbao_path=store.path)
    return StoreChoice(kind)


def _settings(settings: config_pb2.Settings) -> Settings:
    if not all(settings.HasField(name) for name in _SETTINGS_FIELDS):
        msg = (
            "the settings need an integer port, clients and idle_timeout_seconds "
            "and a string network_prefix and dns"
        )
        raise ConfigError(msg)
    return Settings(
        port=settings.port,
        network_prefix=settings.network_prefix,
        clients=settings.clients,
        dns=settings.dns,
        idle_timeout_seconds=settings.idle_timeout_seconds,
    )


def default_config_directory() -> Path:
    # The XDG Base Directory spec makes a relative value invalid, to be ignored.
    configured = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    base = configured if configured.is_absolute() else Path.home() / ".config"
    return base / _APPLICATION_DIRECTORY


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
            document = load_json(text)
        except InvalidJsonError as err:
            msg = f"{path} is not valid JSON: {err}"
            raise ConfigError(msg) from err
        try:
            return parse_config(document)
        except YcVpnError as err:
            msg = f"{path}: {err}"
            raise ConfigError(msg) from err

    def save(self, config: Config) -> None:
        self.__write_private(
            self.path, to_json(_config_message(config), indent=2) + "\n"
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
