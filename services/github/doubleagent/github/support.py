"""GitHub form and JSON request decoding."""

from urllib.parse import parse_qs

from doubleagent_sdk.core import json_body as decode_json


def json_body(data: bytes, content_type: str) -> dict:
    if content_type.split(";", 1)[0] == "application/x-www-form-urlencoded":
        return {key: values[-1] for key, values in parse_qs(data.decode(), keep_blank_values=True).items()}
    return decode_json(data)
