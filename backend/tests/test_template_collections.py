"""Discover immutable releases from a reviewed template source and install through the real library."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from devicekit.db import session_scope
from devicekit.models.automation import TemplatePackage
from devicekit.services import template_bundles, template_collections as catalog
from devicekit.services.template_catalog import ReviewChanged
from test_automation_bundles import app, drain_one, install
from test_template_catalog import Host

WS = str(uuid.uuid4())


def package(slug="worker-check", version=1):
    return json.loads((catalog.SHIPPED/f"{slug}-r{version}.devicekit.json").read_text(encoding="utf-8"))


def sync(bundles, source="local-recipes"):
    data = {"workspace": WS, "source":source, "packages":bundles}
    review = catalog.review_directory(Host(), data)
    return catalog.review_directory(Host(), {**data,"fingerprint":review["fingerprint"]})


def test_offline_cli_checks_immutable_releases_and_transitive_child_pins(tmp_path):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    root, prior, shared = [tmp_path / name for name in ("new recipes", "baseline", "other source")]
    for folder in (root, prior, shared):
        folder.mkdir()

    def write(folder, bundle, **options):
        path = folder / f"{bundle['slug']}-r{bundle['release']}.devicekit.json"
        path.write_text(json.dumps(bundle, **options), encoding="utf-8")

    def check(*options, error=None):
        result = subprocess.run([sys.executable, "-B", str(scripts / "devicekit_host.py"), "templates", "check",
                                 str(root), *map(str, options)], capture_output=True, text=True, timeout=15)
        if error:
            assert result.returncode and error in result.stderr
        else:
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)

    worker = package()
    worker["recipe"]["name"] = "Lectura en español"
    group = package("worker-group")
    group["recipe"]["children"]["child-1"]["sha256"] = template_bundles.package_checksum(worker)
    parent = deepcopy(group)
    parent["slug"] = "nested-group"
    parent["recipe"]["children"]["child-1"] = {"slug":group["slug"], "release":1,
                                              "sha256":template_bundles.package_checksum(group)}
    write(root, parent)
    write(shared, group)
    check("--dependencies", shared, error="needs worker-check release 1")
    write(shared, worker, ensure_ascii=False)
    check(error="needs worker-group release 1")
    write(prior, parent, indent=4)
    result = check("--dependencies", shared, "--baseline", prior)
    assert result["releases"][0]["sha256"] == template_bundles.package_checksum(parent)
    assert (result["dependency_releases"], result["new_releases"], result["retained_releases"]) == (2, 0, 1)
    worker["recipe"]["name"] = "Another worker"
    write(shared, worker)
    check("--dependencies", shared, error="needs worker-check release 1")
    parent["recipe"]["name"] = "Rewritten group"
    write(root, parent)
    check("--baseline", prior, error="add a new release number")


def test_catalog_import_preserves_provenance_and_runs_the_selected_release(app):
    assert sync([package()])["added"] == 1
    assert sync([package()])["added"] == 0
    url = "/automations/library/packages"
    rows = app.get(url, headers={"Workspace":WS}).json["packages"]
    custom, = [r for r in rows if r["source"] == "local-recipes"]
    assert not custom["compatibility"] and custom["sha256"] == template_bundles.package_checksum(package())
    assert any(r["slug"] == "reader-save" and r["release"] == 2 and r["cases"] == 3 for r in rows)
    assert any(r["slug"] == "tunotica-channel" and r["release"] == 3 and r["compatibility"] for r in rows)
    assert not any(r["source"] == "local-recipes" for r in app.get(url).json["packages"])
    ref = {k:custom[k] for k in ("source","slug","release","sha256")}
    assert app.post("/automations/library/import-package",json=ref).status_code == 404
    def choose(data):
        return app.post("/automations/library/import-package",headers={"Workspace":WS},json=data)
    assert choose({**ref,"sha256":"0"*64}).status_code == 409
    reviewed = choose(ref).json
    assert reviewed["bundle"] == package() and reviewed["origin"]["collection"] == "local-recipes"
    entry = choose({**ref,"commit":True,"fingerprint":reviewed["fingerprint"]}).json
    flow = install(app,entry["id"],WS,inputs={})
    headers = {"Workspace":WS}
    copy = app.get("/automations/"+flow,headers=headers).json
    assert copy["template_source"]["origin"]["collection"] == "local-recipes"
    started = app.post("/automations/"+flow+"/run",headers=headers,json={}).json
    drain_one()
    assert app.get("/automations/runs/"+started["id"],headers=headers).json["status"] == "completed"


def test_append_only_updates_preserve_older_releases_and_reject_stale_review(app):
    initial = package()
    sync([initial])
    changed = deepcopy(initial)
    changed["recipe"]["name"] = "Changed worker"
    with pytest.raises(ReviewChanged, match="different content"):
        sync([changed])
    changed["release"] = 2
    data = {"workspace":WS,"source":"local-recipes","packages":[changed]}
    review = catalog.review_directory(Host(),data)
    assert review["retained"][0]["release"] == 1 and review["additions"][0]["release"] == 2
    other = deepcopy(changed)
    other["release"] = 3
    sync([other])
    with pytest.raises(ReviewChanged,match="changed"):
        catalog.review_directory(Host(),{**data,"fingerprint":review["fingerprint"]})
    assert sync([changed])["available"] == 3
    with session_scope() as s:
        assert s.query(TemplatePackage).count() == 3


def test_indexing_optional_drivers_keeps_their_code_out_of_the_source(app):
    bundle = package("tunotica-channel", 3)
    sync([bundle])
    row, = [r for r in catalog.listing(Host(),WS)["packages"] if r["source"] == "local-recipes"]
    assert row["drivers"][0]["version"] == "1.4.0" and row["compatibility"]
    with pytest.raises(ValueError,match="unavailable|differ"):
        catalog.import_package(Host(),WS,{k:row[k] for k in ("source","slug","release","sha256")})
    bad = deepcopy(bundle)
    bad["code"] = "arbitrary"
    with pytest.raises(ValueError):
        sync([bad])
    with pytest.raises(ValueError,match="appears twice"):
        sync([bundle,bundle])
    with pytest.raises(ValueError):
        sync([bundle],source="devicekit")
