"""Where the master key lives: the macOS keychain, OpenBao, or the keyring CLI.

The master key never appears in a process argument list, which any local user
can read: ``security`` gets it as an interactive-mode command on stdin,
``keyring set`` reads it from its piped stdin, and OpenBao receives it in an
HTTPS request body.
"""

import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol
from urllib.parse import quote, urlsplit

from google.protobuf.json_format import ParseError

from mechane.yc_vpn.openbao.v1 import kv_pb2
from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import parse_object, to_json
from mechane_yc_vpn.yc import JsonValue

type StoreKind = Literal["keychain", "openbao", "keyring"]

STORE_KINDS: Final[tuple[StoreKind, ...]] = ("keychain", "openbao", "keyring")
SERVICE: Final = "yc-vpn"
ACCOUNT: Final = "master-key"
DEFAULT_OPENBAO_MOUNT: Final = "secret"
DEFAULT_OPENBAO_PATH: Final = "yc-vpn"
OPENBAO_FIELD: Final = "master_key"
# A keychain or keyring backend may show an unlock dialog and wait for the user.
COMMAND_TIMEOUT: Final = 120.0
OPENBAO_TIMEOUT: Final = 30.0

_KEYCHAIN_LABEL: Final = "yc-vpn WireGuard master key"
_KEYCHAIN_ITEM_NOT_FOUND: Final = 44
_HTTP_NOT_FOUND: Final = 404
_HTTP_OK_MIN: Final = 200
_HTTP_OK_MAX: Final = 299
_ERROR_EXCERPT: Final = 200
_BASE64: Final = re.compile(r"[A-Za-z0-9+/=]+")
_PATH_SEGMENT: Final = re.compile(r"[A-Za-z0-9._-]+")


class StoreError(YcVpnError):
    pass


@dataclass(frozen=True)
class StoreChoice:
    kind: StoreKind
    openbao_mount: str = DEFAULT_OPENBAO_MOUNT
    openbao_path: str = DEFAULT_OPENBAO_PATH

    def __post_init__(self) -> None:
        if self.kind == "openbao":
            _check_openbao_path(self.openbao_mount, "mount")
            _check_openbao_path(self.openbao_path, "path")

    @property
    def location(self) -> tuple[str, ...]:
        # OpenBaoStore strips the slashes, so "secret/" and "secret" are one place.
        if self.kind == "openbao":
            return (
                self.kind,
                self.openbao_mount.strip("/"),
                self.openbao_path.strip("/"),
            )
        return (self.kind,)

    def describe(self) -> str:
        match self.kind:
            case "keychain":
                return f"the macOS login keychain (service {SERVICE})"
            case "keyring":
                return f"the keyring CLI (service {SERVICE}, user {ACCOUNT})"
            case "openbao":
                return f"OpenBao KV v2 at {self.openbao_mount}/{self.openbao_path}"


def parse_store_kind(text: str) -> StoreKind:
    match text.strip().lower():
        case "keychain":
            return "keychain"
        case "openbao":
            return "openbao"
        case "keyring":
            return "keyring"
        case other:
            msg = f"store {other!r} is not one of {', '.join(STORE_KINDS)}"
            raise StoreError(msg)


def _check_openbao_path(value: str, what: str) -> None:
    segments = value.strip("/").split("/")
    if not all(
        _PATH_SEGMENT.fullmatch(part) and part not in {".", ".."} for part in segments
    ):
        msg = f"OpenBao {what} {value!r} is not slash-separated names"
        raise StoreError(msg)


class SecretStore(Protocol):
    def load(self) -> str | None: ...

    def save(self, secret: str) -> None: ...

    def delete(self) -> None: ...


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, stdin: str | None, timeout: float
    ) -> CommandResult: ...


def run_command(
    argv: Sequence[str], *, stdin: str | None, timeout: float
) -> CommandResult:
    try:
        completed = subprocess.run(
            list(argv),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        msg = f"{Path(argv[0]).name} gave no answer within {timeout:.0f} s"
        raise StoreError(msg) from err
    except OSError as err:
        msg = f"cannot run {argv[0]}: {err}"
        raise StoreError(msg) from err
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def _executable(name: str, hint: str) -> str:
    found = shutil.which(name)
    if found is None:
        msg = f"`{name}` is not on PATH; {hint}"
        raise StoreError(msg)
    return found


def _check_secret(secret: str) -> None:
    if _BASE64.fullmatch(secret) is None:
        msg = "refusing to store a master key that is not base64"
        raise StoreError(msg)


def _failure(result: CommandResult, tool: str, action: str) -> StoreError:
    # stdout is left out: on a read it may hold the key.
    detail = result.stderr.strip().splitlines()
    reason = detail[-1] if detail else f"exit code {result.returncode}"
    return StoreError(f"{tool} could not {action} the master key: {reason}")


class KeychainStore:
    def __init__(self, run: CommandRunner = run_command) -> None:
        self.__run = run

    def load(self) -> str | None:
        result = self.__run(
            [
                self.__security(),
                "find-generic-password",
                "-s",
                SERVICE,
                "-a",
                ACCOUNT,
                "-w",
            ],
            stdin=None,
            timeout=COMMAND_TIMEOUT,
        )
        if result.returncode == _KEYCHAIN_ITEM_NOT_FOUND:
            return None
        if result.returncode != 0:
            raise _failure(result, "security", "read")
        return result.stdout.strip()

    def save(self, secret: str) -> None:
        _check_secret(secret)
        command = (
            f'add-generic-password -U -s {SERVICE} -a {ACCOUNT} -l "{_KEYCHAIN_LABEL}" '
            f"-w {secret}\n"
        )
        result = self.__run(
            [self.__security(), "-i"], stdin=command, timeout=COMMAND_TIMEOUT
        )
        if result.returncode != 0:
            raise _failure(result, "security", "store")

    def delete(self) -> None:
        result = self.__run(
            [
                self.__security(),
                "delete-generic-password",
                "-s",
                SERVICE,
                "-a",
                ACCOUNT,
            ],
            stdin=None,
            timeout=COMMAND_TIMEOUT,
        )
        if result.returncode not in {0, _KEYCHAIN_ITEM_NOT_FOUND}:
            raise _failure(result, "security", "delete")

    @staticmethod
    def __security() -> str:
        return _executable("security", "the keychain store works on macOS only")


class KeyringStore:
    def __init__(self, run: CommandRunner = run_command) -> None:
        self.__run = run

    def load(self) -> str | None:
        result = self.__run(
            [self.__keyring(), "get", SERVICE, ACCOUNT],
            stdin=None,
            timeout=COMMAND_TIMEOUT,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        if not result.stderr.strip() and not result.stdout.strip():
            return None
        raise _failure(result, "keyring", "read")

    def save(self, secret: str) -> None:
        _check_secret(secret)
        result = self.__run(
            [self.__keyring(), "set", SERVICE, ACCOUNT],
            stdin=secret,
            timeout=COMMAND_TIMEOUT,
        )
        if result.returncode != 0:
            raise _failure(result, "keyring", "store")

    def delete(self) -> None:
        result = self.__run(
            [self.__keyring(), "del", SERVICE, ACCOUNT],
            stdin=None,
            timeout=COMMAND_TIMEOUT,
        )
        if result.returncode != 0 and self.load() is not None:
            raise _failure(result, "keyring", "delete")

    @staticmethod
    def __keyring() -> str:
        return _executable("keyring", "install it with `uv tool install keyring`")


@dataclass(frozen=True)
class OpenBaoConnection:
    host: str
    port: int | None
    base_path: str
    token: str
    ca_file: str | None


def _variable(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(f"BAO_{name}") or environ.get(f"VAULT_{name}")
    return value.strip() if value and value.strip() else None


def _read_token(environ: Mapping[str, str], home: Path) -> str:
    token = _variable(environ, "TOKEN")
    if token is not None:
        return token
    token_path = _variable(environ, "TOKEN_PATH")
    path = Path(token_path).expanduser() if token_path else home / ".vault-token"
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        token = ""
    except OSError as err:
        msg = f"cannot read the OpenBao token file {path}: {err}"
        raise StoreError(msg) from err
    if not token:
        msg = f"no OpenBao token: set BAO_TOKEN or run `bao login` (it writes {path})"
        raise StoreError(msg)
    return token


def openbao_connection(environ: Mapping[str, str], home: Path) -> OpenBaoConnection:
    address = _variable(environ, "ADDR")
    if address is None:
        msg = "BAO_ADDR is not set; export the https:// address of the OpenBao server"
        raise StoreError(msg)
    parts = urlsplit(address)
    if parts.scheme != "https" or not parts.hostname:
        msg = f"BAO_ADDR {address!r} is not an https:// address; the key needs TLS"
        raise StoreError(msg)
    ca_file = _variable(environ, "CACERT")
    if ca_file is not None and not Path(ca_file).expanduser().is_file():
        msg = f"BAO_CACERT {ca_file} is not a file"
        raise StoreError(msg)
    return OpenBaoConnection(
        host=parts.hostname,
        port=parts.port,
        base_path=parts.path.rstrip("/"),
        token=_read_token(environ, home),
        ca_file=str(Path(ca_file).expanduser()) if ca_file is not None else None,
    )


def parse_openbao_secret(document: JsonValue) -> str:
    try:
        answer = parse_object(document, kv_pb2.ReadSecretResponse())
    except ParseError as err:
        # The schema's error quotes the offending value, which may be the key.
        msg = "OpenBao answered with a KV v2 secret of an unexpected shape"
        raise StoreError(msg) from err
    if not answer.HasField("data"):
        msg = "OpenBao answered without a data object"
        raise StoreError(msg)
    if not answer.data.HasField("data"):
        msg = "the OpenBao answer has no KV v2 data object"
        raise StoreError(msg)
    secret = answer.data.data
    if not secret.HasField(OPENBAO_FIELD):
        msg = f"the OpenBao secret has no string field {OPENBAO_FIELD!r}"
        raise StoreError(msg)
    return secret.master_key


def _openbao_errors(body: str) -> str:
    excerpt = body.strip()[:_ERROR_EXCERPT]
    try:
        document: JsonValue = json.loads(body)
        answer = parse_object(document, kv_pb2.ErrorResponse())
    except (json.JSONDecodeError, ParseError):
        return excerpt
    return "; ".join(answer.errors) or excerpt


class OpenBaoStore:
    def __init__(
        self,
        choice: StoreChoice,
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> None:
        self.__mount = choice.openbao_mount.strip("/")
        self.__path = choice.openbao_path.strip("/")
        self.__environ = os.environ if environ is None else environ
        self.__home = Path.home() if home is None else home

    def load(self) -> str | None:
        status, body = self.__request("GET", "data", None)
        if status == _HTTP_NOT_FOUND:
            return None
        self.__check(status, body, "read")
        try:
            document: JsonValue = json.loads(body)
        except json.JSONDecodeError as err:
            msg = f"OpenBao answered with invalid JSON: {err}"
            raise StoreError(msg) from err
        return parse_openbao_secret(document)

    def save(self, secret: str) -> None:
        body = kv_pb2.WriteSecretRequest(data=kv_pb2.Secret(master_key=secret))
        status, answer = self.__request("POST", "data", to_json(body, indent=None))
        self.__check(status, answer, "store")

    def delete(self) -> None:
        status, answer = self.__request("DELETE", "metadata", None)
        if status != _HTTP_NOT_FOUND:
            self.__check(status, answer, "delete")

    def __check(self, status: int, body: str, action: str) -> None:
        if not _HTTP_OK_MIN <= status <= _HTTP_OK_MAX:
            msg = (
                f"OpenBao could not {action} {self.__mount}/{self.__path}: "
                f"HTTP {status}: {_openbao_errors(body)}"
            )
            raise StoreError(msg)

    def __request(self, method: str, kind: str, body: str | None) -> tuple[int, str]:
        connection = openbao_connection(self.__environ, self.__home)
        path = "/".join(
            quote(part, safe="")
            for part in (*self.__mount.split("/"), kind, *self.__path.split("/"))
        )
        context = ssl.create_default_context(cafile=connection.ca_file)
        client = http.client.HTTPSConnection(
            connection.host,
            connection.port,
            timeout=OPENBAO_TIMEOUT,
            context=context,
        )
        headers = {"X-Vault-Token": connection.token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            client.request(
                method, f"{connection.base_path}/v1/{path}", body=body, headers=headers
            )
            response = client.getresponse()
            return response.status, response.read().decode("utf-8", errors="replace")
        except (OSError, http.client.HTTPException) as err:
            msg = f"cannot reach OpenBao at {connection.host}: {err}"
            raise StoreError(msg) from err
        finally:
            client.close()


def open_store(choice: StoreChoice) -> SecretStore:
    match choice.kind:
        case "keychain":
            return KeychainStore()
        case "keyring":
            return KeyringStore()
        case "openbao":
            return OpenBaoStore(choice)
