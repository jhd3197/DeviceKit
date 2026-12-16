"""Local template policy file shared by the host CLI and the administrator dashboard."""
from contextlib import contextmanager
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time


class PolicyChanged(ValueError):
    pass


def directory():
    configured = os.environ.get("DEVICEKIT_TEMPLATE_HOST_DIR")
    return Path(configured) if configured else Path(os.environ.get("LOCALAPPDATA") or Path.home()) / ".devicekit-template-host"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save(path, data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def _writer(path):
    # Keep the lock file in place so competing processes always lock the same inode.
    with path.with_name("policy.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            def claim():
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            def release():
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            def claim():
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            def release():
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        deadline = time.monotonic() + 3
        while True:
            try:
                claim()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise PolicyChanged("Another operator is updating access. Refresh and try again.") from None
                time.sleep(.025)
        try:
            yield
        finally:
            release()


def commit(path, expected, policy, action, subject, actor):
    with _writer(path):
        current = read(path)
        if fingerprint(current) != expected:
            raise PolicyChanged("Template access changed. Review the current list before applying this change.")
        event = {"time": time.time(), "action": action, "subject": subject, "actor": actor}
        updated = {**policy, "history": [*current.get("history", [])[-199:], event]}
        save(path, updated)
        return updated


def current_client(client, now):
    expires = client.get("expires_at")
    return expires is None or (type(expires) in (int, float) and math.isfinite(expires) and expires > now)


def overview(policy):
    now = time.time()
    clients = [{"name": name, "ip": grant["ip"], "templates": grant["templates"],
                "expires_at": grant.get("expires_at"), "active": current_client(grant, now)}
               for name, grant in sorted(policy["clients"].items())]
    return {"configured": True, "host": policy.get("host"), "port":policy.get("port",7320), "clients": clients,
            "templates": sorted(policy["templates"]), "fingerprint": fingerprint(policy),
            "history": [{k: event.get(k) for k in ("time", "action", "subject", "actor")}
                        for event in reversed(policy.get("history", [])[-200:])]}


def inspect():
    path = directory() / "policy.json"
    if not path.is_file():
        return {"configured": False, "clients": [], "templates": [], "history": []}
    return overview(read(path))


def restrict(data, actor):
    path = directory() / "policy.json"
    policy = read(path)
    name, action = data.get("client"), data.get("action")
    grant = policy["clients"].get(name) if isinstance(name, str) else None
    if not grant:
        raise LookupError("Unknown client.")
    if action == "revoke":
        del policy["clients"][name]
    elif action == "shorten":
        expires = data.get("expires_at")
        if (type(expires) not in (int, float) or not math.isfinite(expires) or expires <= time.time()
                or (grant.get("expires_at") is not None and expires >= grant["expires_at"])):
            raise ValueError("Choose an earlier expiration time in the future.")
        grant["expires_at"] = expires
    else:
        raise ValueError("Choose revoke or shorten.")
    updated = commit(path, data.get("fingerprint"), policy, action, name, actor)
    return overview(updated)
