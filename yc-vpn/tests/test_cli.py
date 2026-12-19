"""The command line: argument parsing, the store prompt, qr and destroy prompts.

``main`` runs with HOME and PATH in the test's temporary directory. Where a
command reaches the cloud, a stand-in ``yc`` on PATH answers the folder lookup
and ``Deployment`` is replaced by a double that records what it is asked.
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
from mechane_yc_vpn.stores import StoreChoice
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
