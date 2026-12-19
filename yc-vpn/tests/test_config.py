"""The remembered deployment: round trips, file permissions and rejected files."""

import json
import stat
from pathlib import Path

import pytest

from mechane_yc_vpn.config import (
    Config,
    ConfigError,
    ConfigStore,
    default_config_directory,
)
from mechane_yc_vpn.messages import JsonValue
from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.stores import StoreChoice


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


def test_the_config_directory_is_yc_vpn_in_an_absolute_xdg_config_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    assert default_config_directory() == tmp_path / "xdg" / "yc-vpn"


def test_the_config_directory_without_xdg_config_home_is_under_dot_config(
    home_dir: Path,
) -> None:
    assert default_config_directory() == home_dir / ".config" / "yc-vpn"


@pytest.mark.parametrize(
    "configured",
    [
        pytest.param("", id="empty"),
        pytest.param("cfg", id="relative"),
        pytest.param("./cfg", id="dot relative"),
        pytest.param("~/cfg", id="tilde not expanded"),
    ],
)
def test_an_xdg_config_home_that_is_not_absolute_is_ignored(
    monkeypatch: pytest.MonkeyPatch, home_dir: Path, configured: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", configured)

    assert default_config_directory() == home_dir / ".config" / "yc-vpn"


FILE_OF_THE_PREVIOUS_VERSION = """\
{
  "version": 1,
  "store": {
    "kind": "openbao",
    "mount": "kv/team",
    "path": "infra/yc-vpn"
  },
  "settings": {
    "port": 43517,
    "network_prefix": "192.168.55",
    "clients": 3,
    "dns": "77.88.8.8",
    "idle_timeout_seconds": 0
  },
  "endpoint_ip": %s
}
"""


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        pytest.param("null", None, id="null endpoint"),
        pytest.param('"203.0.113.7"', "203.0.113.7", id="endpoint"),
    ],
)
def test_a_version_1_file_as_the_previous_code_wrote_it_loads(
    tmp_path: Path, endpoint: str, expected: str | None
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    store.directory.mkdir()
    _ = store.path.write_text(FILE_OF_THE_PREVIOUS_VERSION % endpoint, encoding="utf-8")

    assert store.load() == Config(
        StoreChoice("openbao", openbao_mount="kv/team", openbao_path="infra/yc-vpn"),
        Settings(
            port=43517,
            network_prefix="192.168.55",
            clients=3,
            dns="77.88.8.8",
            idle_timeout_seconds=0,
        ),
        endpoint_ip=expected,
    )


def test_a_file_with_keys_this_version_does_not_know_still_loads(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    content = document(store={"kind": "keychain", "comment": "mine"})
    content["added_later"] = {"nested": [1, None]}
    write_document(store, content)

    assert store.load() == Config(StoreChoice("keychain"), Settings())


def read_saved(store: ConfigStore) -> JsonValue:
    saved: JsonValue = json.loads(store.path.read_text(encoding="utf-8"))
    return saved


def test_a_saved_file_has_the_keys_and_integers_of_a_version_1_file(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    settings = Settings(
        port=51820,
        network_prefix="10.77.0",
        clients=5,
        dns="1.1.1.1",
        idle_timeout_seconds=0,
    )

    store.save(Config(StoreChoice("keychain"), settings))

    assert read_saved(store) == {
        "version": 1,
        "store": {"kind": "keychain"},
        "settings": {
            "port": 51820,
            "network_prefix": "10.77.0",
            "clients": 5,
            "dns": "1.1.1.1",
            "idle_timeout_seconds": 0,
        },
    }
    text = store.path.read_text(encoding="utf-8")
    assert '"port": 51820,' in text
    assert '"clients": 5,' in text
    assert '"idle_timeout_seconds": 0\n' in text
    assert text.endswith("}\n")


def test_a_saved_openbao_file_with_an_endpoint_names_every_key(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    choice = StoreChoice("openbao", openbao_mount="kv", openbao_path="vpn")

    store.save(Config(choice, Settings(), endpoint_ip="203.0.113.7"))

    saved = read_saved(store)
    assert isinstance(saved, dict)
    assert saved["store"] == {"kind": "openbao", "mount": "kv", "path": "vpn"}
    assert saved["endpoint_ip"] == "203.0.113.7"


def test_a_saved_file_without_an_endpoint_has_no_endpoint_key(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")

    store.save(Config(StoreChoice("keychain"), Settings()))

    saved = read_saved(store)
    assert isinstance(saved, dict)
    assert "endpoint_ip" not in saved


def test_the_idle_timeout_of_zero_is_written_and_read_back_as_zero(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    config = Config(StoreChoice("keychain"), Settings(idle_timeout_seconds=0))

    store.save(config)

    saved = read_saved(store)
    assert isinstance(saved, dict)
    assert saved["settings"] == {**valid_settings(), "idle_timeout_seconds": 0}
    assert store.load() == config


def test_a_store_kind_in_another_case_keeps_the_openbao_mount_and_path(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(
        store, document(store={"kind": "OpenBao", "mount": "kv", "path": "vpn"})
    )

    assert store.load() == Config(
        StoreChoice("openbao", openbao_mount="kv", openbao_path="vpn"), Settings()
    )


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        pytest.param({"kind": "openbao"}, StoreChoice("openbao"), id="neither"),
        pytest.param(
            {"kind": "openbao", "mount": "kv"}, StoreChoice("openbao"), id="mount only"
        ),
        pytest.param(
            {"kind": "openbao", "path": "vpn"}, StoreChoice("openbao"), id="path only"
        ),
        pytest.param(
            {"kind": "keychain", "mount": "kv", "path": "vpn"},
            StoreChoice("keychain"),
            id="not openbao",
        ),
    ],
)
def test_a_store_entry_without_both_openbao_keys_gets_the_defaults(
    tmp_path: Path, entry: JsonValue, expected: StoreChoice
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, document(store=entry))

    assert store.load() == Config(expected, Settings())


def test_a_version_2_file_is_named_as_such_whatever_the_rest_looks_like(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, {"version": 2, "store": ["a", "list"], "settings": "text"})

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value) == (
        f"{store.path}: config version 2 is not supported by this yc-vpn"
    )


@pytest.mark.parametrize(
    ("original", "duplicated"),
    [
        pytest.param('"version": 1', '"version": 2, "version": 1', id="version"),
        pytest.param('"port": 43517', '"port": 51820, "port": 43517', id="port"),
        pytest.param(
            '"kind": "keychain"', '"kind": "keyring", "kind": "keychain"', id="kind"
        ),
    ],
)
def test_a_file_that_repeats_a_key_is_refused(
    tmp_path: Path, original: str, duplicated: str
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    valid = json.dumps(document())
    assert original in valid
    store.directory.mkdir(parents=True)
    _ = store.path.write_text(valid.replace(original, duplicated), encoding="utf-8")

    with pytest.raises(ConfigError):
        _ = store.load()


def test_a_repeated_key_nested_in_the_settings_is_refused_naming_the_key(
    tmp_path: Path,
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    valid = json.dumps(document())
    original = '"dns": "77.88.8.8"'
    assert original in valid
    store.directory.mkdir(parents=True)
    _ = store.path.write_text(
        valid.replace(original, '"dns": "1.1.1.1", "dns": "77.88.8.8"'),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    message = str(caught.value)
    assert message.startswith(f"{store.path} is not valid JSON: ")
    assert "'dns'" in message


@pytest.mark.parametrize("version", [0, 3], ids=str)
def test_another_small_version_is_named_as_unsupported(
    tmp_path: Path, version: int
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, document(version=version))

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value) == (
        f"{store.path}: config version {version} is not supported by this yc-vpn"
    )


@pytest.mark.parametrize("version", [-1, 2**32], ids=["negative", "beyond 32 bits"])
def test_a_version_outside_the_unsigned_32_bit_range_is_named_as_unsupported(
    tmp_path: Path, version: int
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, document(version=version))

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value) == (
        f"{store.path}: config version {version} is not supported by this yc-vpn"
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param({"store": {"kind": "keychain"}}, id="no version"),
        pytest.param({"version": None, "store": {"kind": "keychain"}}, id="null"),
        pytest.param({}, id="empty object"),
        pytest.param(["version", 1], id="array"),
        pytest.param("version 1", id="string"),
        pytest.param(None, id="null document"),
        pytest.param({"version": "one"}, id="version not a number"),
        pytest.param({"version": 1.5}, id="version a fraction"),
        pytest.param({"version": True}, id="version a boolean"),
    ],
)
def test_a_file_without_a_numeric_version_is_not_a_yc_vpn_config(
    tmp_path: Path, content: JsonValue
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, content)

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value) == f"{store.path}: the file is not a yc-vpn config"


@pytest.mark.parametrize(
    "content",
    [
        pytest.param({"version": 1, "settings": valid_settings()}, id="no store"),
        pytest.param({"version": 1, "store": {"kind": "keychain"}}, id="no settings"),
        pytest.param(document(store={"kind": ""}), id="empty kind"),
        pytest.param(document(store={}), id="no kind"),
        pytest.param(document(store={"kind": 5}), id="kind a number"),
    ],
)
def test_a_version_1_file_missing_a_part_is_rejected_naming_the_file(
    tmp_path: Path, content: JsonValue
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, content)

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value).startswith(f"{store.path}: ")


def settings_with(**changes: JsonValue) -> dict[str, JsonValue]:
    return {**valid_settings(), **changes}


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(settings_with(port="x"), id="port a word"),
        pytest.param(settings_with(port=True), id="port a boolean"),
        pytest.param(settings_with(port=1.5), id="port a fraction"),
        pytest.param(settings_with(port=2**40), id="port beyond 32 bits"),
        pytest.param(settings_with(clients="many"), id="clients a word"),
        pytest.param(settings_with(dns=53), id="dns a number"),
        pytest.param(settings_with(network_prefix=["192"]), id="prefix a list"),
        pytest.param(settings_with(idle_timeout_seconds=None), id="idle null"),
        pytest.param("a string", id="settings a string"),
        pytest.param([1, 2], id="settings a list"),
    ],
)
def test_a_version_1_file_with_settings_of_the_wrong_type_is_rejected(
    tmp_path: Path, settings: JsonValue
) -> None:
    store = ConfigStore(tmp_path / "yc-vpn")
    write_document(store, document(settings=settings))

    with pytest.raises(ConfigError) as caught:
        _ = store.load()

    assert str(caught.value).startswith(f"{store.path}: ")
