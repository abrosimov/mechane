"""The protobuf JSON mapping, the only way JSON becomes a message here and back.

Every format this tool reads or writes uses the proto field names, so they are
what is printed too. Unknown fields are ignored: yc and OpenBao answer with far
more than the messages declare, and the config reader has always skipped keys
it does not know.
"""

from google.protobuf import json_format
from google.protobuf.message import Message

from mechane_yc_vpn.yc import JsonValue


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
