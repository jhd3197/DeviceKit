"""Small local JSON Schema contracts for action receipts and graph outputs."""
import json
import math
import re

from devicekit.services.run_outcomes import BlockRun

FIELD = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,63}")
SCALARS = {"string", "integer", "number", "boolean", "null"}


def record(fields, optional=()):
    return {"type": "object", "properties": {name: {"type": kind} for name, kind in fields.items()},
            "required": [name for name in fields if name not in optional], "additionalProperties": False}


def check_schema(schema):
    if (not isinstance(schema, dict) or set(schema) != {"type", "properties", "required", "additionalProperties"}
            or schema["type"] != "object" or schema["additionalProperties"] is not False):
        raise ValueError("Action output_schema must describe a closed JSON object.")
    fields, required = schema["properties"], schema["required"]
    if (not isinstance(fields, dict) or not 1 <= len(fields) <= 64 or not isinstance(required, list)
            or any(not isinstance(k, str) or k not in fields for k in required) or len(set(required)) != len(required)):
        raise ValueError("Declare 1–64 output fields and list each required field once.")
    for key, prop in fields.items():
        if not isinstance(key, str) or not FIELD.fullmatch(key) or not isinstance(prop, dict) or set(prop) != {"type"}:
            raise ValueError("Output fields need identifier names and scalar types.")
        types = prop["type"] if isinstance(prop["type"], list) else [prop["type"]]
        if not 1 <= len(types) <= len(SCALARS) or any(not isinstance(t, str) or t not in SCALARS for t in types) or len(set(types)) != len(types):
            raise ValueError("Use JSON scalar types for action output fields.")


def validate(schema, value):
    if schema is None:
        return value
    fields = schema["properties"]
    if isinstance(value, dict) and not (value.keys() - fields.keys()) and all(k in value for k in schema["required"]):
        for key, item in value.items():
            kind = {str: "string", bool: "boolean", int: "integer", float: "number", type(None): "null"}.get(type(item))
            expected = fields[key]["type"]
            allowed = expected if isinstance(expected, list) else [expected]
            if kind not in allowed and not (kind == "integer" and "number" in allowed):
                break
            if (type(item) is str and len(item) > 16384 or type(item) is int and item.bit_length() > 256
                    or type(item) is float and not math.isfinite(item)):
                break
        else:
            if len(json.dumps(value, ensure_ascii=True)) <= 65536:
                return value
    raise BlockRun("action_output_invalid", "The action returned a result outside its declared output fields.")
