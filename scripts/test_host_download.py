"""Check the complete Windows download and the bytes actually extracted for first launch."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from build_host import LAUNCHER
from build_client_kit import read_public_profile
from host_bundle import file_digest, verify_archive


def check_bundled_templates(extracted, nested, files):
    names = [name for name in files if name.startswith("examples/template-packages/") and name.endswith(".devicekit.json")]
    with tempfile.TemporaryDirectory(prefix="DeviceKit template author ") as folder:
        source = Path(folder) / "packages"
        source.mkdir()
        with zipfile.ZipFile(nested) as host:
            for name in names:
                (source / Path(name).name).write_bytes(host.read(name))
        local = Path(folder) / "Local AppData"
        local.mkdir()
        env = {**os.environ, "LOCALAPPDATA":str(local), "PATH":str(Path(os.environ["SYSTEMROOT"]) / "System32")}
        result = subprocess.run([str(extracted.resolve() / "DeviceKit.cmd"), "templates", "check", str(source)],
                                cwd=folder, env=env, text=True, capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError(result.stderr.strip())
        releases = json.loads(result.stdout)["releases"]
        if len(releases) != len(names) or not names or (local / "DeviceKitHost").exists():
            raise ValueError("The extracted host launcher did not verify every bundled template on the clean profile.")
        return len(releases)


def check_client(client, public_kit, extracted):
    """Compare every exported member to the release and the host's public profile."""
    pin = (extracted / "DeviceKitHost.sha256").read_text(encoding="ascii").strip()
    manifest = verify_archive(extracted / "DeviceKitHost.zip", expected=pin)
    expected = {name: checksum for name, checksum in manifest["files"].items() if name.startswith("runtime/")}
    for name in ("devicekit_remote.py", "DeviceKitClient.cmd"):
        expected[name] = manifest["files"]["scripts/" + name]
    if read_public_profile(public_kit) != read_public_profile(client):
        raise ValueError("The Windows client kit does not match the host's public gateway profile.")
    with zipfile.ZipFile(client) as archive:
        members = archive.namelist()
        if len(members) != len(expected) + 1 or set(members) != {*expected, "server.json"}:
            raise ValueError("The Windows client kit contains a different inventory from the release.")
        for name, checksum in expected.items():
            with archive.open(name) as member:
                if hashlib.file_digest(member, "sha256").hexdigest() != checksum:
                    raise ValueError(f"The Windows client file differs from its reviewed release: {name}")
    return {"sha256": file_digest(client), "files": len(members), "public_profile_matches": True}


def verify(download, extracted, *, windows_only=False):
    checksum = download.with_name(download.name + ".sha256").read_text(encoding="utf-8").split()
    if checksum != [file_digest(download), download.name]:
        raise ValueError("The download did not match its checksum or filename.")
    nested = extracted / "DeviceKitHost.zip"
    manifest = verify_archive(nested, expected=(extracted / "DeviceKitHost.sha256").read_text().strip())
    files = manifest["files"]
    if windows_only:
        if "runtime/python.exe" not in files or "DeviceKit.exe" not in files:
            raise ValueError("A public Windows preview needs the bundled interpreter and launcher.")
        if any(name.lower().endswith((".apk", ".aab", ".jks", ".keystore", ".key", ".pfx", ".p12", ".db", ".env"))
               for name in files):
            raise ValueError("The Windows release includes an Android package, signing material or local state.")
    bootstrap = set(LAUNCHER)
    if "runtime/python.exe" in files:
        bootstrap.add("DeviceKit.exe")
    bootstrap.update(name for name in files if name.startswith(("runtime/", "docs/")))
    bootstrap.add("LICENSE")
    expected = bootstrap | {"DeviceKitHost.zip", "DeviceKitHost.sha256", "Start here.txt"}
    extracted_files = {item.relative_to(extracted).as_posix() for item in extracted.rglob("*") if item.is_file()}
    if extracted_files != expected:
        raise ValueError("The extracted distribution has a different inventory from the download.")
    with zipfile.ZipFile(download) as archive:
        members = archive.namelist()
        if len(members) != len(expected) or set(members) != expected:
            raise ValueError("The outer ZIP failed its inventory check.")
        for name in members:
            with archive.open(name) as member:
                packed = hashlib.file_digest(member, "sha256").hexdigest()
            if file_digest(extracted / name) != packed:
                raise ValueError(f"The extracted file differs from the download: {name}")
            if name in bootstrap and files[name] != packed:
                raise ValueError(f"The bootstrap file differs from the verified host bundle: {name}")
    result = {"version": manifest["version"], "release": manifest["release"], "download_sha256": checksum[0],
              "outer_files": len(expected), "inner_files": len(files)}
    if os.name == "nt" and "runtime/python.exe" in files:
        result["checked_template_releases"] = check_bundled_templates(extracted, nested, files)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("download", type=Path)
    parser.add_argument("extracted", type=Path)
    parser.add_argument("--windows-only", action="store_true", help="Check the public Windows distribution policy")
    parser.add_argument("--client", type=Path, help="Also check the separately exported Windows client ZIP")
    parser.add_argument("--public-kit", type=Path, help="Host's original public kit for the expected gateway identity")
    args = parser.parse_args()
    if bool(args.client) != bool(args.public_kit):
        parser.error("Use --client and --public-kit together.")
    result = verify(args.download, args.extracted, windows_only=args.windows_only)
    if args.client:
        result["windows_client"] = check_client(args.client, args.public_kit, args.extracted)
    print(json.dumps(result, indent=2))
