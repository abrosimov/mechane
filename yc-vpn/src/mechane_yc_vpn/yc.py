"""The one place the Yandex Cloud CLI is run.

Every call goes through ``YcCli`` so that the environment, the JSON output
format and a timeout apply to all of them alike, and so that everything above
it can run against a fake that implements ``Yc``.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, Self

from mechane_yc_vpn.errors import YcVpnError
from mechane_yc_vpn.messages import InvalidJsonError, JsonValue, load_json

__all__ = [
    "CHANGE_TIMEOUT",
    "READ_TIMEOUT",
    "JsonValue",
    "Yc",
    "YcCli",
    "YcError",
    "YcFailure",
    "parse_failure",
]

READ_TIMEOUT: Final = 60.0
# A synchronous create, start, stop or delete waits for the cloud operation.
CHANGE_TIMEOUT: Final = 600.0

_GRPC_STATUS: Final = re.compile(r"code = (?P<code>\w+) desc = (?P<desc>.+)")
_ERROR_PREFIX: Final = "ERROR:"
_COMMAND_WORDS_IN_MESSAGES: Final = 3


@dataclass(frozen=True)
class YcFailure:
    code: str | None
    message: str


class YcError(YcVpnError):
    def __init__(self, args: Sequence[str], failure: YcFailure) -> None:
        command = " ".join(args[:_COMMAND_WORDS_IN_MESSAGES])
        super().__init__(f"yc {command}: {failure.message}")
        self.code = failure.code
        self.reason = failure.message


class Yc(Protocol):
    def run(self, args: Sequence[str], *, timeout: float) -> str: ...

    def run_json(self, args: Sequence[str], *, timeout: float) -> JsonValue: ...


def parse_failure(stderr: str) -> YcFailure:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    # yc may end a warning without a newline, so ERROR: can follow it on one line.
    errors = [
        line.partition(_ERROR_PREFIX)[2].strip()
        for line in lines
        if _ERROR_PREFIX in line
    ]
    relevant = errors or lines[-1:]
    if not relevant:
        return YcFailure(code=None, message="failed without an error message")
    text = " ".join(relevant)
    status = _GRPC_STATUS.search(text)
    if status is None:
        return YcFailure(code=None, message=text)
    return YcFailure(code=status["code"], message=status["desc"].strip())


class YcCli:
    def __init__(self, executable: Path) -> None:
        self.__executable = executable
        self.__environment = {**os.environ, "YC_CLI_INITIALIZATION_SILENCE": "true"}

    @classmethod
    def from_path(cls) -> Self:
        found = shutil.which("yc")
        if found is None:
            msg = (
                "the Yandex Cloud CLI `yc` is not on PATH; install it "
                "(https://yandex.cloud/en/docs/cli/quickstart) and run `yc init`"
            )
            raise YcVpnError(msg)
        return cls(Path(found))

    def run(self, args: Sequence[str], *, timeout: float) -> str:
        try:
            completed = subprocess.run(
                [str(self.__executable), *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self.__environment,
                check=False,
            )
        except subprocess.TimeoutExpired as err:
            failure = YcFailure(code=None, message=f"no answer within {timeout:.0f} s")
            raise YcError(args, failure) from err
        except OSError as err:
            failure = YcFailure(code=None, message=f"cannot run yc: {err}")
            raise YcError(args, failure) from err
        if completed.returncode != 0:
            raise YcError(args, parse_failure(completed.stderr))
        return completed.stdout

    def run_json(self, args: Sequence[str], *, timeout: float) -> JsonValue:
        output = self.run([*args, "--format", "json"], timeout=timeout)
        try:
            return load_json(output)
        except InvalidJsonError as err:
            failure = YcFailure(code=None, message=f"printed invalid JSON: {err}")
            raise YcError(args, failure) from err
