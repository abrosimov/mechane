"""The server's cloud-init user data and the boot report read from its console."""

import base64
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from mechane_yc_vpn.cloud_init import (
    CLOCK_SKEW,
    BootReport,
    UserDataError,
    boot_finished,
    boot_report,
    render_user_data,
)
from mechane_yc_vpn.messages import JsonValue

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


def content(entry: Mapping[str, JsonValue]) -> str:
    assert entry["encoding"] == "b64"
    return base64.b64decode(text(entry["content"]), validate=True).decode()


def runcmd(document: Mapping[str, JsonValue]) -> list[list[JsonValue]]:
    return [list(items(command)) for command in items(document["runcmd"])]


def test_no_idle_timeout_installs_no_idle_power_off() -> None:
    document = render(idle=0)

    assert not [path for path in files(document) if "idle" in path]
    assert not [command for command in runcmd(document) if "idle" in str(command)]


def test_an_idle_timeout_installs_the_script_with_its_limit_and_the_timer() -> None:
    document = render(idle=2700)

    assert "\nlimit=2700\n" in content(files(document)[IDLE_SCRIPT])
    assert ENABLE_IDLE_TIMER in runcmd(document)


@pytest.mark.parametrize("idle", [0, 2700])
def test_runcmd_reports_readiness_last_after_wireguard_is_up(idle: int) -> None:
    commands = runcmd(render(idle=idle))

    assert commands[-2:] == [ENABLE_READY, START_READY]
    assert commands.index(ENABLE_WIREGUARD) < len(commands) - 2


def test_the_ready_unit_wants_wireguard_without_requiring_it() -> None:
    unit = content(files(render())[READY_UNIT]).splitlines()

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
    assert "net.ipv4.ip_forward = 1" in content(written[sysctl[0]])
    assert content(written["/etc/wireguard/wg0.conf"]) == WIREGUARD_CONFIG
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
        pytest.param("PostUp = echo $HOME ${X:-y} $(id)\n", id="dollars"),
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
    assert content(written["/etc/wireguard/wg0.conf"]) == wireguard_config
    assert "$" not in user_data


def test_every_file_mode_is_a_string_that_keeps_its_leading_zero() -> None:
    modes = {
        path: entry["permissions"] for path, entry in files(render(idle=2700)).items()
    }

    assert set(modes.values()) == {"0644", "0600", "0755"}
    assert modes["/etc/wireguard/wg0.conf"] == "0600"
    assert modes[IDLE_SCRIPT] == "0755"


@pytest.mark.parametrize("idle", [0, 2700])
def test_every_file_is_base64_encoded_and_decodes_to_its_text(idle: int) -> None:
    written = files(render(idle=idle))

    assert written
    for entry in written.values():
        assert entry["encoding"] == "b64"
        assert base64.b64decode(text(entry["content"]), validate=True)


def test_the_scripts_keep_their_dollars_once_decoded() -> None:
    written = files(render(idle=2700))

    ready_script = content(written["/usr/local/sbin/yc-vpn-ready"])
    assert "now=$(date +%s)" in ready_script
    assert "${state:-unknown}" in ready_script
    assert '"$line"' in ready_script
    assert '[ "$uptime" -ge "$limit" ]' in content(written[IDLE_SCRIPT])


@pytest.mark.parametrize("idle", [0, 2700])
@pytest.mark.parametrize("ssh_key", [None, SSH_KEY], ids=["no key", "key"])
def test_the_rendered_user_data_has_no_dollar_for_yc_to_replace(
    idle: int, ssh_key: str | None
) -> None:
    user_data = render_user_data(
        wireguard_config=WIREGUARD_CONFIG,
        ssh_public_key=ssh_key,
        idle_timeout_seconds=idle,
    )

    assert "$" not in user_data


@pytest.mark.parametrize(
    "ssh_key",
    [
        pytest.param(f"{SSH_KEY.removesuffix('user@laptop')}me$HOME", id="variable"),
        pytest.param(f"{SSH_KEY.removesuffix('user@laptop')}${{X}}", id="braces"),
        pytest.param(f"{SSH_KEY.removesuffix('user@laptop')}price$", id="trailing"),
    ],
)
def test_an_ssh_key_with_a_dollar_is_refused_naming_the_key(ssh_key: str) -> None:
    with pytest.raises(UserDataError, match="SSH public key"):
        _ = render_user_data(
            wireguard_config=WIREGUARD_CONFIG,
            ssh_public_key=ssh_key,
            idle_timeout_seconds=0,
        )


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


FINISHED_AT = datetime(2026, 12, 19, 18, 36, 2, tzinfo=UTC)
CONSOLE_PREFIX = "[   40.649749] cloud-init[677]: "
FINISHED_DATE = "Sat, 19 Dec 2026 18:36:02 +0000"


def finished(date: str = FINISHED_DATE, *, prefix: str = CONSOLE_PREFIX) -> str:
    return (
        f"{prefix}Cloud-init v. 26.2-0ubuntu1~26.04.2 finished at {date}. "
        "Datasource DataSourceEc2.  Up 40.64 seconds\n"
    )


@pytest.mark.parametrize("prefix", [CONSOLE_PREFIX, ""], ids=["prefixed", "bare"])
def test_the_final_cloud_init_line_of_the_boot_is_a_finished_boot(prefix: str) -> None:
    assert boot_finished(BANNER + finished(prefix=prefix), None)


def test_the_final_cloud_init_line_without_a_banner_is_a_finished_boot() -> None:
    assert boot_finished(finished(), None)


def test_a_boot_without_the_final_cloud_init_line_is_not_finished() -> None:
    output = BANNER + "[   12.000000] cloud-init[677]: Cloud-init v. 26.2 running\n"

    assert not boot_finished(output, None)
    assert not boot_finished("", None)


def test_the_final_line_of_an_earlier_boot_is_ignored() -> None:
    assert not boot_finished(finished() + BANNER, None)


def test_only_the_last_boot_counts_when_an_earlier_one_also_finished() -> None:
    assert not boot_finished(BANNER + finished() + BANNER + "booting\n", None)
    assert boot_finished(BANNER + "booting\n" + BANNER + finished(), None)


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        pytest.param(CLOCK_SKEW, True, id="at the skew"),
        pytest.param(CLOCK_SKEW + timedelta(seconds=1), False, id="beyond the skew"),
    ],
)
def test_a_final_line_older_than_since_by_more_than_the_skew_is_ignored(
    offset: timedelta, *, expected: bool
) -> None:
    assert boot_finished(BANNER + finished(), FINISHED_AT + offset) is expected


def test_a_final_line_after_since_is_a_finished_boot() -> None:
    assert boot_finished(BANNER + finished(), FINISHED_AT - timedelta(minutes=5))


def test_a_finished_boot_never_lacks_the_report_printed_two_seconds_before_it() -> None:
    since = AT
    output = (
        BANNER
        + ready(since - CLOCK_SKEW - timedelta(seconds=2))
        + finished(format_datetime(since - CLOCK_SKEW + timedelta(seconds=2)))
    )

    finished_without_report = (
        boot_finished(output, since) and boot_report(output, since) is None
    )

    assert not finished_without_report


def test_a_report_with_an_overflowing_epoch_does_not_hide_a_later_final_line() -> None:
    output = BANNER + "yc-vpn ready at 99999999999999999999\n" + finished()

    assert boot_report(output, FINISHED_AT) is None
    assert boot_finished(output, FINISHED_AT)


def test_a_stale_final_line_does_not_hide_a_fresh_one_of_the_same_boot() -> None:
    stale = finished("Sat, 19 Dec 2026 16:00:00 +0000")

    assert boot_finished(BANNER + stale + finished(), FINISHED_AT)


@pytest.mark.parametrize(
    ("date", "since", "expected"),
    [
        pytest.param("Sat, 19 Dec 2026 18:36:02 -0000", FINISHED_AT, True, id="-0000"),
        pytest.param(
            "Sat, 19 Dec 2026 18:36:02 -0000",
            FINISHED_AT + timedelta(seconds=61),
            False,
            id="-0000 too old",
        ),
        pytest.param("Sat, 19 Dec 2026 21:36:02 +0300", FINISHED_AT, True, id="+0300"),
        pytest.param(
            "Sat, 19 Dec 2026 21:36:02 +0300",
            FINISHED_AT + timedelta(seconds=61),
            False,
            id="+0300 too old",
        ),
    ],
)
def test_the_final_line_is_dated_in_utc_whatever_offset_it_is_written_in(
    date: str, since: datetime, *, expected: bool
) -> None:
    assert boot_finished(BANNER + finished(date), since) is expected


@pytest.mark.parametrize(
    "date",
    [
        "not a date",
        "Sat, 32 Dec 2026 18:36:02 +0000",
        "Sat, 19 Dec 2026 25:61:02 +0000",
    ],
)
def test_a_final_line_with_an_unparsable_date_is_not_a_finished_boot(date: str) -> None:
    assert not boot_finished(BANNER + finished(date), None)
    assert not boot_finished(BANNER + finished(date), FINISHED_AT)
