"""The server's cloud-init user data and the boot report read from its console."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from mechane_yc_vpn.cloud_init import BootReport, boot_report, render_user_data
from mechane_yc_vpn.yc import JsonValue

HEADER = "#cloud-config\n"
WIREGUARD_CONFIG = "[Interface]\nPrivateKey = server-key\n"
SSH_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnly user@laptop"
READY_UNIT = "/etc/systemd/system/yc-vpn-ready.service"
IDLE_SCRIPT = "/usr/local/sbin/yc-vpn-idle-poweroff"
ENABLE_WIREGUARD: list[JsonValue] = [
    "systemctl",
    "enable",
    "--now",
    "wg-quick@wg0.service",
]
ENABLE_READY: list[JsonValue] = ["systemctl", "enable", "yc-vpn-ready.service"]
START_READY: list[JsonValue] = ["systemctl", "start", "yc-vpn-ready.service"]
ENABLE_IDLE_TIMER: list[JsonValue] = [
    "systemctl",
    "enable",
    "--now",
    "yc-vpn-idle-poweroff.timer",
]

AT = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
EPOCH = int(AT.timestamp())
BANNER = "[    0.000000] Linux version 6.8.0-60-generic (buildd@lcy02) #63-Ubuntu\n"


def mapping(value: JsonValue) -> Mapping[str, JsonValue]:
    match value:
        case {**fields}:
            return fields
        case _:
            pytest.fail(f"expected a JSON object, got {value!r}")


def items(value: JsonValue) -> Sequence[JsonValue]:
    match value:
        case [*elements]:
            return elements
        case _:
            pytest.fail(f"expected a JSON array, got {value!r}")


def text(value: JsonValue) -> str:
    match value:
        case str(content):
            return content
        case _:
            pytest.fail(f"expected a JSON string, got {value!r}")


def render(*, idle: int = 7200, ssh_key: str | None = None) -> Mapping[str, JsonValue]:
    user_data = render_user_data(
        wireguard_config=WIREGUARD_CONFIG,
        ssh_public_key=ssh_key,
        idle_timeout_seconds=idle,
    )
    assert user_data.startswith(HEADER)
    document: JsonValue = json.loads(user_data.removeprefix(HEADER))
    return mapping(document)


def files(document: Mapping[str, JsonValue]) -> dict[str, Mapping[str, JsonValue]]:
    return {
        text(mapping(entry)["path"]): mapping(entry)
        for entry in items(document["write_files"])
    }


def runcmd(document: Mapping[str, JsonValue]) -> list[list[JsonValue]]:
    return [list(items(command)) for command in items(document["runcmd"])]


def test_no_idle_timeout_installs_no_idle_power_off() -> None:
    document = render(idle=0)

    assert not [path for path in files(document) if "idle" in path]
    assert not [command for command in runcmd(document) if "idle" in str(command)]


def test_an_idle_timeout_installs_the_script_with_its_limit_and_the_timer() -> None:
    document = render(idle=2700)

    assert "\nlimit=2700\n" in text(files(document)[IDLE_SCRIPT]["content"])
    assert ENABLE_IDLE_TIMER in runcmd(document)


@pytest.mark.parametrize("idle", [0, 2700])
def test_runcmd_reports_readiness_last_after_wireguard_is_up(idle: int) -> None:
    commands = runcmd(render(idle=idle))

    assert commands[-2:] == [ENABLE_READY, START_READY]
    assert commands.index(ENABLE_WIREGUARD) < len(commands) - 2


def test_the_ready_unit_wants_wireguard_without_requiring_it() -> None:
    unit = text(files(render())[READY_UNIT]["content"]).splitlines()

    assert "Wants=wg-quick@wg0.service" in unit
    assert "After=wg-quick@wg0.service" in unit
    assert not [line for line in unit if line.startswith("Requires=")]


def test_user_data_installs_wireguard_with_forwarding_and_a_private_config() -> None:
    document = render()

    written = files(document)
    sysctl = [path for path in written if path.startswith("/etc/sysctl.d/")]
    assert "final_message" not in document
    assert "wireguard" in items(document["packages"])
    assert len(sysctl) == 1
    assert "net.ipv4.ip_forward = 1" in text(written[sysctl[0]]["content"])
    assert written["/etc/wireguard/wg0.conf"]["content"] == WIREGUARD_CONFIG
    assert written["/etc/wireguard/wg0.conf"]["permissions"] == "0600"


def test_users_are_declared_only_with_an_ssh_key() -> None:
    [user] = items(render(ssh_key=SSH_KEY)["users"])

    assert mapping(user)["ssh_authorized_keys"] == [SSH_KEY]
    assert "users" not in render(ssh_key=None)


def test_the_declared_user_is_the_ssh_user_with_passwordless_sudo() -> None:
    [user] = items(render(ssh_key=SSH_KEY)["users"])

    assert mapping(user) == {
        "name": "yc-user",
        "shell": "/bin/bash",
        "sudo": "ALL=(ALL) NOPASSWD:ALL",
        "ssh_authorized_keys": [SSH_KEY],
    }


@pytest.mark.parametrize("ssh_key", [None, SSH_KEY], ids=["no key", "key"])
def test_password_logins_are_switched_off_explicitly(ssh_key: str | None) -> None:
    document = render(ssh_key=ssh_key)

    assert "ssh_pwauth" in document
    assert document["ssh_pwauth"] is False


def test_the_packages_are_updated_and_installed() -> None:
    document = render()

    assert document["package_update"] is True
    assert document["packages"] == ["wireguard", "iptables"]


@pytest.mark.parametrize(
    "wireguard_config",
    [
        pytest.param('[Interface]\nPostUp = echo "up" # \\ done\n', id="quotes"),
        pytest.param("PrivateKey = yes\nAddress: no\n\ttabbed\r\n", id="yaml words"),
        pytest.param("# comment\n- item\n: colon\n", id="yaml indicators"),
        pytest.param("caf\u00e9 \u2603 \u2028 end", id="non-ascii"),
    ],
)
def test_file_content_survives_the_document_unchanged(wireguard_config: str) -> None:
    user_data = render_user_data(
        wireguard_config=wireguard_config,
        ssh_public_key=None,
        idle_timeout_seconds=0,
    )

    document: JsonValue = json.loads(user_data.removeprefix(HEADER))

    written = files(mapping(document))
    assert written["/etc/wireguard/wg0.conf"]["content"] == wireguard_config


def test_every_file_mode_is_a_string_that_keeps_its_leading_zero() -> None:
    modes = {
        path: entry["permissions"] for path, entry in files(render(idle=2700)).items()
    }

    assert set(modes.values()) == {"0644", "0600", "0755"}
    assert modes["/etc/wireguard/wg0.conf"] == "0600"
    assert modes[IDLE_SCRIPT] == "0755"


def ready(at: datetime) -> str:
    return f"yc-vpn ready at {int(at.timestamp())}\n"


def failed(at: datetime, reason: str) -> str:
    return f"yc-vpn failed at {int(at.timestamp())}: {reason}\n"


def test_a_ready_line_after_the_banner_is_a_ready_report() -> None:
    assert boot_report(BANNER + ready(AT), None) == BootReport(ready=True, at=AT)


def test_a_ready_line_of_an_earlier_boot_is_ignored() -> None:
    assert boot_report(ready(AT) + BANNER, None) is None


@pytest.mark.parametrize(
    ("since", "expected"),
    [
        pytest.param(
            AT + timedelta(seconds=60), BootReport(ready=True, at=AT), id="60 s"
        ),
        pytest.param(AT + timedelta(seconds=61), None, id="61 s"),
    ],
)
def test_a_report_older_than_since_by_more_than_a_minute_is_ignored(
    since: datetime, expected: BootReport | None
) -> None:
    assert boot_report(BANNER + ready(AT), since) == expected


def test_a_failed_line_is_a_report_with_its_reason() -> None:
    output = BANNER + failed(AT, "wg-quick@wg0 is failed: x")

    assert boot_report(output, None) == BootReport(
        ready=False, at=AT, reason="wg-quick@wg0 is failed: x"
    )


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        pytest.param(
            ready(AT) + failed(AT + timedelta(seconds=30), "wg-quick@wg0 is failed"),
            BootReport(
                ready=False,
                at=AT + timedelta(seconds=30),
                reason="wg-quick@wg0 is failed",
            ),
            id="failed last",
        ),
        pytest.param(
            failed(AT, "wg-quick@wg0 is failed") + ready(AT + timedelta(seconds=30)),
            BootReport(ready=True, at=AT + timedelta(seconds=30)),
            id="ready last",
        ),
    ],
)
def test_the_last_of_several_reports_wins(lines: str, expected: BootReport) -> None:
    assert boot_report(BANNER + lines, None) == expected


def test_a_report_with_an_absurd_time_is_skipped() -> None:
    output = BANNER + ready(AT) + "yc-vpn ready at 99999999999999999999\n"

    assert boot_report(output, None) == BootReport(ready=True, at=AT)
