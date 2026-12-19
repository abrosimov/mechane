"""Reading JSON that refuses what ``json.loads`` would silently resolve."""

import pytest

from mechane_yc_vpn.messages import InvalidJsonError, load_json

FIRST = "first-1c9d4f"
LATER = "later-7e2b80"
PAIR = f'"key": "{FIRST}", "key": "{LATER}"'


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(f"{{{PAIR}}}", id="top level"),
        pytest.param(f'{{"outer": {{{PAIR}}}}}', id="nested object"),
        pytest.param(f'{{"list": [1, {{{PAIR}}}]}}', id="object in an array"),
        pytest.param(f'[{{"key": "{FIRST}", "key": "{FIRST}"}}]', id="same value"),
        pytest.param(f'{{"a": {{"b": {{"c": [{{{PAIR}}}]}}}}}}', id="deeply nested"),
    ],
)
def test_a_repeated_key_at_any_depth_is_refused_naming_the_key_and_no_value(
    text: str,
) -> None:
    with pytest.raises(InvalidJsonError) as caught:
        _ = load_json(text)

    message = str(caught.value)
    assert "'key'" in message
    assert FIRST not in message
    assert LATER not in message


def test_the_same_key_in_different_objects_is_not_a_repeat() -> None:
    text = '{"a": {"id": 1}, "b": {"id": 2}, "c": [{"id": 3}, {"id": 4}]}'

    assert load_json(text) == {
        "a": {"id": 1},
        "b": {"id": 2},
        "c": [{"id": 3}, {"id": 4}],
    }


def test_text_that_is_not_json_is_refused_with_the_reason() -> None:
    with pytest.raises(InvalidJsonError, match="Expecting"):
        _ = load_json("zones: none")
