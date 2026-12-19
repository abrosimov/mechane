"""The ``yc-vpn`` command line: up, status, stop, qr, move-keys and destroy."""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

import segno

from mechane_yc_vpn.cloud import Cloud
from mechane_yc_vpn.config import ConfigStore, default_config_directory
from mechane_yc_vpn.deployment import (
    Deployment,
    DestroyPlan,
    Environment,
    StoreChoiceRequiredError,
    UpRequest,
    UpResult,
    load_client_config,
    move_keys,
)
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.settings import (
    DEFAULT_CLIENTS,
    DEFAULT_DNS,
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_NETWORK_PREFIX,
    DEFAULT_PORT,
    SettingsOverrides,
    format_duration,
    parse_duration,
)
from mechane_yc_vpn.stores import (
    DEFAULT_OPENBAO_MOUNT,
    DEFAULT_OPENBAO_PATH,
    STORE_KINDS,
    StoreChoice,
    StoreKind,
    open_store,
    parse_store_kind,
)
from mechane_yc_vpn.yc import YcCli
from mechane_yc_vpn.zones import DEFAULT_ZONES

DEFAULT_SSH_KEY: Final = Path("~/.ssh/id_ed25519.pub")
EXIT_ERROR: Final = 1
EXIT_INTERRUPTED: Final = 130
_YES: Final = frozenset({"y", "yes"})


class Arguments(argparse.Namespace):
    command: str = ""
    zones: tuple[str, ...] = DEFAULT_ZONES
    port: int | None = None
    network_prefix: str | None = None
    clients: int | None = None
    dns: str | None = None
    idle_timeout: int | None = None
    qr: int = 0
    ssh_key: Path | None = None
    store: StoreKind | None = None
    openbao_mount: str | None = None
    openbao_path: str | None = None
    number: int = 0
    text: bool = False
    yes: bool = False


def _store_kind(text: str) -> StoreKind:
    try:
        return parse_store_kind(text)
    except YcVpnError as err:
        raise argparse.ArgumentTypeError(str(err)) from err


def _duration(text: str) -> int:
    try:
        return parse_duration(text)
    except YcVpnError as err:
        raise argparse.ArgumentTypeError(str(err)) from err


def _whole_number(text: str) -> int:
    try:
        value = int(text)
    except ValueError as err:
        msg = f"{text!r} is not a whole number"
        raise argparse.ArgumentTypeError(msg) from err
    if value < 0:
        msg = f"{value} is negative"
        raise argparse.ArgumentTypeError(msg)
    return value


def _zone_list(text: str) -> tuple[str, ...]:
    zones = tuple(
        dict.fromkeys(item.strip() for item in text.split(",") if item.strip())
    )
    if not zones:
        msg = "expected at least one zone, such as ru-central1-a"
        raise argparse.ArgumentTypeError(msg)
    return zones


def _add_store_options(
    parser: argparse.ArgumentParser, *, required: bool, help_text: str
) -> None:
    _ = parser.add_argument(
        "--store",
        type=_store_kind,
        required=required,
        metavar="|".join(STORE_KINDS),
        help=help_text,
    )
    _ = parser.add_argument(
        "--openbao-mount",
        metavar="MOUNT",
        help=f"KV v2 mount for --store openbao (default: {DEFAULT_OPENBAO_MOUNT})",
    )
    _ = parser.add_argument(
        "--openbao-path",
        metavar="PATH",
        help=f"secret path for --store openbao (default: {DEFAULT_OPENBAO_PATH})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yc-vpn",
        description=(
            "A WireGuard VPN on one preemptible Yandex Cloud VM with a static IP. "
            "The VM powers itself off when idle; `up` wakes it again."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    up = commands.add_parser(
        "up", help="start the VPN, creating it first if it does not exist"
    )
    _ = up.add_argument(
        "--zones",
        type=_zone_list,
        default=DEFAULT_ZONES,
        help=(
            "comma-separated zones to try in order "
            f"(default: {','.join(DEFAULT_ZONES)})"
        ),
    )
    _ = up.add_argument(
        "--port",
        type=_whole_number,
        help=f"UDP port WireGuard listens on (default: {DEFAULT_PORT})",
    )
    _ = up.add_argument(
        "--network-prefix",
        help=(
            "first three octets of the tunnel network "
            f"(default: {DEFAULT_NETWORK_PREFIX})"
        ),
    )
    _ = up.add_argument(
        "--clients",
        type=_whole_number,
        help=f"number of client configs (default: {DEFAULT_CLIENTS})",
    )
    _ = up.add_argument(
        "--dns", help=f"DNS server the clients use (default: {DEFAULT_DNS})"
    )
    _ = up.add_argument(
        "--idle-timeout",
        type=_duration,
        metavar="DURATION",
        help=(
            "power the VM off after this long without a client, such as 45m or 2h; "
            f"0 never (default: {format_duration(DEFAULT_IDLE_TIMEOUT_SECONDS)})"
        ),
    )
    _ = up.add_argument(
        "--qr",
        type=_whole_number,
        default=0,
        metavar="N",
        help="print the configs of the first N clients as QR codes (default: 0)",
    )
    _ = up.add_argument(
        "--ssh-key",
        type=Path,
        metavar="PATH",
        help=(
            "public key for a debugging SSH user yc-user, used only when the VM is "
            f"created (default: {DEFAULT_SSH_KEY}, skipped when absent)"
        ),
    )
    _add_store_options(
        up,
        required=False,
        help_text="where to keep the keys; asked once, then remembered",
    )

    _ = commands.add_parser("status", help="show the instance, its IP and settings")
    _ = commands.add_parser("stop", help="stop the instance; disk and IP stay")

    qr = commands.add_parser(
        "qr", help="print client N's config as a QR code, without the cloud"
    )
    _ = qr.add_argument("number", type=_whole_number, metavar="N")
    _ = qr.add_argument(
        "--text",
        action="store_true",
        help="print the WireGuard config text instead of a QR code",
    )

    move = commands.add_parser(
        "move-keys",
        help="move the keys to another store, keeping the VM; without the cloud",
    )
    _add_store_options(move, required=True, help_text="the store to move the keys to")

    destroy = commands.add_parser(
        "destroy",
        help="delete the instance, its disk, the static IP, the keys and settings",
    )
    _ = destroy.add_argument(
        "--yes", action="store_true", help="delete without asking for confirmation"
    )
    return parser


def _requested_store(arguments: Arguments) -> StoreChoice | None:
    openbao_options = (arguments.openbao_mount, arguments.openbao_path)
    if arguments.store != "openbao" and any(
        option is not None for option in openbao_options
    ):
        msg = "--openbao-mount and --openbao-path need --store openbao"
        raise YcVpnError(msg)
    if arguments.store is None:
        return None
    return StoreChoice(
        arguments.store,
        openbao_mount=arguments.openbao_mount or DEFAULT_OPENBAO_MOUNT,
        openbao_path=arguments.openbao_path or DEFAULT_OPENBAO_PATH,
    )


def _up_request(arguments: Arguments, store: StoreChoice | None) -> UpRequest:
    explicit_key = arguments.ssh_key
    key = DEFAULT_SSH_KEY if explicit_key is None else explicit_key
    return UpRequest(
        overrides=SettingsOverrides(
            port=arguments.port,
            network_prefix=arguments.network_prefix,
            clients=arguments.clients,
            dns=arguments.dns,
            idle_timeout_seconds=arguments.idle_timeout,
        ),
        zones=arguments.zones,
        qr_codes=arguments.qr,
        ssh_key=key.expanduser(),
        ssh_key_optional=explicit_key is None,
        store=store,
    )


def _ask_store(ask: Callable[[str], str]) -> StoreChoice:
    choices = "/".join(STORE_KINDS)
    while True:
        try:
            answer = ask(f"where should yc-vpn keep its keys? [{choices}] ")
        except EOFError as err:
            raise StoreChoiceRequiredError from err
        try:
            return StoreChoice(parse_store_kind(answer))
        except YcVpnError as err:
            print(err)


def _print_qr(config: str) -> None:
    segno.make(config, error="m").terminal(compact=True)


def _print_up_result(result: UpResult) -> None:
    print(f"VPN endpoint {result.endpoint} in {result.zone}")
    for number, config in enumerate(result.client_configs, start=1):
        print(f"\nclient {number}:")
        _print_qr(config)
    print(
        f"client configs: `yc-vpn qr N` for a QR code, `yc-vpn qr N --text` for "
        f"the file, N from 1 to {result.clients}"
    )


def _up(
    deployment: Deployment, arguments: Arguments, requested: StoreChoice | None
) -> UpResult:
    try:
        return deployment.up(_up_request(arguments, requested))
    except StoreChoiceRequiredError:
        if not sys.stdin.isatty():
            raise
    return deployment.up(_up_request(arguments, _ask_store(input)))


def _qr(arguments: Arguments) -> None:
    config = load_client_config(
        ConfigStore(default_config_directory()), open_store, arguments.number
    )
    if arguments.text:
        print(config, end="")
    else:
        _print_qr(config)


def _confirm_destroy(plan: DestroyPlan, ask: Callable[[str], str]) -> bool:
    print("this deletes:")
    for line in plan.describe():
        print(f"  {line}")
    try:
        answer = ask("continue? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in _YES


def _move_keys(target: StoreChoice | None) -> None:
    if target is None:
        raise StoreChoiceRequiredError
    move_keys(ConfigStore(default_config_directory()), open_store, target, print)


def _run(arguments: Arguments) -> None:
    if arguments.command == "qr":
        _qr(arguments)
        return
    requested = _requested_store(arguments)
    if arguments.command == "move-keys":
        _move_keys(requested)
        return
    cloud = Cloud(YcCli.from_path())
    _ = cloud.folder_id()
    deployment = Deployment(
        Environment(
            cloud=cloud,
            configs=ConfigStore(default_config_directory()),
            open_store=open_store,
            say=print,
        )
    )
    match arguments.command:
        case "up":
            _print_up_result(_up(deployment, arguments, requested))
        case "status":
            deployment.status()
        case "stop":
            deployment.stop()
        case "destroy":
            plan = deployment.destroy_plan()
            if plan.is_empty:
                print("nothing to destroy")
            elif arguments.yes or _confirm_destroy(plan, input):
                deployment.destroy(plan)
            else:
                print("nothing deleted")
        case _:
            msg = f"unknown command {arguments.command!r}"
            raise YcVpnError(msg)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv, namespace=Arguments())
    try:
        _run(arguments)
    except YcVpnError as err:
        print(f"yc-vpn: error: {err}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("yc-vpn: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    return 0
