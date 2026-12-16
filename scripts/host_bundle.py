"""Read and verify a DeviceKit host release with the Python standard library."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import zipfile
import uuid

MANIFEST = "host-release.json"
MAX_FILES = 12000
MAX_BYTES = 512 * 1024 * 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def safe_name(name):
    if (not isinstance(name, str) or len(name) > 250 or not name.isascii() or
            not re.fullmatch(r"[a-zA-Z0-9_. /@+-]+", name)):
        raise ValueError("Invalid release file name.")
    for part in name.split("/"):
        if (not part or part in {".", ".."} or part.endswith((".", " ")) or
                PureWindowsPath(part).is_reserved()):
            raise ValueError("Invalid release path.")
    return PurePosixPath(name)


def validate_manifest(data):
    if not isinstance(data, dict) or set(data) != {"format", "version", "files", "release"}:
        raise ValueError("Invalid release manifest.")
    if (type(data["format"]) is not int or data["format"] != 1 or not isinstance(data["version"], str)
            or len(data["version"]) > 100 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", data["version"])):
        raise ValueError("Unsupported release version or format.")
    if not isinstance(data["files"], dict) or not 1 <= len(data["files"]) <= MAX_FILES:
        raise ValueError("Invalid release file inventory.")
    files, dirs = {MANIFEST.casefold()}, {}
    for name, checksum in data["files"].items():
        safe_name(name)
        folded = name.casefold()
        if folded in files or folded in dirs:
            raise ValueError("A release path conflicts with another file or directory.")
        files.add(folded)
        for directory in PurePosixPath(name).parents:
            path = directory.as_posix()
            if path == ".":
                continue
            key = path.casefold()
            if key in files or dirs.setdefault(key, path) != path:
                raise ValueError("A release directory has a conflicting name.")
        if not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}", checksum):
            raise ValueError("Invalid release file digest.")
    mandatory = {"backend/config.py", "backend/managed_host.py", "backend/requirements.txt",
                 "frontend/dist/index.html", "devicekit_host.py", "host_bundle.py", "DeviceKit.cmd"}
    if not mandatory.issubset(data["files"]):
        raise ValueError("Release is missing its launcher, backend or dashboard.")
    if data["release"] != digest(canonical({k: data[k] for k in ("format", "version", "files")})):
        raise ValueError("Release manifest digest mismatch.")
    return data


def _regular(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
        raise ValueError("An installed release contains a link or special file.")
    return stat.S_ISDIR(info.st_mode)


def verify_installed(root, expected, quarantine):
    """Check the full release inventory, including its manifest, before using its interpreter."""
    if not _regular(root):
        raise ValueError("The installed release directory is missing.")
    manifest = root / MANIFEST
    if _regular(manifest) or manifest.stat().st_size > 2_000_000:
        raise ValueError("The installed release manifest is invalid.")
    data = validate_manifest(json.loads(manifest.read_bytes()))
    if data["release"] != expected:
        raise ValueError("The installed release differs from the reviewed version.")
    missing = set(data["files"])
    directories = {p.as_posix() for name in missing for p in PurePosixPath(name).parents}
    pending, caches, cache_dirs = [root], [], []
    while pending:
        directory = pending.pop()
        for path in directory.iterdir():
            is_dir = _regular(path)
            name = path.relative_to(root).as_posix()
            if is_dir:
                if name not in directories:
                    if path.name != "__pycache__" or path.parent.relative_to(root).as_posix() not in directories:
                        raise ValueError("An installed release contains an unlisted directory.")
                    cache_dirs.append(path)
                pending.append(path)
            elif name == MANIFEST:
                continue
            elif name in missing:
                if file_digest(path) != data["files"][name]:
                    raise ValueError("An installed release file failed checksum verification.")
                missing.remove(name)
            else:
                match = re.fullmatch(r"(.+)\.cpython-311(?:\.opt-[12])?\.pyc", path.name)
                source = path.parent.parent / (match[1] + ".py") if match else None
                if (path.parent.name != "__pycache__" or source is None
                        or source.relative_to(root).as_posix() not in data["files"]):
                    raise ValueError("An installed release contains an unlisted file.")
                caches.append(path)
    if missing:
        raise ValueError("Files are missing from the installed release.")
    # Earlier launchers generated standard-library caches. Preserve them outside the
    # interpreter's search path. New launchers suppress bytecode in immutable releases.
    if caches:
        quarantine.mkdir(exist_ok=True)
        if not _regular(quarantine):
            raise ValueError("The cache archive directory is unavailable.")
        archive = quarantine / uuid.uuid4().hex
        archive.mkdir()
        for path in caches:
            destination = archive / path.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, destination)
    for path in cache_dirs:
        path.rmdir()
    return data


def verify_archive(path, destination=None, expected=None):
    """Validate inventory before writing, then check each member as it is read."""
    if expected and file_digest(path) != expected.lower():
        raise ValueError("Archive does not match the supplied SHA-256.")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > MAX_FILES + 1 or sum(m.file_size for m in members) > MAX_BYTES:
            raise ValueError("Release exceeds the package size limit.")
        seen = set()
        for m in members:
            safe_name(m.filename)
            if m.filename.lower() in seen or stat.S_IFMT(m.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError("Release contains a duplicate or non-regular file.")
            seen.add(m.filename.lower())
        if MANIFEST not in archive.namelist() or archive.getinfo(MANIFEST).file_size > 2_000_000:
            raise ValueError("Missing or oversized release manifest.")
        data = validate_manifest(json.loads(archive.read(MANIFEST)))
        if {m.filename for m in members} != {MANIFEST, *data["files"]}:
            raise ValueError("Release inventory does not match the archive.")
        for m in members:
            content = archive.read(m)
            if m.filename != MANIFEST and digest(content) != data["files"][m.filename]:
                raise ValueError(f"Checksum mismatch for {m.filename}.")
            if destination is not None:
                target = destination / m.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(content)
        return data
