"""V1 step restrictions shared by the local catalog and HTTPS listener."""
import re

CHANNEL = "whatsapp_post_channel"
EDITION = "whatsapp_check_edition"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def check_remote_steps(steps):
    """Positive allowlist for v1. No dispatch by client-provided name or arguments."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= 16:
        raise ValueError("Expected 1 to 16 approved linear steps.")
    for step in steps:
        if not isinstance(step, dict) or set(step) - {"id", "type", "label", "config"}:
            raise ValueError("Unsupported step options.")
        kind, cfg = step.get("type"), step.get("config")
        if not isinstance(cfg, dict):
            raise ValueError("Missing step configuration.")
        if kind == CHANNEL:
            if (set(cfg) != {"post_key", "dry_run"} or cfg["dry_run"] != "yes"
                    or not isinstance(cfg["post_key"], str) or not SLUG.fullmatch(cfg["post_key"])):
                raise ValueError("Channel steps require only a literal post_key and dry_run=yes.")
        elif kind == EDITION:
            if (len(steps) != 1 or set(cfg) != {"post_key"} or not isinstance(cfg["post_key"], str)
                    or not SLUG.fullmatch(cfg["post_key"])):
                raise ValueError("An edition check must run alone with a literal feed post key.")
        elif kind == "wait":
            if set(cfg) != {"delay"} or type(cfg["delay"]) is not int or not 1 <= cfg["delay"] <= 5000:
                raise ValueError("Wait must be 1 to 5000 ms.")
        elif kind == "require_capability":
            if (set(cfg) != {"capability"} or not isinstance(cfg["capability"], str)
                    or not re.fullmatch(r"[\w.-]{1,64}", cfg["capability"])):
                raise ValueError("Expected a literal capability.")
        elif kind == "assert_element":
            if (set(cfg) != {"by", "value"} or cfg["by"] not in ("text", "resource_id")
                    or not isinstance(cfg["value"], str) or not 1 <= len(cfg["value"]) <= 256):
                raise ValueError("Expected an element selector.")
        else:
            raise ValueError(f"Step not permitted remotely: {kind}")
    return any(s["type"] == CHANNEL for s in steps)
