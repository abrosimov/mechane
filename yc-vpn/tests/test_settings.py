"""Durations, the validation of settings and the report of settings that differ."""

from collections.abc import Callable

import pytest

from mechane_yc_vpn.settings import (
    Settings,
    SettingsError,
    SettingsOverrides,
    format_duration,
    parse_duration,
)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("45m", 2700), ("2h", 7200), ("1h30m", 5400), ("90s", 90), ("0", 0)],
)
def test_parse_duration_reads_hours_minutes_and_seconds(
    text: str, seconds: int
) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "3x", "45", "m"])
def test_parse_duration_rejects_text_that_is_not_a_duration(text: str) -> None:
    with pytest.raises(SettingsError, match="is not like 45m"):
        _ = parse_duration(text)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "never"), (7200, "2h"), (5400, "1h30m"), (2700, "45m"), (-1, "-1s")],
)
def test_format_duration_writes_the_largest_units(seconds: int, text: str) -> None:
    assert format_duration(seconds) == text


@pytest.mark.parametrize(("seconds", "shown"), [(60, "1m"), (-1, "-1s")])
def test_settings_reject_an_idle_timeout_below_five_minutes(
    seconds: int, shown: str
) -> None:
    with pytest.raises(SettingsError) as caught:
        _ = Settings(idle_timeout_seconds=seconds)

    assert str(caught.value) == f"idle timeout {shown} is neither 0 nor at least 5m"


@pytest.mark.parametrize("seconds", [0, 300])
def test_settings_accept_no_idle_timeout_and_five_minutes(seconds: int) -> None:
    assert Settings(idle_timeout_seconds=seconds).idle_timeout_seconds == seconds


def test_settings_default_to_the_yandex_dns_server() -> None:
    assert Settings().dns == "77.88.8.8"


@pytest.mark.parametrize(
    ("make", "message"),
    [
        pytest.param(lambda: Settings(port=0), "port 0 is outside", id="port 0"),
        pytest.param(
            lambda: Settings(port=65536), "port 65536 is outside", id="port 65536"
        ),
        pytest.param(
            lambda: Settings(clients=0), "client count 0 is outside", id="clients 0"
        ),
        pytest.param(
            lambda: Settings(clients=254),
            "client count 254 is outside",
            id="clients 254",
        ),
        pytest.param(
            lambda: Settings(network_prefix="8.8.8"),
            "not in a private IPv4 range",
            id="public prefix",
        ),
        pytest.param(
            lambda: Settings(dns="dns.example"),
            "DNS server 'dns.example' is not an IP address",
            id="DNS name",
        ),
    ],
)
def test_settings_reject_values_outside_their_range(
    make: Callable[[], Settings], message: str
) -> None:
    with pytest.raises(SettingsError, match=message):
        _ = make()


def test_settings_accept_the_largest_port_and_client_count() -> None:
    settings = Settings(port=65535, clients=253)

    assert (settings.port, settings.clients) == (65535, 253)


def test_conflicts_name_the_changed_setting_and_leave_unchanged_ones_out() -> None:
    overrides = SettingsOverrides(
        port=43517, dns="77.88.8.8", idle_timeout_seconds=2700
    )

    assert overrides.conflicts(Settings()) == (
        "idle timeout: deployed 2h, requested 45m",
    )
