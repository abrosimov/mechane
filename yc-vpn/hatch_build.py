"""Generates the protobuf modules into gen/ before every build of a source checkout.

This hook is the one entry point of code generation: ``uv sync`` and every
``uv run`` build the project in editable mode and so run it, and so do
``uv build`` and any other PEP 517 frontend. The generator versions are the
exact pins of the ``generate`` dependency group, installed into the isolated
build environment, whose ``python`` carries the protoc that buf.gen.yaml runs.

An sdist already carries gen/, so a wheel built from it (as Homebrew does)
neither installs the generators nor runs them.
"""

import os
import subprocess
import sysconfig
import tomllib
import typing
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import Final, override

from hatchling.builders.config import BuilderConfig
from hatchling.builders.hooks.plugin.interface import BuildHookInterface

type TomlValue = (
    bool
    | int
    | float
    | str
    | date
    | datetime
    | time
    | Sequence[TomlValue]
    | Mapping[str, TomlValue]
)

_GENERATOR_GROUP: Final = "generate"


class ProtoBuildHook(BuildHookInterface[BuilderConfig]):
    PLUGIN_NAME = "custom"

    @override
    def dependencies(self) -> list[str]:
        if self.__is_sdist():
            return []
        return _generator_requirements(Path(self.root) / "pyproject.toml")

    @override
    def initialize(self, version: str, build_data: dict[str, typing.Any]) -> None:  # pyrefly: ignore[explicit-any]  # WHY: hatchling hands every hook one untyped build-data dict
        if self.__is_sdist():
            return
        scripts = Path(sysconfig.get_path("scripts"))
        buf = scripts / "buf"
        if not buf.is_file():
            msg = f"buf is not installed in the build environment ({scripts})"
            raise RuntimeError(msg)
        environment = {
            **os.environ,
            "PATH": os.pathsep.join((str(scripts), os.environ.get("PATH", ""))),
        }
        _ = subprocess.run(
            [str(buf), "generate"], cwd=self.root, env=environment, check=True
        )

    def __is_sdist(self) -> bool:
        return (Path(self.root) / "PKG-INFO").is_file()


def _generator_requirements(pyproject: Path) -> list[str]:
    document: Mapping[str, TomlValue] = tomllib.loads(
        pyproject.read_text(encoding="utf-8")
    )
    match document.get("dependency-groups"):
        case {**groups}:
            return _requirements(groups.get(_GENERATOR_GROUP), pyproject)
        case _:
            msg = f"{pyproject} has no [dependency-groups] table"
            raise RuntimeError(msg)


def _requirements(value: TomlValue | None, pyproject: Path) -> list[str]:
    match value:
        case [*items]:
            return [_requirement(item, pyproject) for item in items]
        case _:
            msg = f"{pyproject} has no dependency group {_GENERATOR_GROUP!r}"
            raise RuntimeError(msg)


def _requirement(value: TomlValue, pyproject: Path) -> str:
    match value:
        case str(requirement):
            return requirement
        case _:
            msg = (
                f"{pyproject}: group {_GENERATOR_GROUP!r} lists a non-string {value!r}"
            )
            raise RuntimeError(msg)
