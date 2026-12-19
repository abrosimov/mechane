"""The server's whole configuration as cloud-init user data, and its boot report.

The document is JSON after the ``#cloud-config`` header: JSON is valid YAML,
and the protobuf JSON printer of ``mechane.yc_vpn.cloudinit.v1.CloudConfig``
quotes every value correctly without a YAML library. yc replaces ``$NAME``
and ``${...}`` in the user-data file it reads with environment variables, so
every file is written base64-encoded and the document must contain no ``$``.

cloud-init applies the files and commands once per instance. The unit
``yc-vpn-ready.service`` runs on every boot after ``wg-quick@wg0`` and writes
one line to the serial console: ``yc-vpn ready at <epoch>`` when WireGuard is
active, ``yc-vpn failed at <epoch>: <reason>`` when it is not. It only *wants*
``wg-quick@wg0`` rather than requiring it, so that it still runs, and reports,
when WireGuard fails. On the first boot it is enabled and started by ``runcmd``
after WireGuard, so it never reports before cloud-init has set WireGuard up.

cloud-init prints its final message (``Cloud-init v. ... finished at ...``) on
every boot from ``cloud-final.service``, which Ubuntu orders after
``multi-user.target`` and so after the ready unit; a boot that printed it
without a report will not report any more.
"""

import base64
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Final

from google.protobuf.struct_pb2 import ListValue

from mechane.yc_vpn.cloudinit.v1 import cloud_config_pb2
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import to_json

SSH_USER: Final = "yc-user"
REPORT_PREFIX: Final = "yc-vpn"
# Tolerated difference between this machine's clock and the server's.
CLOCK_SKEW: Final = timedelta(seconds=60)

_IDLE_SCRIPT_PATH: Final = "/usr/local/sbin/yc-vpn-idle-poweroff"
_IDLE_UNIT: Final = "yc-vpn-idle-poweroff"
_READY_SCRIPT_PATH: Final = "/usr/local/sbin/yc-vpn-ready"
_READY_UNIT: Final = "yc-vpn-ready"
_REPORT: Final = re.compile(
    rf"{REPORT_PREFIX} (?:ready at (?P<ready>\d+)"
    rf"|failed at (?P<failed>\d+): (?P<reason>[^\r\n]*))"
)
_KERNEL_BANNER: Final = re.compile(r"Linux version \d")
_FINISHED: Final = re.compile(r"Cloud-init v\. \S+ finished at (?P<at>[^.\r\n]+)\.")
_SUBSTITUTED: Final = "$"
_FILE_ENCODING: Final = "b64"


class UserDataError(YcVpnError):
    pass


def _idle_script(limit_seconds: int) -> str:
    return f"""\
#!/bin/sh
set -eu
limit={limit_seconds}
uptime=$(cut -d. -f1 /proc/uptime)
[ "$uptime" -ge "$limit" ] || exit 0
latest=$(wg show wg0 latest-handshakes 2>/dev/null \\
  | awk 'BEGIN {{ m = 0 }} $2 > m {{ m = $2 }} END {{ print m }}')
[ $(( $(date +%s) - latest )) -ge "$limit" ] || exit 0
logger -t yc-vpn "no WireGuard handshake for $limit s; powering off"
systemctl poweroff
"""


_IDLE_SERVICE: Final = f"""\
[Unit]
Description=Power the VPN server off when no peer has connected for a while
After=wg-quick@wg0.service

[Service]
Type=oneshot
ExecStart={_IDLE_SCRIPT_PATH}
"""

_READY_SCRIPT: Final = f"""\
#!/bin/sh
now=$(date +%s)
if systemctl is-active --quiet wg-quick@wg0.service; then
  line="{REPORT_PREFIX} ready at $now"
else
  state=$(systemctl is-active wg-quick@wg0.service 2>/dev/null)
  detail=$(journalctl -u wg-quick@wg0.service -n 1 -o cat --no-pager 2>/dev/null \\
    | tr -d '\\r\\n' | cut -c 1-200)
  line="{REPORT_PREFIX} failed at $now: wg-quick@wg0 is ${{state:-unknown}}"
  [ -n "$detail" ] && line="$line: $detail"
fi
for console in /dev/ttyS0 /dev/console; do
  [ -w "$console" ] && printf '%s\\n' "$line" > "$console" 2>/dev/null
done
logger -t yc-vpn "$line"
exit 0
"""

_READY_SERVICE: Final = f"""\
[Unit]
Description=Report on the serial console whether WireGuard came up
Wants=wg-quick@wg0.service
After=wg-quick@wg0.service

[Service]
Type=oneshot
ExecStart={_READY_SCRIPT_PATH}

[Install]
WantedBy=multi-user.target
"""

_IDLE_TIMER: Final = """\
[Unit]
Description=Check every few minutes whether the VPN server is idle

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
"""


def _file(path: str, content: str, permissions: str) -> cloud_config_pb2.WriteFile:
    return cloud_config_pb2.WriteFile(
        path=path,
        content=base64.b64encode(content.encode()).decode(),
        owner="root:root",
        permissions=permissions,
        encoding=_FILE_ENCODING,
    )


def _command(*argv: str) -> ListValue:
    command = ListValue()
    command.extend(argv)
    return command


def render_user_data(
    *, wireguard_config: str, ssh_public_key: str | None, idle_timeout_seconds: int
) -> str:
    write_files = [
        _file("/etc/sysctl.d/99-yc-vpn.conf", "net.ipv4.ip_forward = 1\n", "0644"),
        _file("/etc/wireguard/wg0.conf", wireguard_config, "0600"),
        _file(_READY_SCRIPT_PATH, _READY_SCRIPT, "0755"),
        _file(f"/etc/systemd/system/{_READY_UNIT}.service", _READY_SERVICE, "0644"),
    ]
    runcmd = [
        _command("sysctl", "--system"),
        _command("systemctl", "daemon-reload"),
        _command("systemctl", "enable", "--now", "wg-quick@wg0.service"),
    ]
    if idle_timeout_seconds > 0:
        write_files += [
            _file(_IDLE_SCRIPT_PATH, _idle_script(idle_timeout_seconds), "0755"),
            _file(f"/etc/systemd/system/{_IDLE_UNIT}.service", _IDLE_SERVICE, "0644"),
            _file(f"/etc/systemd/system/{_IDLE_UNIT}.timer", _IDLE_TIMER, "0644"),
        ]
        runcmd.append(_command("systemctl", "enable", "--now", f"{_IDLE_UNIT}.timer"))
    runcmd += [
        _command("systemctl", "enable", f"{_READY_UNIT}.service"),
        _command("systemctl", "start", f"{_READY_UNIT}.service"),
    ]
    document = cloud_config_pb2.CloudConfig(
        package_update=True,
        packages=["wireguard", "iptables"],
        write_files=write_files,
        runcmd=runcmd,
        ssh_pwauth=False,
    )
    if ssh_public_key is not None:
        user = document.users.add(
            name=SSH_USER,
            sudo="ALL=(ALL) NOPASSWD:ALL",
            ssh_authorized_keys=[ssh_public_key],
        )
        # Set apart from the call, where ruff's S604 takes shell= for subprocess.
        user.shell = "/bin/bash"
    user_data = "#cloud-config\n" + to_json(document, indent=2) + "\n"
    if _SUBSTITUTED in user_data:
        raise UserDataError(_substitution_message(ssh_public_key))
    return user_data


def check_ssh_public_key(ssh_public_key: str) -> None:
    if _SUBSTITUTED in ssh_public_key:
        raise UserDataError(_substitution_message(ssh_public_key))


def _substitution_message(ssh_public_key: str | None) -> str:
    message = (
        f"the server's user data contains {_SUBSTITUTED!r}, which yc would replace "
        "with an environment variable"
    )
    if ssh_public_key is not None and _SUBSTITUTED in ssh_public_key:
        return f"{message}; it comes from the SSH public key, so remove it from there"
    return message


@dataclass(frozen=True)
class BootReport:
    ready: bool
    at: datetime
    reason: str = ""


def boot_report(serial_output: str, since: datetime | None) -> BootReport | None:
    """Return the last report of the current boot printed at or after ``since``.

    The current boot is the output after the last kernel banner, so a report
    left by an earlier boot is ignored even when ``since`` is not known.
    """
    latest: BootReport | None = None
    for line in _REPORT.finditer(_current_boot(serial_output)):
        report = _parse_report(line)
        if report is None:
            continue
        if _is_recent(report.at, since):
            latest = report
    return latest


def boot_finished(serial_output: str, since: datetime | None) -> bool:
    """Tell whether the current boot finished at or after ``since`` without a report.

    A report before the final line counts whatever its time, so a previous boot
    whose report falls just outside the skew is not taken for an unreported one.
    """
    boot = _current_boot(serial_output)
    first_report = next(
        (
            line.start()
            for line in _REPORT.finditer(boot)
            if _parse_report(line) is not None
        ),
        len(boot),
    )
    for line in _FINISHED.finditer(boot, endpos=first_report):
        try:
            at = parsedate_to_datetime(line["at"])
        except ValueError:
            continue
        # RFC 2822 writes UTC without a known local offset as -0000, which parses naive.
        if _is_recent(at if at.tzinfo is not None else at.replace(tzinfo=UTC), since):
            return True
    return False


def _current_boot(serial_output: str) -> str:
    banners = list(_KERNEL_BANNER.finditer(serial_output))
    return serial_output[banners[-1].end() :] if banners else serial_output


def _is_recent(at: datetime, since: datetime | None) -> bool:
    return since is None or at >= since - CLOCK_SKEW


def _parse_report(line: re.Match[str]) -> BootReport | None:
    ready = line["ready"]
    epoch = ready if ready is not None else line["failed"]
    try:
        at = datetime.fromtimestamp(int(epoch), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if ready is not None:
        return BootReport(ready=True, at=at)
    return BootReport(ready=False, at=at, reason=line["reason"].strip())
