"""The keychain, keyring and OpenBao stores of the master key.

The keychain and keyring stores run against a fake command runner, so neither
``security`` nor ``keyring`` is ever started; OpenBao runs against a local
HTTPS server whose certificate is signed by a CA made for the test.
"""

import base64
import json
import re
import ssl
import threading
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from mechane_yc_vpn.messages import JsonValue
from mechane_yc_vpn.stores import (
    CommandResult,
    KeychainStore,
    KeyringStore,
    OpenBaoConnection,
    OpenBaoStore,
    SecretStore,
    StoreChoice,
    StoreError,
    openbao_connection,
    parse_openbao_secret,
)

MASTER = base64.b64encode(bytes(range(32))).decode()
LOCKED = "security: SecKeychainItemAdd: User interaction is not allowed."
SESSION = "s.test-session"
DATA_PATH = "/v1/secret/data/yc-vpn"
METADATA_PATH = "/v1/secret/metadata/yc-vpn"


@dataclass(frozen=True)
class Call:
    argv: tuple[str, ...]
    stdin: str | None


class FakeRunner:
    def __init__(self, *results: CommandResult) -> None:
        self.__results = list(results)
        self.calls: list[Call] = []
        self.timeouts: list[float] = []

    def __call__(
        self, argv: Sequence[str], *, stdin: str | None, timeout: float
    ) -> CommandResult:
        self.calls.append(Call(tuple(argv), stdin))
        self.timeouts.append(timeout)
        return self.__results.pop(0)


@dataclass(frozen=True)
class Tools:
    security: Path
    keyring: Path


@pytest.fixture
def tools(install: Callable[[str, str], Path]) -> Tools:
    return Tools(
        security=install("security", "exit 99\n"),
        keyring=install("keyring", "exit 99\n"),
    )


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(0, stdout, "")


def test_keychain_save_passes_the_key_in_a_command_on_stdin(tools: Tools) -> None:
    runner = FakeRunner(ok())

    KeychainStore(runner).save(MASTER)

    [call] = runner.calls
    assert call.argv == (str(tools.security), "-i")
    assert all(MASTER not in part for part in call.argv)
    assert call.stdin is not None
    assert call.stdin.startswith("add-generic-password -U -s yc-vpn -a master-key")
    assert call.stdin.endswith(f" -w {MASTER}\n")


@pytest.mark.usefixtures("tools")
def test_keychain_load_without_an_item_gives_none() -> None:
    assert KeychainStore(FakeRunner(CommandResult(44, "", "not found"))).load() is None


@pytest.mark.usefixtures("tools")
def test_keychain_load_gives_the_stripped_password() -> None:
    assert KeychainStore(FakeRunner(ok(f"{MASTER}\n"))).load() == MASTER


@pytest.mark.usefixtures("tools")
def test_keychain_delete_without_an_item_succeeds() -> None:
    runner = FakeRunner(CommandResult(44, "", "The specified item could not be found"))

    KeychainStore(runner).delete()

    assert len(runner.calls) == 1


def load(store: SecretStore) -> None:
    _ = store.load()


def save(store: SecretStore) -> None:
    store.save(MASTER)


def delete(store: SecretStore) -> None:
    store.delete()


@pytest.mark.usefixtures("tools")
@pytest.mark.parametrize("operation", [load, save, delete])
def test_keychain_failure_reports_stderr_and_never_stdout(
    operation: Callable[[SecretStore], None],
) -> None:
    runner = FakeRunner(CommandResult(1, f"{MASTER}\n", f"{LOCKED}\n"))

    with pytest.raises(StoreError) as caught:
        operation(KeychainStore(runner))

    assert LOCKED in str(caught.value)
    assert MASTER not in str(caught.value)


def test_keyring_save_passes_the_key_on_stdin(tools: Tools) -> None:
    runner = FakeRunner(ok())

    KeyringStore(runner).save(MASTER)

    assert runner.calls == [
        Call((str(tools.keyring), "set", "yc-vpn", "master-key"), MASTER)
    ]


@pytest.mark.usefixtures("tools")
def test_keyring_get_failing_silently_means_no_key() -> None:
    assert KeyringStore(FakeRunner(CommandResult(1, "", ""))).load() is None


@pytest.mark.usefixtures("tools")
def test_keyring_get_failing_with_a_message_raises_it() -> None:
    message = "keyring.errors.KeyringLocked: Failed to unlock the keyring!"
    runner = FakeRunner(CommandResult(1, "", f"{message}\n"))

    with pytest.raises(StoreError, match=message):
        _ = KeyringStore(runner).load()


@pytest.mark.usefixtures("tools")
def test_keyring_delete_that_fails_without_a_key_left_succeeds() -> None:
    runner = FakeRunner(
        CommandResult(1, "", "keyring.errors.PasswordDeleteError: not found\n"),
        CommandResult(1, "", ""),
    )

    KeyringStore(runner).delete()

    assert [call.argv[1] for call in runner.calls] == ["del", "get"]


@pytest.mark.usefixtures("tools")
def test_keyring_delete_that_fails_with_the_key_left_raises() -> None:
    runner = FakeRunner(
        CommandResult(1, "", "keyring.errors.PasswordDeleteError: denied\n"),
        ok(f"{MASTER}\n"),
    )

    with pytest.raises(StoreError, match="denied"):
        KeyringStore(runner).delete()


@pytest.mark.parametrize(
    ("make", "message"),
    [
        pytest.param(KeychainStore, "`security` is not on PATH", id="security"),
        pytest.param(
            KeyringStore,
            "`keyring` is not on PATH; install it with `uv tool install keyring`",
            id="keyring",
        ),
    ],
)
def test_a_store_whose_tool_is_not_on_path_names_the_tool(
    make: Callable[[FakeRunner], SecretStore], message: str
) -> None:
    runner = FakeRunner()

    with pytest.raises(StoreError, match=message):
        _ = make(runner).load()

    assert runner.calls == []


@pytest.mark.usefixtures("tools")
@pytest.mark.parametrize("make", [KeychainStore, KeyringStore])
@pytest.mark.parametrize(
    "secret", ["not base64!", f"{MASTER}\ndelete-keychain login.keychain"]
)
def test_saving_a_secret_that_is_not_base64_runs_no_command(
    make: Callable[[FakeRunner], SecretStore], secret: str
) -> None:
    runner = FakeRunner()

    with pytest.raises(StoreError, match="not base64"):
        make(runner).save(secret)

    assert runner.calls == []


def test_openbao_connection_needs_an_address(home_dir: Path) -> None:
    with pytest.raises(StoreError, match="BAO_ADDR is not set"):
        _ = openbao_connection({"BAO_TOKEN": SESSION}, home_dir)


def test_openbao_connection_refuses_plain_http(home_dir: Path) -> None:
    environ = {"BAO_ADDR": "http://bao.example:8200", "BAO_TOKEN": SESSION}

    with pytest.raises(StoreError, match="is not an https:// address"):
        _ = openbao_connection(environ, home_dir)


def test_openbao_connection_falls_back_to_vault_variables(
    tmp_path: Path, home_dir: Path
) -> None:
    ca_file = tmp_path / "ca.pem"
    _ = ca_file.write_text("unused", encoding="utf-8")
    environ = {
        "VAULT_ADDR": "https://vault.example:8200/prefix/",
        "VAULT_TOKEN": SESSION,
        "VAULT_CACERT": str(ca_file),
    }

    assert openbao_connection(environ, home_dir) == OpenBaoConnection(
        host="vault.example",
        port=8200,
        base_path="/prefix",
        token=SESSION,
        ca_file=str(ca_file),
    )


ADDRESS = {"BAO_ADDR": "https://bao.example"}


def test_openbao_token_variable_beats_the_token_file(home_dir: Path) -> None:
    _ = (home_dir / ".vault-token").write_text("from-file\n", encoding="utf-8")
    environ = {**ADDRESS, "BAO_TOKEN": SESSION}

    assert openbao_connection(environ, home_dir).token == SESSION


def test_openbao_token_path_is_read_instead_of_the_home_file(
    tmp_path: Path, home_dir: Path
) -> None:
    _ = (home_dir / ".vault-token").write_text("from-home\n", encoding="utf-8")
    token_file = tmp_path / "token"
    expected = "from-token-path"
    _ = token_file.write_text(f"{expected}\n", encoding="utf-8")
    environ = {**ADDRESS, "BAO_TOKEN_PATH": str(token_file)}

    assert openbao_connection(environ, home_dir).token == expected


def test_openbao_token_comes_from_the_home_file_otherwise(home_dir: Path) -> None:
    expected = "from-home"
    _ = (home_dir / ".vault-token").write_text(f"{expected}\n", encoding="utf-8")

    assert openbao_connection(ADDRESS, home_dir).token == expected


def test_openbao_without_a_token_suggests_bao_login(home_dir: Path) -> None:
    with pytest.raises(StoreError, match="run `bao login`"):
        _ = openbao_connection(ADDRESS, home_dir)


def test_openbao_ca_certificate_must_be_a_file(tmp_path: Path, home_dir: Path) -> None:
    environ = {
        **ADDRESS,
        "BAO_TOKEN": SESSION,
        "BAO_CACERT": str(tmp_path / "missing.pem"),
    }

    with pytest.raises(StoreError, match=re.escape("missing.pem is not a file")):
        _ = openbao_connection(environ, home_dir)


def test_parse_openbao_secret_reads_the_kv_v2_field() -> None:
    assert parse_openbao_secret({"data": {"data": {"master_key": "x"}}}) == "x"


def test_parse_openbao_secret_without_the_field_raises() -> None:
    with pytest.raises(StoreError, match="no string field 'master_key'"):
        _ = parse_openbao_secret({"data": {"data": {"other": "x"}}})


def test_parse_openbao_secret_ignores_what_the_schema_does_not_declare() -> None:
    answer: JsonValue = {
        "request_id": "7f6c",
        "lease_duration": 0,
        "warnings": None,
        "data": {
            "data": {"master_key": "x", "note": ["kept", "elsewhere"], "n": 1},
            "metadata": {"version": 3, "deletion_time": "", "custom_metadata": None},
        },
    }

    assert parse_openbao_secret(answer) == "x"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param({}, "without a data object", id="no data"),
        pytest.param({"data": None}, "without a data object", id="data null"),
        pytest.param({"data": {}}, "no KV v2 data object", id="no inner data"),
        pytest.param(
            {"data": {"data": None}}, "no KV v2 data object", id="inner data null"
        ),
        pytest.param(
            {"data": {"data": {}}}, "no string field 'master_key'", id="no key"
        ),
        pytest.param(
            {"data": {"data": {"master_key": None}}},
            "no string field 'master_key'",
            id="key null",
        ),
    ],
)
def test_parse_openbao_secret_names_the_part_that_is_missing(
    answer: JsonValue, reason: str
) -> None:
    with pytest.raises(StoreError, match=reason):
        _ = parse_openbao_secret(answer)


@pytest.mark.parametrize(
    ("answer", "secret"),
    [
        pytest.param({"data": {"data": {"master_key": 424242}}}, "424242", id="number"),
        pytest.param(
            {"data": {"data": {"master_key": ["leak-me"]}}}, "leak-me", id="list"
        ),
        pytest.param(
            {"data": {"data": {"master_key": {"k": "leak-me"}}}}, "leak-me", id="object"
        ),
        pytest.param({"data": {"data": {"master_key": True}}}, "True", id="boolean"),
        pytest.param(["leak-me"], "leak-me", id="answer a list"),
    ],
)
def test_parse_openbao_secret_of_the_wrong_shape_never_repeats_the_value(
    answer: JsonValue, secret: str
) -> None:
    with pytest.raises(StoreError) as caught:
        _ = parse_openbao_secret(answer)

    assert str(caught.value) == (
        "OpenBao answered with a KV v2 secret of an unexpected shape"
    )
    assert secret not in str(caught.value)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"data": {"data": "leak-me"}}, id="secret a string"),
        pytest.param({"data": "leak-me"}, id="data a string"),
    ],
)
def test_parse_openbao_secret_with_a_string_for_an_object_gives_no_key(
    answer: JsonValue,
) -> None:
    with pytest.raises(StoreError) as caught:
        _ = parse_openbao_secret(answer)

    assert "leak-me" not in str(caught.value)


@dataclass(frozen=True)
class Authority:
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _key_usage(*, signs_certificates: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not signs_certificates,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=signs_certificates,
        crl_sign=signs_certificates,
        encipher_only=False,
        decipher_only=False,
    )


def make_authority(common_name: str, now: datetime) -> Authority:
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .issuer_name(_name(common_name))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(signs_certificates=True), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    return Authority(key, certificate)


def issue_server_certificate(
    authority: Authority, now: datetime, directory: Path
) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        x509.CertificateBuilder()
        .subject_name(_name("127.0.0.1"))
        .issuer_name(authority.certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(signs_certificates=False), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                authority.key.public_key()
            ),
            critical=False,
        )
        .sign(authority.key, hashes.SHA256())
    )
    certificate_file = directory / "server.pem"
    key_file = directory / "server.key"
    _ = certificate_file.write_bytes(certificate.public_bytes(Encoding.PEM))
    _ = key_file.write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    return certificate_file, key_file


@dataclass(frozen=True)
class Pki:
    ca_file: Path
    server: tuple[Path, Path]
    rogue_server: tuple[Path, Path]


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> Pki:
    now = datetime.now(UTC)
    trusted = make_authority("yc-vpn test CA", now)
    rogue = make_authority("someone else's CA", now)
    trusted_directory = tmp_path_factory.mktemp("trusted")
    rogue_directory = tmp_path_factory.mktemp("rogue")
    ca_file = trusted_directory / "ca.pem"
    _ = ca_file.write_bytes(trusted.certificate.public_bytes(Encoding.PEM))
    return Pki(
        ca_file=ca_file,
        server=issue_server_certificate(trusted, now, trusted_directory),
        rogue_server=issue_server_certificate(rogue, now, rogue_directory),
    )


@dataclass(frozen=True)
class Received:
    method: str
    path: str
    vault_token: str | None
    content_type: str | None
    body: bytes


@dataclass
class FakeBao:
    port: int = 0
    responses: dict[tuple[str, str], tuple[int, str]] = field(default_factory=dict)
    received: list[Received] = field(default_factory=list)


@contextmanager
def serving(certificate: tuple[Path, Path]) -> Generator[FakeBao]:
    bao = FakeBao()

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            bao.received.append(
                Received(
                    method=self.command,
                    path=self.path,
                    vault_token=self.headers.get("X-Vault-Token"),
                    content_type=self.headers.get("Content-Type"),
                    body=self.rfile.read(length),
                )
            )
            status, text = bao.responses.get(
                (self.command, self.path), (500, '{"errors": ["unexpected request"]}')
            )
            payload = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            _ = self.wfile.write(payload)

        def do_GET(self) -> None:
            self.answer()

        def do_POST(self) -> None:
            self.answer()

        def do_DELETE(self) -> None:
            self.answer()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    bao.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield bao
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def bao(pki: Pki) -> Generator[FakeBao]:
    with serving(pki.server) as running:
        yield running


def bao_store(bao: FakeBao, pki: Pki, home: Path) -> OpenBaoStore:
    environ = {
        "BAO_ADDR": f"https://127.0.0.1:{bao.port}",
        "BAO_CACERT": str(pki.ca_file),
        "BAO_TOKEN": SESSION,
    }
    return OpenBaoStore(StoreChoice("openbao"), environ=environ, home=home)


def test_openbao_load_without_the_secret_gives_none(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    bao.responses["GET", DATA_PATH] = (404, '{"errors": []}')

    assert bao_store(bao, pki, home_dir).load() is None


def test_openbao_load_gives_the_stored_key(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    answer = {"data": {"data": {"master_key": MASTER}, "metadata": {"version": 1}}}
    bao.responses["GET", DATA_PATH] = (200, json.dumps(answer))

    assert bao_store(bao, pki, home_dir).load() == MASTER
    assert [(item.method, item.vault_token) for item in bao.received] == [
        ("GET", SESSION)
    ]


def test_openbao_load_refused_raises_with_the_errors_joined(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    errors = {"errors": ["permission denied", "token expired"]}
    bao.responses["GET", DATA_PATH] = (403, json.dumps(errors))

    with pytest.raises(StoreError, match="HTTP 403: permission denied; token expired"):
        _ = bao_store(bao, pki, home_dir).load()


def test_openbao_save_posts_the_key_with_the_token(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    bao.responses["POST", DATA_PATH] = (200, '{"data": {"version": 1}}')

    bao_store(bao, pki, home_dir).save(MASTER)

    [request] = bao.received
    assert (request.method, request.path) == ("POST", DATA_PATH)
    assert request.vault_token == SESSION
    assert request.content_type == "application/json"
    assert json.loads(request.body) == {"data": {"master_key": MASTER}}


def test_openbao_delete_removes_the_metadata(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    bao.responses["DELETE", METADATA_PATH] = (204, "")

    bao_store(bao, pki, home_dir).delete()

    assert [(item.method, item.path) for item in bao.received] == [
        ("DELETE", METADATA_PATH)
    ]


def test_openbao_server_with_a_certificate_of_another_ca_is_refused(
    pki: Pki, home_dir: Path
) -> None:
    with serving(pki.rogue_server) as rogue:
        rogue.responses["GET", DATA_PATH] = (404, "{}")

        with pytest.raises(StoreError, match="cannot reach OpenBao"):
            _ = bao_store(rogue, pki, home_dir).load()

    assert rogue.received == []


def test_openbao_load_of_a_body_that_is_not_json_raises(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    bao.responses["GET", DATA_PATH] = (200, "<html>welcome</html>")

    with pytest.raises(StoreError, match="invalid JSON"):
        _ = bao_store(bao, pki, home_dir).load()


def test_openbao_load_of_a_key_that_is_not_a_string_never_repeats_it(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    answer = {"data": {"data": {"master_key": ["leak-me"]}}}
    bao.responses["GET", DATA_PATH] = (200, json.dumps(answer))

    with pytest.raises(StoreError) as caught:
        _ = bao_store(bao, pki, home_dir).load()

    assert "leak-me" not in str(caught.value)


def test_openbao_load_of_a_body_that_repeats_the_key_refuses_it_without_either_value(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    other = base64.b64encode(bytes(range(1, 33))).decode()
    body = (
        '{"data": {"data": {"master_key": '
        + json.dumps(MASTER)
        + ', "master_key": '
        + json.dumps(other)
        + "}}}"
    )
    bao.responses["GET", DATA_PATH] = (200, body)

    with pytest.raises(StoreError) as caught:
        _ = bao_store(bao, pki, home_dir).load()

    assert MASTER not in str(caught.value)
    assert other not in str(caught.value)


def test_openbao_error_body_that_repeats_errors_shows_the_trimmed_body(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    body = '{"errors": ["permission denied"], "errors": ["token expired"]}'
    bao.responses["GET", DATA_PATH] = (403, f"\n{body}\n")

    with pytest.raises(StoreError) as caught:
        _ = bao_store(bao, pki, home_dir).load()

    assert str(caught.value).endswith(f"HTTP 403: {body}")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param('{"errors": ["permission denied", 5]}', id="element a number"),
        pytest.param('{"errors": [{"code": 3}]}', id="element an object"),
        pytest.param('{"errors": "permission denied"}', id="errors a string"),
        pytest.param('{"errors": []}', id="no errors"),
        pytest.param('{"errors": null}', id="errors null"),
        pytest.param("[1, 2]", id="a list"),
        pytest.param("<html>bad gateway</html>", id="not json"),
        pytest.param("", id="empty body"),
    ],
)
def test_openbao_error_whose_errors_are_not_a_list_of_strings_shows_the_body(
    bao: FakeBao, pki: Pki, home_dir: Path, body: str
) -> None:
    bao.responses["GET", DATA_PATH] = (403, body)

    with pytest.raises(StoreError) as caught:
        _ = bao_store(bao, pki, home_dir).load()

    assert str(caught.value).endswith(f"HTTP 403: {body}")


def test_openbao_error_body_is_stripped_and_cut_to_200_characters(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    bao.responses["GET", DATA_PATH] = (502, f"\n{'x' * 250}\n")

    with pytest.raises(StoreError) as caught:
        _ = bao_store(bao, pki, home_dir).load()

    assert str(caught.value).endswith(f"HTTP 502: {'x' * 200}")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (StoreChoice("openbao"), StoreChoice("openbao", "secret/", "yc-vpn/")),
        (StoreChoice("openbao", "/secret"), StoreChoice("openbao", "secret")),
        (
            StoreChoice("openbao", openbao_path="a/b/"),
            StoreChoice("openbao", openbao_path="a/b"),
        ),
    ],
    ids=["trailing slashes", "leading slash", "nested path"],
)
def test_store_choices_that_differ_only_in_slashes_share_a_location(
    first: StoreChoice, second: StoreChoice
) -> None:
    assert first != second
    assert first.location == second.location


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (StoreChoice("openbao"), StoreChoice("openbao", "kv")),
        (StoreChoice("openbao"), StoreChoice("openbao", openbao_path="other")),
        (
            StoreChoice("openbao", openbao_path="a/b"),
            StoreChoice("openbao", openbao_path="a"),
        ),
        (StoreChoice("keychain"), StoreChoice("keyring")),
        (StoreChoice("keychain"), StoreChoice("openbao")),
    ],
    ids=[
        "mount",
        "path",
        "path prefix",
        "keychain and keyring",
        "keychain and openbao",
    ],
)
def test_store_choices_in_different_places_have_different_locations(
    first: StoreChoice, second: StoreChoice
) -> None:
    assert first.location != second.location


@pytest.mark.parametrize("kind", ["keychain", "keyring"])
def test_the_location_of_a_store_without_options_ignores_the_openbao_fields(
    kind: Literal["keychain", "keyring"],
) -> None:
    assert StoreChoice(kind, openbao_mount="kv", openbao_path="x").location == (kind,)


def test_openbao_save_escapes_a_key_that_is_not_plain_base64(
    bao: FakeBao, pki: Pki, home_dir: Path
) -> None:
    awkward = 'a"b\\c\nd\u00e9'
    bao.responses["POST", DATA_PATH] = (200, "{}")

    bao_store(bao, pki, home_dir).save(awkward)

    [request] = bao.received
    assert json.loads(request.body) == {"data": {"master_key": awkward}}
