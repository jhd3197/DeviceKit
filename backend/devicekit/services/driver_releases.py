"""Keep validated driver archives and a restart-safe record of requested build changes."""
import hashlib
from functools import wraps
import json
import os
from pathlib import Path
import re
import tempfile
import threading

LOCK = threading.RLock()


def serialized(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with LOCK:
            return function(*args, **kwargs)
    return wrapped


class DriverReleases:
    def __init__(self, extensions, slug):
        if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            raise ValueError("Invalid driver name.")
        self.root = Path(extensions) / ".releases" / slug
        self.record = self.root / "release.json"

    def read(self):
        return json.loads(self.record.read_text(encoding="utf-8")) if self.record.is_file() else {}

    def write(self, value):
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as tmp:
            name = tmp.name
            tmp.write(json.dumps(value, separators=(",", ":")).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            os.replace(name, self.record)
        finally:
            Path(name).unlink(missing_ok=True)

    def archive(self, digest):
        if not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
            raise ValueError("Invalid driver build fingerprint.")
        return self.root / (digest + ".zip")

    def get(self, digest):
        data = self.archive(digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("The retained driver build failed checksum verification.")
        return data

    def retain(self, data, digest):
        target = self.archive(digest)
        if target.exists():
            self.get(digest)
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as tmp:
            name = tmp.name
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)

    def public(self, row):
        if not row:
            return {}
        record = self.read()
        if record.get("installation") != row["installed_at"]:
            return {}
        result = {}
        for key in ("pending", "previous", "deferred"):
            item = record.get(key)
            if item:
                result[key] = {name: item[name] for name in ("version", "sha256")}
        if record.get("error"):
            result["error"] = record["error"]
        return result

    def stage(self, row, target):
        record = self.read()
        if record.get("installation") != row["installed_at"]:
            record = {}
        pending = record.get("pending")
        if pending and (pending["sha256"] != target["sha256"] or record.get("expected") != row["sha256"]):
            raise ValueError("Another driver build is waiting. Cancel it before choosing a different build.")
        current = {key: row[key] for key in ("version", "sha256", "source", "source_url")}
        retained = current if current["sha256"] and self.archive(current["sha256"]).is_file() else None
        record.pop("deferred", None)
        self.write({**record, "installation": row["installed_at"], "expected": row["sha256"],
                    "from_build": retained, "pending": target, "error": None})

    def finish(self, row, previous):
        self.write({"installation": row["installed_at"], "previous": previous})
        self.prune(row)

    def prune(self, row):
        record = self.read()
        retained = {row["sha256"]}
        if record.get("installation") == row["installed_at"]:
            for key in ("pending", "previous", "from_build", "deferred"):
                if record.get(key):
                    retained.add(record[key]["sha256"])
        for path in self.root.glob("*.zip"):
            if re.fullmatch(r"[a-f0-9]{64}", path.stem) and path.stem not in retained:
                path.unlink(missing_ok=True)

    def purge(self):
        self.record.unlink(missing_ok=True)
        for path in self.root.glob("*.zip"):
            if re.fullmatch(r"[a-f0-9]{64}", path.stem):
                path.unlink(missing_ok=True)

    def fail(self, row):
        record = self.read()
        if record.get("installation") == row["installed_at"]:
            record.pop("pending", None)
            record["error"] = "The driver update could not start. Review the installed version and restore a retained build."
            self.write(record)
            self.prune(row)
