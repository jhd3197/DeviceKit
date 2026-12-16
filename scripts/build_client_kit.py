"""Export a self-contained Windows client for an existing DeviceKit host's public gateway profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import tempfile
import zipfile

from devicekit_remote import lan_address
from host_bundle import file_digest, verify_archive
from host_templates import unique_keys, windows_client_kit


def read_public_profile(public_kit):
    """Read the public gateway address and its single pinned certificate."""
    with zipfile.ZipFile(public_kit) as source:
        if source.namelist().count("server.json") != 1 or source.getinfo("server.json").file_size > 16384:
            raise ValueError("Choose a public client kit with one gateway profile.")
        profile = json.loads(source.read("server.json"), object_pairs_hook=unique_keys)
    if (not isinstance(profile, dict) or set(profile) != {"host","port","certificate"}
            or not isinstance(profile["host"], str) or not lan_address(profile["host"])
            or type(profile["port"]) is not int or not 1 <= profile["port"] <= 65535):
        raise ValueError("Choose a public gateway profile with a private IPv4 address and port.")
    pem = profile["certificate"]
    if not isinstance(pem, str) or pem.count("-----BEGIN ") != 1 or pem.count("-----END ") != 1:
        raise ValueError("The gateway profile must contain one public certificate.")
    der = ssl.PEM_cert_to_DER_cert(pem)
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=der)
    return profile, hashlib.sha256(der).hexdigest()


def export(release, public_kit, output):
    output = output.absolute()
    if output.exists() or output.suffix.lower() != ".zip":
        raise ValueError("Choose a new output ZIP filename.")
    profile, certificate_sha256 = read_public_profile(public_kit)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        stage = Path(scratch)
        extracted = stage / "release"
        checksum = (release / "DeviceKitHost.sha256").read_text(encoding="ascii").strip()
        if not re.fullmatch("[0-9A-Fa-f]{64}", checksum):
            raise ValueError("The Windows release needs a valid host archive checksum.")
        manifest = verify_archive(release / "DeviceKitHost.zip", expected=checksum, destination=extracted)
        with zipfile.ZipFile(stage / "DeviceKit-client.zip", "x") as public:
            public.writestr("server.json", json.dumps(profile))
        kit = windows_client_kit(extracted, manifest, stage)
        checksum = file_digest(kit)
        if os.name == "nt":
            os.rename(kit, output)
        else:
            os.link(kit, output)
    return {"client_kit":str(output), "sha256":checksum, "release":manifest["release"],
            "host":profile["host"], "port":profile["port"], "certificate_sha256":certificate_sha256}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="Extracted trusted Windows host download")
    parser.add_argument("--public-kit", required=True, type=Path, help="Existing DeviceKit-client.zip from the host")
    parser.add_argument("--output", required=True, type=Path, help="New Windows client ZIP")
    args = parser.parse_args()
    try:
        print(json.dumps(export(args.release, args.public_kit, args.output), indent=2))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")
