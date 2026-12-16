"""Install and operate a user-local DeviceKit release. Requires Python 3.11."""
import argparse
import base64
from contextlib import closing, contextmanager
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import venv
import webbrowser

from host_bundle import file_digest, verify_archive, verify_installed

LAUNCHER = ("DeviceKit.cmd", "host_bundle.py", "host_driver_check.py", "host_autostart.py", "host_templates.py",
            "usb_pair.py", "devicekit_host.py")
DEFAULT_PORT = 7320
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def write_json(path, data):
    atomic_write(path, json.dumps(data, indent=2).encode())


def prepare_home(home):
    if not home.exists():
        home.mkdir(mode=0o700, parents=True)
    if home.is_symlink() or home.resolve() != home.absolute():
        raise ValueError("Choose a private installation directory without links.")
    marker = home / ".devicekit-home"
    if marker.is_file() and marker.read_text(encoding="ascii") == "DeviceKit Host 1\n":
        return
    if any(p.name not in {".management.lock", ".devicekit-home"} for p in home.iterdir()):
        raise ValueError("Choose an empty folder or an existing DeviceKit Host installation.")
    if os.name == "nt":
        identity = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True,
                                           creationflags=NO_WINDOW)
        sid = list(csv.reader(identity.splitlines()))[0][-1]
        if not sid.startswith("S-1-"):
            raise ValueError("Could not identify the current Windows account.")
        subprocess.run(["icacls", str(home), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
                        "*S-1-5-18:(OI)(CI)F"], check=True, stdout=subprocess.DEVNULL, creationflags=NO_WINDOW)
    else:
        home.chmod(0o700)
    marker.write_text("DeviceKit Host 1\n", encoding="ascii")


@contextmanager
def management_lock(home):
    with (home / ".management.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def api(port, path, payload=None, headers=None, timeout=5):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() if payload is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}" + path, data=data,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with HTTP.open(req, timeout=timeout) as response:
        content = response.read(2_000_000)
        return json.loads(content) if content else None


def occupied(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def live(config):
    if not occupied(config["port"]):
        return None
    try:
        info = api(config["port"], "/_devicekit/status", timeout=2)
    except (OSError, ValueError) as exc:
        raise ValueError("The chosen port is occupied and its DeviceKit instance could not be verified.") from exc
    if not isinstance(info, dict) or info.get("instance") != config["instance"]:
        raise ValueError("Another process owns the chosen port.")
    return info


def python_at(environment):
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def private_env():
    keep = {"SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATH", "PATHEXT", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "HOME", "LANG", "ANDROID_HOME", "ANDROID_SDK_ROOT",
            "ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_PORT"}
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def runtime(home, config):
    current = config["current"]
    release = home / "releases" / current["release"]
    state = home / "states" / current["state"]
    port = config["port"]
    private = json.loads((home / "keys.json").read_text())
    env = {**private_env(), "DEVICEKIT_HOST_CONTROL": private["control"], "DEVICEKIT_SECRET_KEY": private["secret"],
           "DEVICEKIT_MANAGED_HOST": "1", "DEVICEKIT_HOST_VERSION": current["version"],
           "DEVICEKIT_EXTENSIONS_DIR": str(state / "extensions"),
           "DEVICEKIT_TEMPLATE_HOST_DIR": str(home / "data/template-gateway"),
           "DEVICEKIT_DATABASE_URL": "sqlite:///" + (state / "devicekit.db").as_posix(),
           "DEVICEKIT_OTA_KEY_PATH": str(home / "data/ota/signing_key.pem"), "DEBUG_MODE": "false",
           "AGENT_ENROLLMENT_REQUIRED": "true", "DEVICEKIT_REGISTRY_URL": "",
           "API_PORT": str(port), "API_HOST": "127.0.0.1", "DEVICEKIT_SERVICE_HOST": "127.0.0.1",
           "CORS_ORIGINS": f"http://127.0.0.1:{port},http://localhost:{port}",
           "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "AWS_EC2_METADATA_DISABLED": "true"}
    return python_at(home / "envs" / current["env"]), release, state, env


def start(home, config):
    existing = live(config)
    if existing:
        if existing.get("release") != config["current"]["release"]:
            raise ValueError("A different release of this installation is still running.")
        return existing
    python, release, state, env = runtime(home, config)
    verify_installed(release, config["current"]["release"], home / "bytecode-archive")
    pending = pending_drivers(state)
    if pending:
        try:
            with tempfile.TemporaryDirectory(dir=home) as scratch:
                trial = Path(scratch)
                backup_database(state / "devicekit.db", trial / "devicekit.db")
                safe_copy(state / "extensions", trial / "extensions")
                check_drivers(python, release, trial, {**env,
                    "DEVICEKIT_DATABASE_URL": "sqlite:///" + (trial / "devicekit.db").as_posix(),
                    "DEVICEKIT_EXTENSIONS_DIR": str(trial / "extensions")})
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            defer_drivers(pending)
            print("Driver changes were deferred. Review Extensions before scheduling them again.", file=sys.stderr)
    data = home / "data"
    data.mkdir(exist_ok=True)
    with (data / "host.log").open("ab") as log:
        process = subprocess.Popen([str(python), "-B", str(release / "backend/managed_host.py"),
                                    "--port", str(config["port"]), "--instance", config["instance"],
                                    "--release", config["current"]["release"], "--data", str(data)],
                                   cwd=state, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                   creationflags=NO_WINDOW)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and process.poll() is None:
        try:
            status = live(config)
            # Windows venv launchers can spawn a child interpreter with a different PID.
            if (status and status.get("release") == config["current"]["release"] and
                    status["worker_ready"] and status["scheduler_ready"]):
                return status
        except ValueError:
            pass
        time.sleep(0.2)
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=15)
    raise ValueError("DeviceKit did not become ready. Check the private data/host.log in this installation.")


def stop(home, config):
    if not live(config):
        return
    secret = json.loads((home / "keys.json").read_text())["control"]
    api(config["port"], "/_devicekit/stop", {}, {"X-DeviceKit-Control": secret})
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if not occupied(config["port"]):
            return
        time.sleep(0.2)
    raise ValueError("The host is still draining jobs. Its installation has been preserved.")


def stage(home, bundle, checksum, wheelhouse):
    incoming = home / "releases"
    incoming.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=incoming) as scratch:
        copy = Path(scratch) / "release"
        copy.mkdir()
        data = verify_archive(bundle, copy, checksum)
        destination = incoming / data["release"]
        if destination.exists():
            verify_installed(destination, data["release"], home / "bytecode-archive")
        else:
            copy.rename(destination)
    wheels = destination / "wheels"
    if not wheels.exists() and wheelhouse:
        wheels = Path(wheelhouse).resolve(strict=True)
    wheel_hashes = "\n".join(file_digest(p) for p in sorted(wheels.glob("*.whl"))) if wheels.is_dir() else ""
    embedded = destination / "runtime/python.exe"
    runtime_id = data["release"] if embedded.is_file() else sys.version
    key = hashlib.sha256((data["files"]["backend/requirements.txt"] + wheel_hashes + runtime_id).encode()).hexdigest()
    envs = home / "envs"
    envs.mkdir(exist_ok=True)
    environment = envs / key
    if not (environment / ".ready").exists():
        # venv launchers contain absolute paths, so build in the final private directory.
        if embedded.is_file():
            subprocess.run([str(embedded), "-I", "-B", "-m", "venv", str(environment)],
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"}, check=True, creationflags=NO_WINDOW)
        else:
            venv.EnvBuilder(with_pip=True).create(environment)
        command = [str(python_at(environment)), "-B", "-m", "pip", "--disable-pip-version-check", "--isolated",
                   "install", "-r", str(destination / "backend/requirements.txt")]
        if wheels.is_dir():
            command.extend(["--no-index", "--find-links", str(wheels)])
        install_env = {**os.environ, "PYTHONDONTWRITEBYTECODE":"1"}
        subprocess.run(command, check=True, stdout=sys.stderr, env=install_env, creationflags=NO_WINDOW)
        subprocess.run([str(python_at(environment)), "-B", "-m", "pip", "check"], check=True,
                       stdout=sys.stderr, env=install_env, creationflags=NO_WINDOW)
        (environment / ".ready").touch()
    return {"release": data["release"], "version": data["version"], "env": key}


def install(home, args):
    if occupied(args.port):
        raise ValueError("The selected port is in use. Choose a free local port.")
    staged = stage(home, args.bundle, args.sha256, args.wheelhouse)
    state = uuid.uuid4().hex
    (home / "states" / state).mkdir(parents=True)
    if not (home / "keys.json").exists():
        write_json(home / "keys.json", {"control": secrets.token_urlsafe(48),
                   "secret": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()})
    config = {"instance": str(uuid.uuid4()), "port": args.port, "current": {**staged, "state": state}, "previous": None}
    refresh_launcher(home, config)
    write_json(home / "install.json", config)
    return config


def ensure_regular(path):
    entry = path.lstat()
    if path.is_symlink() or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Managed state contains a link. Review it before switching releases.")
    if not (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)):
        raise ValueError("Managed state contains an unsupported file.")


def copy_entry(source, destination):
    ensure_regular(source)
    if source.is_dir():
        safe_copy(source, destination)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def safe_copy(source, destination):
    ensure_regular(source)
    destination.mkdir(parents=True, exist_ok=True)
    for path in source.rglob("*"):
        ensure_regular(path)
        target = destination / path.relative_to(source)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def previous_drivers(previous_state, destination_db):
    """Restore reviewed driver builds while retaining current settings, revocations and receipts."""
    fields = ("version", "display_name", "category", "manifest", "permissions", "url_prefix", "source", "source_url", "sha256")
    restored = {}
    with sqlite3.connect(destination_db) as target:
        with sqlite3.connect((previous_state / "devicekit.db").as_uri() + "?mode=ro", uri=True) as baseline:
            baseline.row_factory = sqlite3.Row
            for row in baseline.execute("SELECT * FROM installed_extensions"):
                slug = row["slug"]
                current = target.execute("SELECT status,sha256,permissions FROM installed_extensions WHERE slug=?", (slug,)).fetchone()
                if not current or current[1] == row["sha256"]:
                    continue
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", slug):
                    raise ValueError("Invalid driver identity in the rollback snapshot.")
                directory = slug.replace("-", "_")
                extracted = previous_state / "extensions" / directory
                if not extracted.is_dir() or json.loads((extracted / "extension.json").read_text(encoding="utf-8")) != json.loads(row["manifest"]):
                    raise ValueError("The prior driver's stored manifest does not match its extracted files.")
                # A rollback cannot re-enable a disabled driver or regrant permissions the user removed.
                status = "disabled" if (current[0] == "disabled" or row["status"] != "active" or
                    set(json.loads(row["permissions"] or "[]")) - set(json.loads(current[2] or "[]"))) else "active"
                assignments = ",".join(name + "=?" for name in fields)
                target.execute("UPDATE installed_extensions SET " + assignments + ",status=?,error='',updated_at=? WHERE slug=?",
                               (*[row[name] for name in fields], status, time.time(), slug))
                restored[directory] = extracted
    return restored


def backup_database(source, destination):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as staged:
            original.backup(staged)


def check_drivers(python, release, cwd, env):
    checker = Path(__file__).with_name("host_driver_check.py")
    subprocess.run([str(python), "-B", str(checker), str(release / "backend")], cwd=cwd,
                   env=env, check=True, timeout=120, stdout=sys.stderr, creationflags=NO_WINDOW)


def clone_state(home, config, next_config, *, drivers_from=None):
    python, release, destination, env = runtime(home, next_config)
    source = home / "states" / config["current"]["state"]
    source_db = source / "devicekit.db"
    if not source_db.is_file():
        return
    # Keep a verified archive independent of the two switchable release generations.
    subprocess.run([str(python), "-B", "-m", "devicekit.backup.upgrade", "--database", str(source_db),
                    "--backup-dir", str(home / "data/upgrade-backups")], cwd=release / "backend",
                   env=env, check=True, stdout=sys.stderr)
    backup_database(source_db, destination / "devicekit.db")
    drivers = previous_drivers(drivers_from, destination / "devicekit.db") if drivers_from is not None else {}
    restored_slugs = [json.loads((path / "extension.json").read_text(encoding="utf-8"))["name"]
                      for path in drivers.values()]
    for path in source.iterdir():
        if path.name in {"devicekit.db", "devicekit.db-wal", "devicekit.db-shm", "devicekit.db-journal"}:
            continue
        ensure_regular(path)
        if path.name == "extensions":
            for driver in path.iterdir():
                ensure_regular(driver)
                copy_entry(drivers.pop(driver.name, driver), destination / "extensions" / driver.name)
        else:
            copy_entry(path, destination / path.name)
    for name, archive in drivers.items():
        copy_entry(archive, destination / "extensions" / name)
    for slug in restored_slugs:
        # The staged database already selects the prior build. A pending request from the
        # newer generation must not promote it again at the next startup.
        (destination / "extensions" / ".releases" / slug / "release.json").unlink(missing_ok=True)
    subprocess.run([str(python), "-B", "-c",
                    "from pathlib import Path;from devicekit.backup.upgrade import migrate_restored_copy;"
                    "import sys;migrate_restored_copy(Path(sys.argv[1]))", str(destination / "devicekit.db")],
                   cwd=release / "backend", env=env, check=True, stdout=sys.stderr)
    with tempfile.TemporaryDirectory(dir=home) as scratch:
        check_drivers(python, release, scratch, env)


def pending_drivers(state):
    pending = []
    releases = state / "extensions" / ".releases"
    if releases.exists():
        ensure_regular(releases.parent)
        ensure_regular(releases)
        for driver in releases.iterdir():
            ensure_regular(driver)
            record_path = driver / "release.json"
            if not record_path.is_file():
                continue
            ensure_regular(record_path)
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if record.get("pending"):
                pending.append((record_path, record))
    return pending


def defer_drivers(pending):
    for path, record in pending:
        record["deferred"] = record.pop("pending")
        record["error"] = "The host could not verify the pending changes. Review the deferred build before scheduling it again."
        write_json(path, record)


def recover_previous(home, config, was_running):
    """A failed update must not activate the same staged drivers on the recovery boot."""
    defer_drivers(pending_drivers(home / "states" / config["current"]["state"]))
    if was_running:
        start(home, config)


def activate(home, previous, candidate, was_running):
    write_json(home / "install.json", candidate)
    try:
        if was_running:
            start(home, candidate)
        refresh_launcher(home, candidate)
    except Exception:
        try:
            if live(candidate):
                stop(home, candidate)
        finally:
            write_json(home / "install.json", previous)
            refresh_launcher(home, previous)
        recover_previous(home, previous, was_running)
        raise


def refresh_launcher(home, config):
    release = home / "releases" / config["current"]["release"]
    for name in LAUNCHER:
        if (release / name).is_file():
            content = (release / name).read_bytes()
            if name == "DeviceKit.cmd" and (release / "runtime/python.exe").is_file():
                prefix = ("releases\\" + config["current"]["release"] + "\\runtime").encode("ascii")
                content = content.replace(b"%~dp0runtime", b"%~dp0" + prefix)
            atomic_write(home / name, content)


def switch_release(home, config, staged, *, drivers_from=None):
    state = uuid.uuid4().hex
    candidate = {**config, "previous": config["current"], "current": {**staged, "state": state}}
    (home / "states" / state).mkdir()
    was_running = bool(live(config))
    if was_running:
        stop(home, config)
    try:
        clone_state(home, config, candidate, drivers_from=drivers_from)
    except Exception:
        recover_previous(home, config, was_running)
        raise
    activate(home, config, candidate, was_running)
    return candidate


def diagnostics(home, config):
    running = live(config) or {}
    current = config["current"]
    result = {"version": current["version"], "release": current["release"],
              "running": bool(running), "worker_ready": running.get("worker_ready", False),
              "scheduler_ready": running.get("scheduler_ready", False), "port": config["port"],
              "rollback_available": bool(config.get("previous"))}
    database = home / "states" / current["state"] / "devicekit.db"
    if database.exists():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            result["schema"] = connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            result["counts"] = {table: connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                                for table in ("automations", "automation_runs", "scheduled_jobs", "installed_extensions")}
    return result


def first_run(home, config):
    start(home, config)
    port = config["port"]
    base = "/api/automations/templates/worker-check"
    preview = api(port, base + "/preview", {})
    if preview["blockers"]:
        raise ValueError("The worker-check template is unavailable.")
    installed = api(port, base + "/install", {"fingerprint": preview["fingerprint"]})
    result = api(port, "/api/automations/" + installed["id"] + "/run", {"fingerprint": preview["fingerprint"]})
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        row = api(port, "/api/automations/runs/" + result["id"])
        if row["status"] == "completed":
            receipt = {"workflow_id":installed["id"], "run_id":row["id"], "status":row["status"],
                       "completed_at":int(time.time()), "url":f"http://127.0.0.1:{port}/automations/runs/{row['id']}"}
            write_json(home / "data" / "worker-check.json", receipt)
            return receipt
        if row["status"] not in {"pending", "running", "queued"}:
            raise ValueError("The worker check ended with status " + row["status"])
        time.sleep(0.25)
    raise ValueError("Timed out waiting for the worker check.")


def remote_command(argv, default_home):
    parser = argparse.ArgumentParser(prog="DeviceKit remote", allow_abbrev=False,
                                     description="Manage this installation's template-only HTTPS gateway.")
    parser.add_argument("--home", type=Path, default=default_home)
    parser.add_argument("operation", choices=("init", "kit", "approve", "approve-installed", "review-package",
                                               "approve-package", "grant", "revoke",
                                               "remove", "start", "stop", "status"))
    args, options = parser.parse_known_args(argv)
    home = args.home.absolute()
    if not (home / "install.json").is_file():
        parser.error("Install DeviceKit Host first.")
    prepare_home(home)
    with management_lock(home):
        config = json.loads((home / "install.json").read_text())
        python, release, state, env = runtime(home, config)
        directory = Path(env["DEVICEKIT_TEMPLATE_HOST_DIR"])
        op = args.operation
        if op in {"review-package", "approve-package"}:
            selection = argparse.ArgumentParser(prog="DeviceKit remote " + op)
            if op == "approve-package":
                selection.add_argument("name")
            selection.add_argument("workflow", help="Local installation UUID")
            if op == "approve-package":
                selection.add_argument("fingerprint", help="Fingerprint printed by review-package")
            selection.add_argument("--workspace", help="Workspace UUID for a workspace-owned package")
            body = vars(selection.parse_args(options))
            if not (directory / "policy.json").is_file():
                parser.error("Initialize the gateway before reviewing a package.")
            start(home, config)
            try:
                result = api(config["port"], "/_devicekit/gateway/package", body,
                             {"X-DeviceKit-Control": env["DEVICEKIT_HOST_CONTROL"]}, timeout=60)
            except urllib.error.HTTPError as exc:
                if exc.code == 409:
                    raise ValueError(json.load(exc).get("error", "The package could not be reviewed.")) from None
                raise
            print(json.dumps(result, indent=2))
            return
        if op in {"status", "start", "stop"}:
            if options:
                parser.error("This operation takes no additional inputs.")
            running = live(config)
            if op == "status" or op == "stop" and not running:
                result = {"configured":(directory / "policy.json").is_file(),
                          **((running or {}).get("gateway") or {"running":False})}
            else:
                if op == "start":
                    if not (directory / "policy.json").is_file():
                        parser.error("Initialize the gateway and grant a client first.")
                    start(home, config)
                try:
                    result = api(config["port"], "/_devicekit/gateway/"+op, {},
                                 {"X-DeviceKit-Control":env["DEVICEKIT_HOST_CONTROL"]}, timeout=20)
                except urllib.error.HTTPError as exc:
                    if exc.code == 409:
                        raise ValueError(json.load(exc).get("error", "The gateway could not change state.")) from None
                    raise
            print(json.dumps(result,indent=2))
            return
        if op == "init":
            init = argparse.ArgumentParser(prog="DeviceKit remote init")
            init.add_argument("host", help="Exact private LAN address or 127.0.0.1 for local use")
            init.add_argument("--port", type=int, default=7321 if config["port"] != 7321 else 7322)
            selected = init.parse_args(options)
            if selected.port == config["port"] or not 1 <= selected.port <= 65535:
                init.error("Choose a gateway port different from the dashboard port.")
            options = [selected.host, "--port",str(selected.port)]
        if op == "approve" and len(options) >= 2:
            # The packaged examples work from any caller's current directory.
            choice = options[1]
            if re.fullmatch(r"[a-z][a-z0-9-]{0,63}", choice):
                example = release / "examples/automations" / (choice + ".json")
                if example.is_file():
                    options[1] = str(example)
            if not Path(options[1]).is_absolute():
                options[1] = str(Path(options[1]).absolute())
        windows_kit = op == "kit" and options == ["--windows"]
        if windows_kit:
            from host_templates import windows_client_kit
            files = verify_installed(release, config["current"]["release"], home / "bytecode-archive")
            options = []
        env.pop("DEVICEKIT_HOST_CONTROL", None)
        subprocess.run([str(python), "-B", str(release/"backend/template_host.py"), "--dir", str(directory), op, *options],
                       cwd=state, env=env, check=True, stdout=subprocess.DEVNULL if windows_kit else None)
        if windows_kit:
            kit = windows_client_kit(release, files, directory)
            print(json.dumps({"client_kit":str(kit), "sha256":file_digest(kit)}, indent=2))


def reader_session_command(argv, default_home):
    parser = argparse.ArgumentParser(prog="DeviceKit reader-session", allow_abbrev=False,
                                     description="Open or end time-limited Reader checks on a linked phone.")
    parser.add_argument("operation", choices=("start", "status", "stop"))
    parser.add_argument("--home", type=Path, default=default_home)
    args, options = parser.parse_known_args(argv)
    body = {}
    if args.operation == "start":
        select = argparse.ArgumentParser(prog="DeviceKit reader-session start")
        select.add_argument("link", help="Linked installation ID from Phone Tasks")
        select.add_argument("--host", required=True, help="Exact private IPv4 address reachable by the phone")
        select.add_argument("--port", type=int, default=7322)
        select.add_argument("--minutes", type=int, default=15)
        select.add_argument("--workspace", help="Workspace UUID for a workspace-owned link")
        select.add_argument("--emulator", action="store_true", help="Use the Android emulator alias for loopback")
        body = vars(select.parse_args(options))
    elif options:
        parser.error("This operation takes only --home.")
    home = args.home.absolute()
    if not (home / "install.json").is_file():
        parser.error("Install DeviceKit Host first.")
    prepare_home(home)
    with management_lock(home):
        config = json.loads((home / "install.json").read_text())
        if args.operation == "start":
            start(home, config)
        elif not live(config):
            print(json.dumps({"active": False}))
            return
        control = json.loads((home / "keys.json").read_text())["control"]
        try:
            result = api(config["port"], "/_devicekit/reader-session/" + args.operation, body,
                         {"X-DeviceKit-Control": control}, timeout=60)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                raise ValueError(json.load(exc).get("error", "The Reader session could not change state.")) from None
            raise
        print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="open", choices=(
        "install", "start", "stop", "open", "first-run", "pair", "install-reader",
        "autostart", "status", "diagnostics", "doctor", "check-update", "upgrade", "rollback"))
    default = Path(os.getenv("LOCALAPPDATA", Path.home())) / "DeviceKitHost"
    if Path(__file__).with_name(".devicekit-home").is_file():
        default = Path(__file__).resolve().parent
    if sys.argv[1:2] == ["remote"]:
        return remote_command(sys.argv[2:], default)
    if sys.argv[1:2] == ["templates"]:
        from host_templates import command
        return command(sys.argv[2:], default)
    if sys.argv[1:2] == ["reader-session"]:
        return reader_session_command(sys.argv[2:], default)
    parser.epilog = "Use doctor to check local phone setup, templates --help to sync packages, or remote --help for private HTTPS access."
    parser.add_argument("--home", type=Path, default=default)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Loopback port for a new installation")
    parser.add_argument("--bundle", type=Path, default=Path(__file__).with_name("DeviceKitHost.zip"))
    parser.add_argument("--sha256", help="Expected SHA-256 from a trusted release channel")
    parser.add_argument("--wheelhouse", type=Path, help="Install dependencies from a local wheel directory")
    parser.add_argument("--device", help="ADB serial of the selected Android device")
    parser.add_argument("--mode", choices=("on", "off", "status"), default="status", help="Configure optional startup at Windows logon")
    parser.add_argument("--install-agent", action="store_true", help="Install the bundled agent on the selected phone")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 11):
        parser.error("DeviceKit Host requires Python 3.11.")
    if not 1 <= args.port <= 65535:
        parser.error("Choose a valid port.")
    home = args.home.absolute()
    manifest = home / "install.json"
    if not manifest.exists() and args.command not in {"install", "open"}:
        parser.error("Install DeviceKit Host first.")
    prepare_home(home)
    with management_lock(home):
        fresh = not manifest.exists()
        config = install(home, args) if fresh else json.loads(manifest.read_text())
        if args.command == "check-update":
            data = verify_archive(args.bundle, expected=args.sha256)
            result = {"installed": config["current"]["version"], "available": data["version"],
                      "changed": config["current"]["release"] != data["release"]}
        elif args.command == "first-run":
            result = first_run(home, config)
        elif args.command == "doctor":
            result = diagnostics(home, config)
            receipt = home / "data" / "worker-check.json"
            result["last_worker_check"] = json.loads(receipt.read_text()) if receipt.is_file() else None
            if result["running"]:
                control = json.loads((home / "keys.json").read_text())["control"]
                result["phones"] = api(config["port"], "/_devicekit/doctor", {"device":args.device} if args.device else {},
                                       {"X-DeviceKit-Control":control}, timeout=90)
            else:
                result["guidance"] = "Start the host with DeviceKit.cmd start to inspect connected phones."
        elif args.command == "autostart":
            from host_autostart import manage
            result = manage(home, config, args.mode)
        elif args.command == "install-reader":
            if not args.device:
                raise ValueError("Choose the authorized phone with --device SERIAL.")
            start(home, config)
            control = json.loads((home / "keys.json").read_text())["control"]
            result = api(config["port"], "/_devicekit/reader/install", {"device": args.device},
                         {"X-DeviceKit-Control": control}, timeout=90)
        elif args.command == "pair":
            from usb_pair import pair
            start(home, config)
            environment = home / "envs" / config["current"]["env"]
            bundled_adb = environment / "Lib/site-packages/adbutils/binaries/adb.exe" if os.name == "nt" else None
            result = pair(config["port"], args.device,
                          home / "releases" / config["current"]["release"] / "android/devicekit-agent.apk"
                          if args.install_agent else None, bundled_adb=bundled_adb)
        else:
            if args.command in {"start", "install", "open"}:
                start(home, config)
                receipt = None
                if fresh or args.command == "install":
                    receipt = first_run(home, config)
                if args.command == "open":
                    webbrowser.open(receipt["url"] if receipt else f"http://127.0.0.1:{config['port']}/")
            elif args.command == "stop":
                stop(home, config)
            elif args.command == "upgrade":
                staged = stage(home, args.bundle, args.sha256, args.wheelhouse)
                if staged["release"] != config["current"]["release"]:
                    config = switch_release(home, config, staged)
            elif args.command == "rollback":
                if not config.get("previous"):
                    raise ValueError("There is no previous release to restore.")
                previous = config["previous"]
                verify_installed(home / "releases" / previous["release"], previous["release"], home / "bytecode-archive")
                config = switch_release(home, config, previous, drivers_from=home / "states" / previous["state"])
            result = diagnostics(home, config)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as error:
        sys.exit(str(error))
