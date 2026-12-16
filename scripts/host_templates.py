"""Review or sync the data-only package files from a local template repository."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import urllib.error
import zipfile

MAX_BYTES = 8 * 1024 * 1024
MAX_FILE = 512 * 1024
FILENAME = re.compile(r"[a-z][a-z0-9-]{0,63}-r[1-9][0-9]{0,6}\.devicekit\.json")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Template JSON contains a duplicate field.")
        result[key] = value
    return result


def read_directory(directory):
    directory = directory.absolute()
    if directory.resolve() != directory or directory.is_symlink() or not directory.is_dir():
        raise ValueError("Choose a local template directory without links.")
    entries = sorted(directory.glob("*.devicekit.json"))
    if not 1 <= len(entries) <= 128:
        raise ValueError("Choose a directory with 1–128 .devicekit.json package files.")
    packages = []
    total = 0
    for path in entries:
        info = path.lstat()
        if (not FILENAME.fullmatch(path.name) or not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Use regular package files named NAME-rNUMBER.devicekit.json.")
        with path.open("rb") as source:
            raw = source.read(MAX_FILE + 1)
        total += len(raw)
        if len(raw) > MAX_FILE or total > MAX_BYTES:
            raise ValueError("Choose files under 512 KiB each and a directory under 8 MiB.")
        bundle = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
        if not isinstance(bundle, dict) or path.name != f"{bundle.get('slug')}-r{bundle.get('release')}.devicekit.json":
            raise ValueError(f"The package name or release does not match {path.name}.")
        packages.append(bundle)
    return packages


def release_inventory(directory):
    inventory = {}
    for bundle in read_directory(directory):
        key = bundle["slug"], bundle["release"]
        if type(key[1]) is not int or not 1 <= key[1] <= 1_000_000:
            raise ValueError(f"Choose a positive integer release number for {key[0]}.")
        if (not isinstance(bundle.get("format"), str) or not re.fullmatch(r"devicekit-template/[1-9][0-9]*", bundle["format"])
                or not isinstance(bundle.get("recipe"), dict)):
            raise ValueError(f"{key[0]} release {key[1]} is missing its package format or recipe.")
        # Use the same canonical JSON as the host's template_bundles.package_checksum.
        encoded = json.dumps(bundle, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
        inventory[key] = (hashlib.sha256(encoded).hexdigest(), bundle)
    return inventory


def check_releases(directory, baseline=None, dependencies=()):
    current = release_inventory(directory)
    previous = release_inventory(baseline) if baseline else {}
    for key in current.keys() & previous.keys():
        if current[key][0] != previous[key][0]:
            raise ValueError(f"{key[0]} release {key[1]} changed. Keep that release immutable and add a new release number.")
    available = {(*key, sha): bundle for key, (sha, bundle) in current.items()}
    pending = list(available)
    for location in dependencies:
        for key, (sha, bundle) in release_inventory(location).items():
            available[(*key, sha)] = bundle
    checked = set()
    while pending:
        ref = pending.pop()
        if ref in checked:
            continue
        checked.add(ref)
        children = available[ref]["recipe"].get("children", {})
        if not isinstance(children, dict):
            raise ValueError(f"{ref[0]} release {ref[1]} must identify its pinned children by role.")
        for child in children.values():
            if (not isinstance(child, dict) or set(child) != {"slug", "release", "sha256"}
                    or not isinstance(child["slug"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", child["slug"])
                    or type(child["release"]) is not int or not 1 <= child["release"] <= 1_000_000
                    or not isinstance(child["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", child["sha256"])):
                raise ValueError(f"{ref[0]} release {ref[1]} has an invalid child package reference.")
            target = child["slug"], child["release"], child["sha256"]
            if target not in available:
                raise ValueError(f"{ref[0]} release {ref[1]} needs {target[0]} release {target[1]} with SHA-256 {target[2]}. "
                                 "Include that release or supply its directory with --dependencies.")
            pending.append(target)
    return {"releases": [{"slug":slug, "release":release, "sha256":current[slug, release][0]}
                         for slug, release in sorted(current)],
            "new_releases": len(current.keys() - previous.keys()) if baseline else None,
            "retained_releases": len(current.keys() & previous.keys()) if baseline else None,
            "removed_from_directory": len(previous.keys() - current.keys()) if baseline else None,
            "dependency_releases": len(checked) - len(current)}


def command(argv, default_home):
    if argv[:1] == ["check"]:
        parser = argparse.ArgumentParser(prog="DeviceKit templates check", allow_abbrev=False,
            description="Check release identities and all referenced child checksums before distributing a template directory.")
        parser.add_argument("directory", type=Path)
        parser.add_argument("--baseline", type=Path, help="Compare release numbers with a previous package directory")
        parser.add_argument("--dependencies", type=Path, action="append", default=[],
                            help="Additional directory supplying exact child releases. May be repeated.")
        args = parser.parse_args(argv[1:])
        print(json.dumps(check_releases(args.directory, args.baseline, args.dependencies), indent=2))
        return
    from devicekit_host import api, management_lock, prepare_home, start
    parser = argparse.ArgumentParser(prog="DeviceKit templates", allow_abbrev=False,
                                     description="Review and sync a local directory into this host's template catalog.",
                                     epilog="Use 'templates check DIRECTORY' to check a repository before installing a host.")
    parser.add_argument("operation", choices=("review", "sync"))
    parser.add_argument("source", help="Name shown beside this source's packages")
    parser.add_argument("directory", type=Path, help="Directory containing versioned .devicekit.json files")
    parser.add_argument("--fingerprint", help="Exact fingerprint printed by review")
    parser.add_argument("--home", type=Path, default=default_home)
    parser.add_argument("--workspace", help="Workspace UUID for a private source. Omit for the global workspace.")
    args = parser.parse_args(argv)
    if (args.operation == "sync") != bool(args.fingerprint):
        parser.error("Supply the reviewed fingerprint to sync.")
    body = {"source": args.source, "workspace": args.workspace, "packages": read_directory(args.directory)}
    if args.operation == "sync":
        body["fingerprint"] = args.fingerprint
    home = args.home.absolute()
    if not (home/"install.json").is_file():
        parser.error("Install DeviceKit Host first.")
    prepare_home(home)
    with management_lock(home):
        config = json.loads((home/"install.json").read_text())
        start(home, config)
        control = json.loads((home/"keys.json").read_text())["control"]
        try:
            result = api(config["port"], "/_devicekit/templates", body, {"X-DeviceKit-Control": control}, timeout=120)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                raise ValueError(json.load(exc).get("error", "The package source changed.")) from None
            raise
    print(json.dumps(result, indent=2))


def windows_client_kit(release, manifest, directory):
    """Ship only the verified public client and its bundled Windows standard library."""
    files = manifest["files"]
    if "runtime/python.exe" not in files:
        raise ValueError("This release has no bundled Windows runtime. Use DeviceKit-client.zip with Python 3.10 or newer.")
    to_copy = {name: name for name in files if name.startswith("runtime/")}
    to_copy.update({"scripts/devicekit_remote.py":"devicekit_remote.py", "scripts/DeviceKitClient.cmd":"DeviceKitClient.cmd"})
    with zipfile.ZipFile(directory / "DeviceKit-client.zip") as portable:
        profile = json.loads(portable.read("server.json"))
    if set(profile) != {"host","port","certificate"}:
        raise ValueError("Refresh the public client profile from the gateway before exporting it.")
    target = directory / "DeviceKit-client-Windows.zip"
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        staged = Path(temp) / target.name
        with zipfile.ZipFile(staged, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("server.json", json.dumps(profile))
            for name, destination in sorted(to_copy.items()):
                content = (release / name).read_bytes()
                if hashlib.sha256(content).hexdigest() != files.get(name):
                    raise ValueError("An installed client file changed. Verify the installed release.")
                archive.writestr(destination, content)
        os.replace(staged, target)
    return target

