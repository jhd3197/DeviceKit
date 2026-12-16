"""Backup verify ladder: none → listed → hashed (plan 25 part 6).

The non-obvious correctness lesson: hash the tar's members and compare each to the hash in
the **stored** ``manifest.json`` (written beside the tarball, so a corrupt tar can't have
rewritten it). Never trust a hash recomputed from the same file you're trying to prove good.
"""
from contextlib import nullcontext
from pathlib import Path
import json
import hashlib
import tarfile

from devicekit.models.backup import VERIFY_NONE, VERIFY_LISTED, VERIFY_HASHED

ARTIFACTS = {"config.json", "devicekit.db"}


def archive_members(tar):
    """The local backup format contains two regular files at the archive root."""
    members = {}
    for member in tar:
        if member.name not in ARTIFACTS or member.name in members or not member.isfile():
            raise ValueError("The archive contains an unexpected member.")
        members[member.name] = member
    if not members:
        raise ValueError("vacuous drill: 0 files in the archive")
    if members.keys() != ARTIFACTS:
        raise ValueError("The archive is missing a required file.")
    return members


def _load_stored_manifest(manifest_path):
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


def verify_backup(tar_path, manifest_path, *, destination=None):
    """Verify both regular files, optionally writing the verified stream into a fresh scratch directory."""
    detail = {"listed": False, "hashed": False}
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            members = archive_members(tar)
            detail.update(listed=True, members=sorted(members))
            artifacts = _load_stored_manifest(manifest_path)["artifacts"]
            if (not isinstance(artifacts, list) or len(artifacts) != len(ARTIFACTS)
                    or {a["name"] for a in artifacts} != ARTIFACTS
                    or any(not isinstance(a.get("sha256"), str) for a in artifacts)):
                raise ValueError("Manifest must list a hash for each backup file.")
            mismatches = []
            for art in artifacts:
                name = art["name"]
                target = (Path(destination) / name).open("xb") if destination is not None else nullcontext()
                with target as out, tar.extractfile(members[name]) as src:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: src.read(65536), b""):
                        digest.update(chunk)
                        if out is not None:
                            out.write(chunk)
                actual = digest.hexdigest()
                if actual != art["sha256"]:
                    mismatches.append({"name": name, "expected": art["sha256"], "actual": actual})
            if mismatches:
                return {"level": VERIFY_LISTED, "detail": {**detail, "mismatches": mismatches}}
    except (OSError, EOFError, tarfile.TarError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"level": VERIFY_LISTED if detail["listed"] else VERIFY_NONE,
                "detail": {**detail, "error": str(exc)}}
    return {"level": VERIFY_HASHED, "detail": {**detail, "hashed": True}}
