"""The server's whole configuration as cloud-init user data, and its boot report.

The document is JSON after the ``#cloud-config`` header: JSON is valid YAML,
and the protobuf JSON printer of ``mechane.yc_vpn.cloudinit.v1.CloudConfig``
quotes every value correctly without a YAML library.

cloud-init applies the files and commands once per instance. The unit
``yc-vpn-ready.service`` runs on every boot after ``wg-quick@wg0`` and writes
one line to the serial console: ``yc-vpn ready at <epoch>`` when WireGuard is
active, ``yc-vpn failed at <epoch>: <reason>`` when it is not. It only *wants*
``wg-quick@wg0`` rather than requiring it, so that it still runs, and reports,
when WireGuard fails. On the first boot it is enabled and started by ``runcmd``
after WireGuard, so it never reports before cloud-init has set WireGuard up.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from google.protobuf.struct_pb2 import ListValue

from mechane.yc_vpn.cloudinit.v1 import cloud_config_pb2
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
        path=path, content=content, owner="root:root", permissions=permissions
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
    return "#cloud-config\n" + to_json(document, indent=2) + "\n"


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
    banners = list(_KERNEL_BANNER.finditer(serial_output))
    current = serial_output[banners[-1].end() :] if banners else serial_output
    latest: BootReport | None = None
    for line in _REPORT.finditer(current):
        report = _parse_report(line)
        if report is None:
            continue
        if since is None or report.at >= since - CLOCK_SKEW:
            latest = report
    return latest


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
