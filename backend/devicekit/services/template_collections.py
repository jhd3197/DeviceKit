"""Browse shipped recipes and immutable releases from an operator-reviewed template directory."""
import json
from pathlib import Path
import re
import time
import uuid

from devicekit.db import session_scope
from devicekit.models.automation import TemplatePackage
from devicekit.services import phone_operations, portable_logic, template_bundles as bundles
from devicekit.services.phone_library import digest
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

BUILTIN = "devicekit"
SHIPPED = Path(__file__).resolve().parents[3] / "examples" / "template-packages"
MAX_RELEASES = 128
MAX_BYTES = 8 * 1024 * 1024
SOURCE = bundles.SLUG
KIND = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,95}")
VERSION = re.compile(r"[0-9][a-zA-Z0-9.+-]{0,79}")


def _descriptor(client, bundle):
    name, recipe, _ = bundles.validate_shape(bundle)
    expected = bundle["requires"]
    graph = bool(recipe.get("graph"))
    actions = {node["type"].removeprefix("dk.") for node in bundles._nodes(recipe)
               if not (graph and node["type"] in {"manual-trigger", "call-flow", *portable_logic.TYPES})}
    if not isinstance(expected, dict) or expected.keys() != actions or any(not KIND.fullmatch(k) for k in actions):
        raise ValueError("Each action must identify its required provider.")
    drivers = {}
    from devicekit.mixins.automation import STEP_TYPES
    for kind, driver in expected.items():
        if driver is None:
            if kind not in STEP_TYPES:
                raise ValueError(f"{kind} is not a built-in action.")
            continue
        if (not isinstance(driver, dict) or set(driver) != {"slug","version","permissions"}
                or not isinstance(driver["slug"], str) or not SOURCE.fullmatch(driver["slug"])
                or not isinstance(driver["version"], str) or not VERSION.fullmatch(driver["version"])
                or not isinstance(driver["permissions"], list) or len(driver["permissions"]) > 64
                or any(not isinstance(p, str) or not KIND.fullmatch(p) for p in driver["permissions"])):
            raise ValueError("Each external action needs a driver name, version and permissions.")
        drivers[(driver["slug"], driver["version"])] = driver
    try:
        bundles.verify_providers(client, recipe, expected)
        issue = None
    except ValueError as exc:
        issue = str(exc)
    cases = bundle.get("cases", [])
    if not isinstance(cases, list):
        raise ValueError("Expected a list of template regression cases.")
    return {"slug": bundle["slug"], "release": bundle["release"], "name": name, "format": bundle["format"],
            "actions": sorted(actions), "drivers": list(drivers.values()), "compatibility": issue,
            "child_packages": list((recipe.get("children") or {}).values()),
            "account_role": recipe.get("account_role"), "cases": len(cases), "sha256": bundles.package_checksum(bundle)}


def _shipped():
    if not SHIPPED.is_dir():
        return []
    packages = []
    for path in sorted(SHIPPED.glob("*.devicekit.json")):
        if path.is_symlink() or path.stat().st_size > bundles.MAX_BYTES:
            raise ValueError("A bundled template failed its file check.")
        package = json.loads(path.read_text(encoding="utf-8"))
        if path.name != f"{package['slug']}-r{package['release']}.devicekit.json":
            raise ValueError("A bundled template has an inconsistent release name.")
        packages.append(package)
    return packages


def listing(client, workspace):
    entries = [{**_descriptor(client, b), "source": BUILTIN} for b in _shipped()]
    with session_scope() as s:
        rows = s.query(TemplatePackage.source, TemplatePackage.summary).filter_by(owner_scope=owner_scope(workspace)).order_by(
            TemplatePackage.source, TemplatePackage.slug, TemplatePackage.release.desc())
        for row in rows:
            info = dict(row.summary)
            providers = info.pop("requires")
            try:
                bundles.verify_providers(client, {"steps": [{"type": kind} for kind in providers], "graph": None}, providers)
                info["compatibility"] = None
            except ValueError as exc:
                info["compatibility"] = str(exc)
            entries.append({**info, "source": row.source})
    return {"packages": sorted(entries, key=lambda e:(e["name"].casefold(), e["source"], -e["release"]))}


def _select(workspace, data):
    key = data.get("source"), data.get("slug"), data.get("release")
    source, slug, version = key
    if (not isinstance(source, str) or not SOURCE.fullmatch(source) or not isinstance(slug, str)
            or not SOURCE.fullmatch(slug) or type(version) is not int or not 1 <= version <= 1_000_000):
        raise ValueError("Select a source, package name and release number.")
    if source == BUILTIN:
        bundle = next((b for b in _shipped() if (b["slug"], b["release"]) == (slug, version)), None)
    else:
        with session_scope() as s:
            row = s.get(TemplatePackage, (owner_scope(workspace), *key))
            bundle = row.bundle if row else None
    if bundle is None:
        raise LookupError("This package release is unavailable in this workspace.")
    if bundles.package_checksum(bundle) != data.get("sha256"):
        raise ReviewChanged("The selected release changed. Refresh the package list.")
    return bundle


def import_package(client, workspace, data):
    if data.keys() - {"source", "slug", "release", "sha256", "fingerprint", "commit"}:
        raise ValueError("Select a release from the package list.")
    bundle = _select(workspace, data)
    result = bundles.transfer(client, workspace, {**data, "bundle": bundle}, exporting=False, collection=data["source"])
    if data.get("commit") is not True:
        result["bundle"] = bundle
    return result


def review_directory(client, data):
    if (not isinstance(data, dict) or data.keys() - {"source","workspace","packages","fingerprint"}
            or not isinstance(data.get("source"), str) or not SOURCE.fullmatch(data["source"]) or data["source"] == BUILTIN):
        raise ValueError("Choose a lowercase source name other than devicekit.")
    source = data["source"]
    workspace = str(uuid.UUID(str(data["workspace"]))) if data.get("workspace") else None
    scope = owner_scope(workspace)
    contents = data.get("packages")
    if not isinstance(contents, list) or not 1 <= len(contents) <= MAX_RELEASES or len(bundles._bytes(contents)) > MAX_BYTES:
        raise ValueError("A directory can contain 1–128 releases totaling up to 8 MiB per review.")
    proposed = {}
    for bundle in contents:
        info = _descriptor(client, bundle)
        key = info["slug"], info["release"]
        if key in proposed:
            raise ValueError("A package release appears twice in the directory.")
        if not info["compatibility"]:
            bundles._validate(client, bundle)
        elif "cases" in bundle:
            from devicekit.services.template_cases import verify
            verify(bundle["recipe"], bundle["cases"], portable=True)
        proposed[key] = info, bundle
    with session_scope() as s:
        phone_operations.admission(s, lock=True)
        rows = s.query(TemplatePackage.slug, TemplatePackage.release, TemplatePackage.checksum).filter_by(
            owner_scope=scope, source=source).all()
        existing = {(r.slug, r.release): r.checksum for r in rows}
        additions = []
        for key in sorted(proposed):
            info, _ = proposed[key]
            if key not in existing:
                additions.append(info)
            elif existing[key] != info["sha256"]:
                raise ReviewChanged(f"{key[0]} release {key[1]} already has different content. Give the change a new release number.")
        retained = [{"slug": k[0], "release": k[1], "sha256": existing[k]} for k in sorted(existing.keys() - proposed.keys())]
        if additions and s.query(TemplatePackage).filter_by(owner_scope=scope).count() + len(additions) > 512:
            raise ValueError("This workspace's package catalog can hold up to 512 releases.")
        plan = {"source": source, "workspace": workspace, "additions": additions, "retained": retained,
                "unchanged": [{"slug": k[0], "release": k[1], "sha256": existing[k]} for k in sorted(existing.keys() & proposed.keys())]}
        stamp = digest(plan)
        if "fingerprint" not in data:
            return {**plan, "fingerprint": stamp}
        if stamp != data["fingerprint"]:
            raise ReviewChanged("The directory, installed providers or catalog changed. Review the current contents.")
        for info in additions:
            key = info["slug"], info["release"]
            bundle = proposed[key][1]
            s.add(TemplatePackage(owner_scope=scope, source=source, slug=key[0], release=key[1],
                                  checksum=info["sha256"], summary={**info, "requires": bundle["requires"]},
                                  bundle=bundle, added_at=time.time()))
        return {"source": source, "workspace": workspace, "added": len(additions),
                "available": len(existing)+len(additions), "fingerprint": stamp}
