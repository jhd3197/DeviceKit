"""Identify an agent installation independently of the phone's marketing model."""
import uuid


def registration_id(info):
    if not isinstance(info, dict):
        raise ValueError("Expected Android installation information.")
    if "installation_id" in info:
        value = info["installation_id"]
        try:
            parsed = uuid.UUID(value) if isinstance(value, str) else None
        except ValueError:
            parsed = None
        if not parsed or parsed.version != 4 or str(parsed) != value:
            raise ValueError("Expected a canonical Android installation UUID.")
        return "agent-" + value
    # Already-enrolled legacy clients sign this name and keep their original key.
    parts = [info.get(k, "unknown") for k in ("manufacturer", "model")]
    if not all(isinstance(p, str) and 0 < len(p) <= 100 and p.isprintable()
               and not any(c in p for c in "/?#\\") for p in parts):
        raise ValueError("Invalid Android manufacturer or model.")
    return "_".join(parts).replace(" ", "_")
