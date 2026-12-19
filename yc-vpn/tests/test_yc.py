"""The yc runner: reading yc's error output and running a stand-in executable."""

from collections.abc import Callable
from pathlib import Path

import pytest

from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.yc import YcCli, YcError, YcFailure, parse_failure


@pytest.mark.parametrize(
    ("stderr", "failure"),
    [
        pytest.param(
            "ERROR: rpc error: code = FailedPrecondition "
            "desc = Zone ru-central1-b is not available\n",
            YcFailure("FailedPrecondition", "Zone ru-central1-b is not available"),
            id="grpc status",
        ),
        pytest.param(
            "WARN: The authentication token expires soon"
            "ERROR: rpc error: code = ResourceExhausted desc = Quota exceeded\n",
            YcFailure("ResourceExhausted", "Quota exceeded"),
            id="warning without a newline",
        ),
        pytest.param(
            "", YcFailure(None, "failed without an error message"), id="empty"
        ),
    ],
)
def test_parse_failure_reads_the_code_and_description(
    stderr: str, failure: YcFailure
) -> None:
    assert parse_failure(stderr) == failure


def test_a_failing_yc_raises_its_parsed_error(
    install: Callable[[str, str], Path],
) -> None:
    yc = install(
        "yc",
        "echo 'ERROR: rpc error: code = PermissionDenied "
        "desc = Permission denied' >&2\n"
        "exit 1\n",
    )

    with pytest.raises(YcError) as caught:
        _ = YcCli(yc).run(["compute", "instance", "list"], timeout=10)

    assert caught.value.code == "PermissionDenied"
    assert caught.value.reason == "Permission denied"
    assert str(caught.value) == "yc compute instance list: Permission denied"


def test_a_yc_that_does_not_answer_in_time_raises(
    install: Callable[[str, str], Path],
) -> None:
    yc = install("yc", "exec /bin/sleep 30\n")

    with pytest.raises(YcError, match="no answer within") as caught:
        _ = YcCli(yc).run(["compute", "zone", "list"], timeout=0.5)

    assert caught.value.code is None


def test_run_json_on_output_that_is_not_json_raises(
    install: Callable[[str, str], Path],
) -> None:
    yc = install("yc", "echo 'zones: none'\n")

    with pytest.raises(YcError, match="printed invalid JSON"):
        _ = YcCli(yc).run_json(["compute", "zone", "list"], timeout=10)


def test_run_json_on_an_object_that_repeats_a_key_raises(
    install: Callable[[str, str], Path],
) -> None:
    yc = install("yc", """echo '{"id": "a", "id": "b"}'\n""")

    with pytest.raises(YcError, match="printed invalid JSON"):
        _ = YcCli(yc).run_json(["compute", "zone", "list"], timeout=10)


def test_from_path_without_yc_names_it() -> None:
    with pytest.raises(YcVpnError, match="`yc` is not on PATH"):
        _ = YcCli.from_path()
