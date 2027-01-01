"""The protobuf JSON mapping, the only way JSON becomes a message here and back.

Every format this tool reads or writes uses the proto field names, so they are
what is printed too. Unknown fields are ignored: yc and OpenBao answer with far
more than the messages declare, and the config reader has always skipped keys
it does not know. A repeated key is refused, as the protobuf JSON parser does,
because ``json.loads`` would silently keep its last value.
"""

import json
from collections.abc import Mapping, Sequence

from google.protobuf import json_format
from google.protobuf.message import Message

type JsonValue = (
    bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue] | None
)


class InvalidJsonError(ValueError):
    pass


def load_json(text: str) -> JsonValue:
    try:
        document: JsonValue = json.loads(text, object_pairs_hook=_unique_keys)
    except json.JSONDecodeError as err:
        raise InvalidJsonError(str(err)) from err
    return document


def _unique_keys(pairs: Sequence[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    fields: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in fields:
            msg = f"the key {key!r} appears more than once in one object"
            raise InvalidJsonError(msg)
        fields[key] = value
    return fields


def parse_object[M: Message](value: JsonValue, message: M) -> M:
    match value:
        case {**fields}:
            return json_format.ParseDict(
                dict(fields), message, ignore_unknown_fields=True
            )
        case _:
            msg = "expected a JSON object"
            raise json_format.ParseError(msg)


def to_json(message: Message, *, indent: int | None) -> str:
    return json_format.MessageToJson(
        message, preserving_proto_field_name=True, indent=indent
    )
