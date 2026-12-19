"""The command line: argument parsing, the store prompt, qr, move-keys and destroy.

``main`` runs with HOME and PATH in the test's temporary directory. Where a
command reaches the cloud, a stand-in ``yc`` on PATH answers the folder lookup
and ``Deployment`` is replaced by a double that records what it is asked.
``move-keys`` runs against in-memory secret stores, so no keychain, keyring or
OpenBao is touched.
"""

import base64
import io
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

import pytest

from mechane_yc_vpn import cli
from mechane_yc_vpn.config import Config, ConfigStore, default_config_directory
from mechane_yc_vpn.deployment import (
    DestroyPlan,
    Environment,
    StoreChoiceRequiredError,
    UpRequest,
    UpResult,
)
from mechane_yc_vpn.resources import Instance
from mechane_yc_vpn.settings import Settings
from mechane_yc_vpn.stores import StoreChoice, StoreError
from mechane_yc_vpn.wireguard import client_config, derive_keys

MASTER = base64.b64encode(bytes(range(32))).decode()
PROMPT = "where should yc-vpn keep its keys?"
PLAN = DestroyPlan(
    instance=Instance("instance-1", "yc-vpn", "ru-central1-a", "RUNNING"),
    disk=None,
    address=None,
    config=None,
    config_directory=None,
)


class TtyInput(io.StringIO):
    @override
    def isatty(self) -> bool:
        return True


@dataclass
class DeploymentDouble:
    requests: list[UpRequest] = field(default_factory=list)
    destroyed: list[DestroyPlan] = field(default_factory=list)

    def __call__(self, environment: Environment) -> "DeploymentDouble":
        _ = environment
        return self

    def up(self, request: UpRequest) -> UpResult:
        self.requests.append(request)
        if request.store is None:
            raise StoreChoiceRequiredError
        return UpResult("ru-central1-a", "203.0.113.7:43517", 3, (), 0)

    def destroy_plan(self) -> DestroyPlan:
        return PLAN

    def destroy(self, plan: DestroyPlan) -> None:
        self.destroyed.append(plan)


@pytest.fixture
def deployment(
    install: Callable[[str, str], Path], monkeypatch: pytest.MonkeyPatch
) -> DeploymentDouble:
    _ = install("yc", "echo b1gfolder\n")
    double = DeploymentDouble()
    monkeypatch.setattr(cli, "Deployment", double)
    return double


def test_qr_without_a_deployment_fails_before_looking_for_yc(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["qr", "1"]) == 1

    error = capsys.readouterr().err
    assert error.startswith("yc-vpn: error: no deployment is configured in ")
    assert "`yc`" not in error


def test_openbao_options_without_the_openbao_store_fail_before_looking_for_yc(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["up", "--openbao-path", "x"]) == 1

    assert capsys.readouterr().err == (
        "yc-vpn: error: --openbao-mount and --openbao-path need --store openbao\n"
    )


def test_up_without_a_store_and_without_a_terminal_asks_for_the_flag(
    deployment: DeploymentDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("keyring\n"))

    assert cli.main(["up"]) == 1

    assert "--store" in capsys.readouterr().err
    assert len(deployment.requests) == 1


def test_up_without_a_store_asks_on_a_terminal_and_retries(
    deployment: DeploymentDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", TtyInput("keyring\n"))

    assert cli.main(["up"]) == 0

    assert [request.store for request in deployment.requests] == [
        None,
        StoreChoice("keyring"),
    ]


def test_up_asks_again_after_an_answer_that_is_not_a_store(
    deployment: DeploymentDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", TtyInput("vault\n\nKeyring\n"))

    assert cli.main(["up"]) == 0

    assert capsys.readouterr().out.count(PROMPT) == 3
    assert deployment.requests[-1].store == StoreChoice("keyring")


def test_up_with_the_prompt_closed_asks_for_the_flag(
    deployment: DeploymentDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", TtyInput(""))

    assert cli.main(["up"]) == 1

    assert "--store" in capsys.readouterr().err
    assert len(deployment.requests) == 1


def test_qr_text_prints_the_client_config_exactly(
    install: Callable[[str, str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _ = install(
        "keyring",
        f'[ "$1" = get ] && [ "$2" = yc-vpn ] && echo {MASTER} && exit 0\nexit 1\n',
    )
    settings = Settings()
    ConfigStore(default_config_directory()).save(
        Config(StoreChoice("keyring"), settings, endpoint_ip="203.0.113.7")
    )
    keys = derive_keys(MASTER, settings.clients)

    assert cli.main(["qr", "2", "--text"]) == 0

    assert capsys.readouterr().out == client_config(
        settings, 2, keys.client_private_keys[1], keys.server_public_key, "203.0.113.7"
    )


def test_qr_text_reads_the_config_from_xdg_config_home(
    install: Callable[[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    home_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = install(
        "keyring",
        f'[ "$1" = get ] && [ "$2" = yc-vpn ] && echo {MASTER} && exit 0\nexit 1\n',
    )
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    settings = Settings()
    ConfigStore(xdg / "yc-vpn").save(
        Config(StoreChoice("keyring"), settings, endpoint_ip="203.0.113.7")
    )
    keys = derive_keys(MASTER, settings.clients)

    assert cli.main(["qr", "1", "--text"]) == 0

    assert capsys.readouterr().out == client_config(
        settings, 1, keys.client_private_keys[0], keys.server_public_key, "203.0.113.7"
    )
    assert not (home_dir / ".config").exists()


def test_qr_ignores_a_config_under_home_when_xdg_config_home_is_set(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    home_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ConfigStore(home_dir / ".config" / "yc-vpn").save(
        Config(StoreChoice("keyring"), Settings(), endpoint_ip="203.0.113.7")
    )
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))

    assert cli.main(["qr", "1", "--text"]) == 1

    assert capsys.readouterr().err.startswith(
        f"yc-vpn: error: no deployment is configured in {xdg / 'yc-vpn'}"
    )


def test_up_keeps_its_config_in_xdg_config_home(
    deployment: DeploymentDouble,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    environments: list[Environment] = []

    def capture(environment: Environment) -> DeploymentDouble:
        environments.append(environment)
        return deployment

    monkeypatch.setattr(cli, "Deployment", capture)

    assert cli.main(["up", "--store", "keyring"]) == 0

    [environment] = environments
    assert environment.configs.directory == xdg / "yc-vpn"


def test_zones_are_split_trimmed_and_deduplicated_in_order() -> None:
    arguments = cli.build_parser().parse_args(
        ["up", "--zones", "ru-central1-d, ru-central1-d,ru-central1-a"],
        namespace=cli.Arguments(),
    )

    assert arguments.zones == ("ru-central1-d", "ru-central1-a")


@pytest.mark.parametrize("port", ["-1", "abc"])
def test_a_port_that_is_not_a_whole_number_is_a_usage_error(port: str) -> None:
    with pytest.raises(SystemExit) as caught:
        _ = cli.main(["up", "--port", port])

    assert caught.value.code == 2


@dataclass
class MemoryStore:
    secrets: dict[tuple[str, ...], str]
    location: tuple[str, ...]

    def load(self) -> str | None:
        return self.secrets.get(self.location)

    def save(self, secret: str) -> None:
        self.secrets[self.location] = secret

    def delete(self) -> None:
        _ = self.secrets.pop(self.location, None)


@dataclass
class MemorySecrets:
    secrets: dict[tuple[str, ...], str] = field(default_factory=dict)
    opened: list[StoreChoice] = field(default_factory=list)

    def open(self, choice: StoreChoice, /) -> MemoryStore:
        self.opened.append(choice)
        return MemoryStore(self.secrets, choice.location)


@pytest.fixture
def memory_secrets(monkeypatch: pytest.MonkeyPatch) -> MemorySecrets:
    memory = MemorySecrets()
    monkeypatch.setattr(cli, "open_store", memory.open)
    return memory


@pytest.fixture
def yc_calls(install: Callable[[str, str], Path], tmp_path: Path) -> Path:
    marker = tmp_path / "yc-was-called"
    _ = install("yc", f'echo "$*" >> "{marker}"\necho b1gfolder\n')
    return marker


def remembered_config() -> ConfigStore:
    configs = ConfigStore(default_config_directory())
    configs.save(Config(StoreChoice("keychain"), Settings(), endpoint_ip="203.0.113.7"))
    return configs


def test_move_keys_switches_the_store_without_calling_yc(
    memory_secrets: MemorySecrets,
    install: Callable[[str, str], Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = tmp_path / "yc-was-called"
    _ = install("yc", f'touch "{marker}"\nexit 1\n')
    configs = remembered_config()
    memory_secrets.secrets[("keychain",)] = MASTER

    assert cli.main(["move-keys", "--store", "keyring"]) == 0

    loaded = configs.load()
    assert loaded is not None
    assert loaded.store == StoreChoice("keyring")
    assert loaded.endpoint_ip == "203.0.113.7"
    assert memory_secrets.secrets == {("keyring",): MASTER}
    assert not marker.exists()
    captured = capsys.readouterr()
    assert MASTER not in captured.out + captured.err
    assert captured.err == ""


def test_move_keys_takes_the_openbao_mount_and_path(
    memory_secrets: MemorySecrets,
) -> None:
    configs = remembered_config()
    memory_secrets.secrets[("keychain",)] = MASTER

    exit_code = cli.main(
        [
            "move-keys",
            "--store",
            "openbao",
            "--openbao-mount",
            "kv",
            "--openbao-path",
            "vpn/keys",
        ]
    )

    assert exit_code == 0
    loaded = configs.load()
    assert loaded is not None
    assert loaded.store == StoreChoice("openbao", "kv", "vpn/keys")
    assert memory_secrets.secrets == {("openbao", "kv", "vpn/keys"): MASTER}


def test_move_keys_without_a_store_is_a_usage_error(
    memory_secrets: MemorySecrets, capsys: pytest.CaptureFixture[str]
) -> None:
    configs = remembered_config()
    before = configs.path.read_bytes()

    with pytest.raises(SystemExit) as caught:
        _ = cli.main(["move-keys"])

    assert caught.value.code == 2
    assert "--store" in capsys.readouterr().err
    assert memory_secrets.opened == []
    assert configs.path.read_bytes() == before


def test_move_keys_with_openbao_options_for_another_store_fails_before_any_store(
    memory_secrets: MemorySecrets, capsys: pytest.CaptureFixture[str]
) -> None:
    configs = remembered_config()
    before = configs.path.read_bytes()

    assert cli.main(["move-keys", "--store", "keyring", "--openbao-path", "x"]) == 1

    assert capsys.readouterr().err == (
        "yc-vpn: error: --openbao-mount and --openbao-path need --store openbao\n"
    )
    assert memory_secrets.opened == []
    assert configs.path.read_bytes() == before


def test_move_keys_without_a_deployment_says_to_run_up_and_looks_for_no_yc(
    memory_secrets: MemorySecrets,
    yc_calls: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["move-keys", "--store", "keyring"]) == 1

    error = capsys.readouterr().err
    assert error.startswith("yc-vpn: error: no deployment is configured in ")
    assert error.endswith("run `yc-vpn up`\n")
    assert memory_secrets.opened == []
    assert not yc_calls.exists()


def test_move_keys_to_the_store_in_use_reports_it_and_exits_cleanly(
    memory_secrets: MemorySecrets, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = remembered_config()

    assert cli.main(["move-keys", "--store", "keychain"]) == 0

    assert "nothing to move" in capsys.readouterr().out
    assert memory_secrets.opened == []


def test_move_keys_failing_after_the_switch_exits_with_the_error(
    memory_secrets: MemorySecrets,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configs = remembered_config()
    memory_secrets.secrets[("keychain",)] = MASTER

    def refuse_delete(self: MemoryStore) -> None:
        if self.location == ("keychain",):
            msg = "security exited with status 36"
            raise StoreError(msg)

    monkeypatch.setattr(MemoryStore, "delete", refuse_delete)

    assert cli.main(["move-keys", "--store", "keyring"]) == 1

    error = capsys.readouterr().err
    assert error.startswith("yc-vpn: error: the keys are now kept in the keyring CLI")
    assert "security exited with status 36" in error
    assert MASTER not in error
    loaded = configs.load()
    assert loaded is not None
    assert loaded.store == StoreChoice("keyring")


def test_up_with_another_store_than_remembered_points_at_move_keys(
    memory_secrets: MemorySecrets,
    yc_calls: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = remembered_config()

    assert cli.main(["up", "--store", "keyring"]) == 1

    error = capsys.readouterr().err
    assert "`yc-vpn move-keys --store keyring`" in error
    assert memory_secrets.opened == []
    assert yc_calls.read_text(encoding="utf-8") == "config get folder-id\n"


@pytest.mark.parametrize("command", ["move-keys", "up"])
def test_a_command_with_an_unknown_store_is_a_usage_error(command: str) -> None:
    with pytest.raises(SystemExit) as caught:
        _ = cli.main([command, "--store", "vault"])

    assert caught.value.code == 2


@pytest.mark.parametrize("answer", ["y\n", "yes\n"])
def test_destroy_proceeds_on_yes(
    deployment: DeploymentDouble, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(answer))

    assert cli.main(["destroy"]) == 0

    assert deployment.destroyed == [PLAN]


@pytest.mark.parametrize("answer", ["\n", ""], ids=["empty", "end of input"])
def test_destroy_deletes_nothing_without_a_yes(
    deployment: DeploymentDouble,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(answer))

    assert cli.main(["destroy"]) == 0

    assert deployment.destroyed == []
    assert capsys.readouterr().out.endswith("nothing deleted\n")
