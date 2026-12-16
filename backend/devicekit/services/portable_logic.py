"""Compile graph decisions into data-only templates, keeping local matching text at install time."""
import math
import re

TYPES = {"if", "switch", "merge", "flow-output"}
SENSITIVE = re.compile(r"password|secret|token|credential|vault|api.?key|cookie|authorization", re.I)
PATH = re.compile(r"(?:input|trigger)(?:\.[A-Za-z][A-Za-z0-9_]{0,39}){0,6}")
NUMBER = r"-?(?:0|[1-9]\d{0,7})(?:\.\d{1,8})?"
CONDITION = re.compile(rf"!?\s*({PATH.pattern})(?:\s*(?:===?|!==?|>=?|<=?)\s*(true|false|null|{NUMBER}))?")
COMPARE = {"=", "!=", ">", ">=", "<", "<=", "contains", "not-contains", "starts-with", "ends-with"}
UNARY = {"is-empty", "is-not-empty", "exists", "not-exists", "is-truthy", "is-falsy"}


def _keys(value, allowed):
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError("Unsupported field in a portable decision.")


def _path(value):
    if not isinstance(value, str) or not PATH.fullmatch(value) or SENSITIVE.search(value):
        raise ValueError("Choose a field on input or trigger for the portable rule.")
    return value


def _rule(node, location, fields, *, depth=0, importing=False):
    if depth > 4 or not isinstance(node, dict):
        raise ValueError("Portable rule groups support four levels of nesting.")
    kind = node.get("kind")
    if kind == "group":
        _keys(node, {"kind", "combinator", "not", "rules"})
        rows = node.get("rules")
        if node.get("combinator") not in ("and", "or") or not isinstance(rows, list) or len(rows) > 12:
            raise ValueError("Use AND or OR with up to 12 conditions per group.")
        out = {"kind": kind, "combinator": node["combinator"], "rules": [
            _rule(row, f"{location}.{i}", fields, depth=depth+1, importing=importing)
            for i, row in enumerate(rows, 1)]}
    elif kind == "condition" and depth:
        _keys(node, {"kind", "left", "op", "right", "rightIsExpr", "not"})
        op = node.get("op")
        if not isinstance(op, str) or op not in COMPARE | UNARY or type(node.get("rightIsExpr", False)) is not bool:
            raise ValueError("Unsupported portable comparison operator.")
        out = {"kind": kind, "left": _path(node.get("left")), "op": op}
        if op not in UNARY:
            right = node.get("right")
            path = location + ".right"
            if node.get("rightIsExpr"):
                out.update(rightIsExpr=True, right=_path(right))
            elif right == "":
                out["right"] = ""
            elif isinstance(right, str) or (importing and right == {"$input": path}):
                fields[path] = {"type": "text", "required": True}
                out["right"] = {"$input": path}
            elif right is None or type(right) is bool or (
                    type(right) in (float, int) and abs(right) <= 10**9 and math.isfinite(right)):
                out["right"] = right
            else:
                raise ValueError("Use a literal comparison value or an input field.")
    else:
        raise ValueError("Expected a portable rule group containing conditions.")
    if type(node.get("not", False)) is not bool:
        raise ValueError("Use a boolean for rule negation.")
    if node.get("not"):
        out["not"] = True
    return out


def compile_node(kind, config, index, fields, *, importing=False):
    """Return the portable configuration and the old-to-new output port mapping."""
    if kind == "if":
        _keys(config, {"rules", "condition"})
        out = {}
        if config.get("rules") is not None:
            out["rules"] = _rule(config["rules"], f"{index}.rules", fields, importing=importing)
        if not out.get("rules", {}).get("rules"):
            expression = config.get("condition") or "input"
            if (not isinstance(expression, str) or len(expression) > 256
                    or not CONDITION.fullmatch(expression.strip()) or SENSITIVE.search(expression)):
                raise ValueError("Use a structured rule or compare an input field to a number, boolean or null.")
            out["condition"] = expression.strip()
        return out, {"yes": "yes", "no": "no"}
    if kind == "switch":
        _keys(config, {"cases"})
        cases = config.get("cases", [])
        if not isinstance(cases, list) or len(cases) > 16:
            raise ValueError("Use up to 16 switch cases.")
        rows, ports = [], {"default": "default"}
        for n, case in enumerate(cases, 1):
            _keys(case, {"key", "rules", "label"})
            key = case.get("key")
            if not isinstance(key, str) or not key.strip() or key.strip() in ports or len(key) > 80:
                raise ValueError("Each switch case requires a unique port.")
            port = ports[key.strip()] = f"case_{n}"
            rules = _rule(case.get("rules"), f"{index}.case_{n}", fields, importing=importing)
            rows.append({"key": port, "label": f"Case {n}", "rules": rules})
        return {"cases": rows}, ports
    if kind == "merge":
        _keys(config, {"mode"})
        mode = config.get("mode", "object")
        if mode not in ("object", "array", "first"):
            raise ValueError("Choose a supported merge mode.")
        return {"mode": mode}, {"out": "out"}
    _keys(config, {"params"})
    if config.get("params") not in (None, []):
        raise ValueError("Portable flow outputs currently return the incoming value.")
    return {}, {}


def bind_text(value, inputs):
    """Replace only the compiled rule literals in a validated private revision."""
    if isinstance(value, list):
        return [bind_text(item, inputs) for item in value]
    if isinstance(value, dict):
        if set(value) == {"$input"}:
            path = value["$input"]
            text = inputs.get(path)
            if not isinstance(text, str) or not 1 <= len(text) <= 512 or "{{" in text:
                raise ValueError(f"Enter literal comparison text for {path}.")
            return text
        return {key: bind_text(item, inputs) for key, item in value.items()}
    return value
