"""Boot drivers in the candidate state before switching a Windows host to a new release."""
import inspect
from pathlib import Path
import sys


def verify(backend):
    sys.path.insert(0, str(backend))
    from flask import Flask
    from devicekit import Client

    client = Client(output_dir=str(Path.cwd() / "preflight-output"))
    expected = {}
    for row in client.list_extensions():
        pending = row.get("driver_releases", {}).get("pending")
        if pending or row["status"] in ("active", "disabled"):
            expected[row["slug"]] = (pending["sha256"] if pending else row["sha256"],
                                     "disabled" if row["status"] == "disabled" else "active")
    # Old releases also expose a boot loader. They predate the strict-registration option.
    options = {"strict": True} if "strict" in inspect.signature(client.load_all_extensions).parameters else {}
    client.load_all_extensions(Flask("devicekit_driver_preflight"), **options)
    for slug, (checksum, status) in expected.items():
        row = client.get_extension(slug)
        if not row or row["status"] != status or row["sha256"] != checksum or slug not in client._extensions:
            raise ValueError(f"Could not load the selected build of {slug}.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve(strict=True))
