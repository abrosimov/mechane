"""The command line: parsing, the store prompt, qr, conf, export, move-keys, destroy.

``main`` runs with HOME and PATH in the test's temporary directory. Where a
command reaches the cloud, a stand-in ``yc`` on PATH answers the folder lookup
and ``Deployment`` is replaced by a double that records what it is asked.
``move-keys`` runs against in-memory secret stores, so no keychain, keyring or
OpenBao is touched. ``conf`` reads a saved config and a ``keyring`` stand-in on
PATH, and writes only under the test's temporary directory. ``export`` runs
against stand-ins for both ``yc`` and ``keyring`` that record their arguments.
"""

import base64
import errno
import io
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn, override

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
from mechane_yc_vpn.wireguard import Keys, client_config, derive_keys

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


ENDPOINT_IP = "203.0.113.7"
PRIVATE_FILE_MODE = 0o600


@dataclass(frozen=True)
class SavedDeployment:
    settings: Settings
    keys: Keys

    def config_for(self, number: int) -> str:
        return client_config(
            self.settings,
            number,
            self.keys.client_private_keys[number - 1],
            self.keys.server_public_key,
            ENDPOINT_IP,
        )

    def secrets_in(self, text: str) -> list[str]:
        secrets = (MASTER, self.keys.server_private_key, *self.keys.client_private_keys)
        return [secret for secret in secrets if secret in text]


@pytest.fixture
def saved_deployment(install: Callable[[str, str], Path]) -> SavedDeployment:
    _ = install(
        "keyring",
        f'[ "$1" = get ] && [ "$2" = yc-vpn ] && echo {MASTER} && exit 0\nexit 1\n',
    )
    settings = Settings()
    ConfigStore(default_config_directory()).save(
        Config(StoreChoice("keyring"), settings, endpoint_ip=ENDPOINT_IP)
    )
    return SavedDeployment(settings, derive_keys(MASTER, settings.clients))


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "work"
    directory.mkdir()
    monkeypatch.chdir(directory)
    return directory


@pytest.fixture
def restrictive_umask() -> Iterator[None]:
    previous = os.umask(0o277)
    yield
    _ = os.umask(previous)


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize(
    ("number", "name"),
    [(1, "yc-vpn.conf"), (2, "yc-vpn-2.conf"), (3, "yc-vpn-3.conf")],
)
def test_conf_writes_the_client_config_to_the_default_name_in_the_current_directory(
    saved_deployment: SavedDeployment,
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
    number: int,
    name: str,
) -> None:
    assert cli.main(["conf", str(number)]) == 0

    assert [path.name for path in workdir.iterdir()] == [name]
    written = workdir / name
    assert written.read_text(encoding="utf-8") == saved_deployment.config_for(number)
    assert mode_of(written) == PRIVATE_FILE_MODE
    captured = capsys.readouterr()
    assert captured.err == ""
    assert saved_deployment.secrets_in(captured.out) == []


def test_conf_gives_mode_0600_even_under_a_umask_that_would_narrow_it(
    saved_deployment: SavedDeployment, restrictive_umask: None, tmp_path: Path
) -> None:
    _ = restrictive_umask
    target = tmp_path / "a.conf"

    assert cli.main(["conf", "1", "--output", str(target)]) == 0

    assert mode_of(target) == PRIVATE_FILE_MODE
    assert target.read_text(encoding="utf-8") == saved_deployment.config_for(1)


def test_conf_with_output_writes_that_client_and_reports_the_absolute_path(
    saved_deployment: SavedDeployment,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "x.conf"

    assert cli.main(["conf", "2", "--output", str(target)]) == 0

    assert target.read_text(encoding="utf-8") == saved_deployment.config_for(2)
    captured = capsys.readouterr()
    first, second, *rest = captured.out.splitlines()
    assert first == f"wrote client 2's config to {target}"
    assert second.startswith("next: ")
    assert rest == []
    assert captured.err == ""
    assert saved_deployment.secrets_in(captured.out) == []


def test_conf_reports_a_relative_output_as_an_absolute_path(
    saved_deployment: SavedDeployment,
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["conf", "1", "--output", "rel.conf"]) == 0

    assert (workdir / "rel.conf").read_text(
        encoding="utf-8"
    ) == saved_deployment.config_for(1)
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"wrote client 1's config to {Path.cwd() / 'rel.conf'}"


def test_conf_expands_a_tilde_in_output_to_the_home_directory(
    saved_deployment: SavedDeployment,
    home_dir: Path,
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["conf", "1", "--output", "~/x.conf"]) == 0

    written = home_dir / "x.conf"
    assert written.read_text(encoding="utf-8") == saved_deployment.config_for(1)
    assert mode_of(written) == PRIVATE_FILE_MODE
    assert list(workdir.iterdir()) == []
    assert capsys.readouterr().out.splitlines()[0] == (
        f"wrote client 1's config to {written}"
    )


@pytest.mark.usefixtures("saved_deployment")
@pytest.mark.parametrize("target_content", [None, "old"], ids=["dangling", "live"])
def test_conf_never_follows_a_symlink_at_the_output_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    target_content: str | None,
) -> None:
    link_target = tmp_path / "elsewhere.conf"
    if target_content is not None:
        _ = link_target.write_text(target_content, encoding="utf-8")
    link = tmp_path / "link.conf"
    link.symlink_to(link_target)

    assert cli.main(["conf", "1", "--output", str(link)]) == 1

    captured = capsys.readouterr()
    assert captured.err == (
        f"yc-vpn: error: {link} already exists; "
        "delete it or choose another file with --output\n"
    )
    assert captured.out == ""
    assert link.is_symlink()
    assert link_target.exists() is (target_content is not None)
    if target_content is not None:
        assert link_target.read_text(encoding="utf-8") == target_content


def test_conf_refuses_to_overwrite_an_existing_file_and_leaves_it_untouched(
    saved_deployment: SavedDeployment,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "x.conf"
    _ = target.write_text("old", encoding="utf-8")
    target.chmod(0o644)

    assert cli.main(["conf", "1", "--output", str(target)]) == 1

    captured = capsys.readouterr()
    assert captured.err == (
        f"yc-vpn: error: {target} already exists; "
        "delete it or choose another file with --output\n"
    )
    assert captured.out == ""
    assert target.read_text(encoding="utf-8") == "old"
    assert mode_of(target) == 0o644
    assert saved_deployment.secrets_in(captured.err) == []


@pytest.mark.usefixtures("saved_deployment")
def test_conf_refuses_an_existing_default_file_and_names_it_relatively(
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = (workdir / "yc-vpn.conf").write_text("old", encoding="utf-8")

    assert cli.main(["conf", "1"]) == 1

    assert capsys.readouterr().err == (
        "yc-vpn: error: yc-vpn.conf already exists; "
        "delete it or choose another file with --output\n"
    )
    assert (workdir / "yc-vpn.conf").read_text(encoding="utf-8") == "old"


@pytest.mark.usefixtures("saved_deployment")
def test_conf_with_a_directory_as_output_creates_nothing_in_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    directory = tmp_path / "folder"
    directory.mkdir()

    assert cli.main(["conf", "1", "--output", str(directory)]) == 1

    assert "already exists" in capsys.readouterr().err
    assert list(directory.iterdir()) == []


@pytest.mark.usefixtures("saved_deployment")
def test_conf_into_a_missing_directory_fails_without_creating_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing"

    assert cli.main(["conf", "1", "--output", str(missing / "x.conf")]) == 1

    captured = capsys.readouterr()
    assert captured.err == (
        f"yc-vpn: error: cannot create {missing / 'x.conf'}: "
        f"the directory {missing} does not exist\n"
    )
    assert captured.out == ""
    assert not missing.exists()


@pytest.mark.usefixtures("saved_deployment")
def test_conf_below_a_regular_file_reports_the_os_error_and_keeps_the_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = tmp_path / "blocker"
    _ = blocker.write_text("data", encoding="utf-8")

    assert cli.main(["conf", "1", "--output", str(blocker / "x.conf")]) == 1

    error = capsys.readouterr().err
    assert error.startswith(f"yc-vpn: error: cannot create {blocker / 'x.conf'}: ")
    assert "does not exist" not in error
    assert blocker.read_text(encoding="utf-8") == "data"


def test_conf_removes_the_file_when_writing_it_fails(
    saved_deployment: SavedDeployment,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_descriptor: int, _mode: int, /) -> NoReturn:
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(os, "fchmod", fail)

    assert cli.main(["conf", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.err.startswith("yc-vpn: error: cannot write yc-vpn.conf: ")
    assert captured.out == ""
    assert list(workdir.iterdir()) == []
    assert saved_deployment.secrets_in(captured.err) == []


@pytest.mark.usefixtures("saved_deployment")
def test_conf_removes_the_file_when_interrupted_while_writing(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def interrupt(_descriptor: int, _mode: int, /) -> NoReturn:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fchmod", interrupt)

    assert cli.main(["conf", "1"]) == 130

    assert capsys.readouterr().err == "yc-vpn: interrupted\n"
    assert list(workdir.iterdir()) == []


def test_conf_without_a_deployment_fails_before_looking_for_yc_or_creating_a_file(
    workdir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "x.conf"

    assert cli.main(["conf", "1", "--output", str(target)]) == 1

    error = capsys.readouterr().err
    assert error.startswith("yc-vpn: error: no deployment is configured in ")
    assert "`yc`" not in error
    assert list(workdir.iterdir()) == []
    assert not target.exists()


@pytest.mark.parametrize("number", [0, Settings().clients + 1], ids=["zero", "above"])
def test_conf_with_a_client_outside_the_range_creates_no_file(
    saved_deployment: SavedDeployment,
    workdir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    number: int,
) -> None:
    target = tmp_path / "x.conf"

    assert cli.main(["conf", str(number), "--output", str(target)]) == 1

    clients = saved_deployment.settings.clients
    assert capsys.readouterr().err == (
        f"yc-vpn: error: client {number} is outside 1-{clients}\n"
    )
    assert list(workdir.iterdir()) == []
    assert not target.exists()


@pytest.mark.usefixtures("saved_deployment")
@pytest.mark.parametrize("number", ["-1", "abc", "1.5"])
def test_conf_with_a_client_that_is_not_a_whole_number_is_a_usage_error(
    workdir: Path, number: str
) -> None:
    with pytest.raises(SystemExit) as caught:
        _ = cli.main(["conf", number])

    assert caught.value.code == 2
    assert list(workdir.iterdir()) == []


@pytest.mark.usefixtures("deployment")
def test_up_points_at_conf_for_a_desktop_and_qr_for_a_phone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["up", "--store", "keyring"]) == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert "`yc-vpn conf N`" in last
    assert "`yc-vpn qr N`" in last
    assert last.endswith("N from 1 to 3")


EXIT_NOTHING_TO_CONNECT = 3
FOLDER_LOOKUP = "config get folder-id"
INSTANCE_LISTING = "compute instance list --format json"
SERVES_THE_MASTER_KEY = (
    f'[ "$1" = get ] && [ "$2" = yc-vpn ] && echo {MASTER} && exit 0\nexit 1\n'
)
NO_YC_ON_PATH = "the Yandex Cloud CLI `yc` is not on PATH"


class ForbiddenInput(io.StringIO):
    @override
    def isatty(self) -> bool:
        return False

    @override
    def read(self, size: int | None = -1, /) -> str:
        msg = "export read from stdin"
        raise AssertionError(msg)

    @override
    def readline(self, size: int | None = -1, /) -> str:
        msg = "export read from stdin"
        raise AssertionError(msg)


@pytest.fixture
def no_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", ForbiddenInput(""))


def instance_listing(
    *,
    name: str = "yc-vpn",
    status: str = "RUNNING",
    labels: dict[str, str] | None = None,
) -> str:
    managed = {"managed-by": "yc-vpn"} if labels is None else labels
    return json.dumps(
        [
            {
                "id": "instance-1",
                "name": name,
                "zone_id": "ru-central1-a",
                "status": status,
                "labels": managed,
            }
        ]
    )


@dataclass(frozen=True)
class ExportWorld:
    settings: Settings
    keys: Keys
    yc_log: Path
    keyring_log: Path

    def yc_calls(self) -> list[str]:
        return _logged(self.yc_log)

    def keyring_calls(self) -> list[str]:
        return _logged(self.keyring_log)

    def config_for(self, number: int) -> str:
        return client_config(
            self.settings,
            number,
            self.keys.client_private_keys[number - 1],
            self.keys.server_public_key,
            ENDPOINT_IP,
        )

    def secrets_in(self, text: str, *, except_client: int | None = None) -> list[str]:
        secrets = [MASTER, self.keys.server_private_key]
        for number, key in enumerate(self.keys.client_private_keys, start=1):
            if number != except_client:
                secrets.append(key)
        return [secret for secret in secrets if secret in text]


def _logged(log: Path) -> list[str]:
    if not log.exists():
        return []
    return log.read_text(encoding="utf-8").splitlines()


@dataclass(frozen=True)
class ExportScenario:
    listing: str = "[]"
    listing_error: str | None = None
    folder: str = "b1gfolder"
    keyring: str = SERVES_THE_MASTER_KEY
    endpoint_ip: str | None = ENDPOINT_IP


@pytest.fixture
def export_world(
    install: Callable[[str, str], Path], tmp_path: Path
) -> Callable[[ExportScenario], ExportWorld]:
    def build(scenario: ExportScenario) -> ExportWorld:
        yc_log = tmp_path / "yc-calls"
        keyring_log = tmp_path / "keyring-calls"
        if scenario.listing_error is None:
            listing = f"printf '%s' '{scenario.listing}'\nexit 0\n"
        else:
            listing = f"echo '{scenario.listing_error}' >&2\nexit 1\n"
        _ = install(
            "yc",
            f'echo "$*" >> "{yc_log}"\n'
            f'[ "$1 $2 $3" = "config get folder-id" ] && echo "{scenario.folder}"'
            " && exit 0\n"
            f'if [ "$1 $2 $3" = "compute instance list" ]; then\n{listing}fi\n'
            'echo "unexpected yc call: $*" >&2\nexit 2\n',
        )
        _ = install("keyring", f'echo "$*" >> "{keyring_log}"\n{scenario.keyring}')
        settings = Settings()
        ConfigStore(default_config_directory()).save(
            Config(StoreChoice("keyring"), settings, endpoint_ip=scenario.endpoint_ip)
        )
        return ExportWorld(
            settings,
            derive_keys(MASTER, settings.clients),
            yc_log,
            keyring_log,
        )

    return build


@pytest.mark.usefixtures("no_input")
@pytest.mark.parametrize("number", [1, 3])
@pytest.mark.parametrize(
    "status",
    ["RUNNING", "STOPPED", "STOPPING", "STARTING", "PROVISIONING", "ERROR"],
)
def test_export_prints_what_qr_text_prints_for_an_instance_in_any_status(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    status: str,
    number: int,
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(status=status)))
    assert cli.main(["qr", str(number), "--text"]) == 0
    from_qr = capsys.readouterr().out

    assert cli.main(["export", str(number)]) == 0

    captured = capsys.readouterr()
    assert captured.out == from_qr
    assert captured.out == world.config_for(number)
    assert captured.err == ""
    assert world.secrets_in(captured.out, except_client=number) == []
    assert world.yc_calls() == [FOLDER_LOOKUP, INSTANCE_LISTING]


@pytest.mark.usefixtures("no_input")
def test_export_without_a_deployment_exits_3_and_never_looks_for_yc(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["export", "1"]) == EXIT_NOTHING_TO_CONNECT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: nothing to connect to: no deployment is configured in "
        f"{default_config_directory()}\n"
    )


@pytest.mark.usefixtures("no_input")
@pytest.mark.parametrize(
    "listing",
    [
        "[]",
        "null",
        instance_listing(name="web"),
        instance_listing(name="yc-vpn-2"),
        instance_listing(name="YC-VPN"),
    ],
    ids=["empty list", "null", "other name", "name with suffix", "name in capitals"],
)
def test_export_without_an_instance_named_yc_vpn_exits_3_and_leaves_the_keys_alone(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    listing: str,
) -> None:
    world = export_world(ExportScenario(listing=listing))

    assert cli.main(["export", "1"]) == EXIT_NOTHING_TO_CONNECT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: nothing to connect to: no instance named yc-vpn exists in the cloud\n"
    )
    assert world.keyring_calls() == []
    assert world.yc_calls() == [FOLDER_LOOKUP, INSTANCE_LISTING]


@pytest.mark.parametrize("number", [0, Settings().clients + 1], ids=["zero", "above"])
def test_export_with_a_client_outside_the_range_exits_1_without_running_yc(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    number: int,
) -> None:
    world = export_world(ExportScenario(listing=instance_listing()))

    assert cli.main(["export", str(number)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"yc-vpn: error: client {number} is outside 1-{world.settings.clients}\n"
    )
    assert world.yc_calls() == []
    assert world.keyring_calls() == []


@pytest.mark.parametrize("number", ["-1", "abc", "1.5"])
def test_export_with_a_client_that_is_not_a_whole_number_is_a_usage_error(
    export_world: Callable[[ExportScenario], ExportWorld], number: str
) -> None:
    world = export_world(ExportScenario(listing=instance_listing()))

    with pytest.raises(SystemExit) as caught:
        _ = cli.main(["export", number])

    assert caught.value.code == 2
    assert world.yc_calls() == []


def test_export_without_yc_on_path_exits_1_and_names_yc(
    install: Callable[[str, str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _ = install("keyring", SERVES_THE_MASTER_KEY)
    ConfigStore(default_config_directory()).save(
        Config(StoreChoice("keyring"), Settings(), endpoint_ip=ENDPOINT_IP)
    )

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"yc-vpn: error: {NO_YC_ON_PATH}")
    assert MASTER not in captured.err


def test_export_when_yc_refuses_the_instance_list_exits_1_with_its_reason(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = export_world(
        ExportScenario(
            listing_error="ERROR: rpc error: code = Unauthenticated "
            "desc = The token is invalid"
        )
    )

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: error: yc compute instance list: The token is invalid\n"
    )
    assert world.keyring_calls() == []


def test_export_when_yc_prints_something_that_is_not_json_exits_1(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = export_world(ExportScenario(listing="not json"))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("yc-vpn: error: yc compute instance list: ")
    assert world.keyring_calls() == []


@pytest.mark.parametrize("folder", ["", "  "], ids=["empty", "blank"])
def test_export_without_a_folder_id_exits_1_before_listing_instances(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    folder: str,
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(), folder=folder))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: error: yc has no folder-id configured; run `yc init` or "
        "`yc config set folder-id <folder id>`\n"
    )
    assert world.yc_calls() == [FOLDER_LOOKUP]
    assert world.keyring_calls() == []


@pytest.mark.parametrize("labels", [{}, {"managed-by": "someone-else"}])
def test_export_of_an_instance_without_the_managed_label_exits_1(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    labels: dict[str, str],
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(labels=labels)))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: error: the instance named yc-vpn exists without the label "
        "managed-by=yc-vpn; yc-vpn did not create it and leaves it alone. "
        "Rename or delete it\n"
    )
    assert world.keyring_calls() == []


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        ("{not json", " is not valid JSON: "),
        ("{}", ": the file is not a yc-vpn config"),
        ('{"version": 2}', ": config version 2 is not supported by this yc-vpn"),
    ],
    ids=["not json", "not a config", "unsupported version"],
)
def test_export_with_an_unusable_config_file_exits_1_without_running_yc(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    document: str,
    reason: str,
) -> None:
    world = export_world(ExportScenario(listing=instance_listing()))
    path = ConfigStore(default_config_directory()).path
    _ = path.write_text(document, encoding="utf-8")

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"yc-vpn: error: {path}{reason}")
    assert world.yc_calls() == []
    assert world.keyring_calls() == []


def test_export_when_the_store_holds_no_key_exits_1(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(), keyring="exit 1\n"))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: error: the keyring CLI (service yc-vpn, user master-key)"
        " holds no yc-vpn master key\n"
    )
    assert world.keyring_calls() == ["get yc-vpn master-key"]


@pytest.mark.parametrize(
    ("keyring", "reason"),
    [
        ('echo "backend is locked" >&2\nexit 1\n', "backend is locked"),
        (f"echo {MASTER} >&2\necho wrong >&2\nexit 1\n", "wrong"),
    ],
    ids=["locked", "key on stderr before the reason"],
)
def test_export_when_the_store_fails_exits_1_without_the_key(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    keyring: str,
    reason: str,
) -> None:
    _ = export_world(ExportScenario(listing=instance_listing(), keyring=keyring))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"yc-vpn: error: keyring could not read the master key: {reason}\n"
    )
    assert MASTER not in captured.err


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("not-base64!", "is not base64"),
        (base64.b64encode(b"short").decode(), "is 5 bytes, not 32"),
    ],
)
def test_export_with_a_malformed_stored_key_exits_1_without_printing_it(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
    key: str,
    reason: str,
) -> None:
    _ = export_world(
        ExportScenario(listing=instance_listing(), keyring=f"echo '{key}'\nexit 0\n")
    )

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("yc-vpn: error: ")
    assert reason in captured.err
    assert key not in captured.err


def test_export_without_an_endpoint_ip_exits_1_with_nothing_on_stdout(
    export_world: Callable[[ExportScenario], ExportWorld],
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(), endpoint_ip=None))

    assert cli.main(["export", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yc-vpn: error: the server's IP is not known yet; run `yc-vpn up` first\n"
    )
    assert world.secrets_in(captured.err) == []


def test_export_runs_nothing_but_the_folder_lookup_and_the_instance_listing(
    export_world: Callable[[ExportScenario], ExportWorld],
) -> None:
    world = export_world(ExportScenario(listing=instance_listing(status="STOPPED")))

    assert cli.main(["export", "2"]) == 0

    assert world.yc_calls() == [FOLDER_LOOKUP, INSTANCE_LISTING]
    assert world.keyring_calls() == ["get yc-vpn master-key"]
