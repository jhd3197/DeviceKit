"""Replay screen landmarks and known false positives locally, then carry them to another host."""
import copy

import pytest

from devicekit.services import screen_actions as screens
from test_automation_bundles import install, transfer
from test_automation_library import app, apply, call


def test_rejected_layout_survives_repair_and_package_transfer(app):
    prefix = screens.READER + ":id/"
    first = apply(app, "record", name="Saved item detail", sample="original",
                  resource=prefix+"saved", landmark=prefix+"toolbar")
    added = apply(app, "record", item=first["id"], sample="other-item", expect="rejected")
    assert added["id"] == first["id"]
    apply(app, "record", item=first["id"], sample="updated", resource=prefix+"saved_marker")
    replay = call(app, "replay", {"copy": first["automation_id"]})["results"]
    assert [(r["expected"], r["result"]) for r in replay] == [
        ("verified","Verified"), ("verified","Verified"), ("rejected","Missing landmark")]
    exported = call(app, "export-bundle", {"item": first["template"], "slug": "reader-detail"})["bundle"]
    check = exported["checks"]["check-1"]
    assert exported["format"] == "devicekit-template/6" and check["landmarks"] == [prefix+"toolbar"]
    assert check["rejected"][0]["resources"] == {prefix+"saved": 1}
    preview, item = transfer(app, exported, "destination")
    assert preview["layouts_verified"] == 3
    dest = install(app, item["id"], "destination")
    replies = call(app, "replay", {"copy": dest}, headers={"Workspace": "destination"})["results"]
    assert [(r["expected"], r["result"]) for r in replies] == [(r["expected"], r["result"]) for r in replay]
    for change in ("false positive", "undeclared format", "private field", "duplicate landmark"):
        bad = copy.deepcopy(exported)
        evidence = bad["checks"]["check-1"]
        if change == "false positive":
            evidence["rejected"][0]["resources"][prefix+"toolbar"] = 1
        elif change == "undeclared format":
            bad["format"] = "devicekit-template/1"
        elif change == "private field":
            evidence["rejected"][0]["private_text"] = "discard"
        else:
            evidence["landmarks"].append(prefix+"toolbar")
        call(app, "import-bundle", {"bundle": bad}, status=400)


def test_no_positive_repair_can_admit_previously_rejected_screen(app):
    prefix = screens.READER + ":id/"
    item = apply(app, "record", sample="original", name="Saved marker", resource=prefix+"saved")
    call(app, "record", {"item": item["id"], "sample": "other-item", "expect": "rejected"}, status=400)
    apply(app, "record", item=item["id"], sample="updated", expect="rejected")
    refusal = call(app, "record", {"item": item["id"], "sample": "updated", "resource": prefix+"saved_marker"}, status=400)
    assert "break a recorded layout" in refusal["error"]
    snapshot = call(app, "capture", {"sample": "original"})
    result = call(app, "record", {"item": item["id"], "sample": "updated", "expect": "rejected",
                                  "observation": snapshot["fingerprint"]}, status=409)
    assert "changed" in result["error"]


def test_version_range_rejects_unknown_old_and_new_builds():
    prefix = screens.READER + ":id/"
    recorded = {**screens.capture(None, sample="original"), "version_code": 2}
    check = screens.candidate(None, recorded, prefix+"saved", "Saved marker", versions=[2,3], landmark=prefix+"toolbar")
    assert screens.match(check, recorded) == "Verified"
    assert screens.match(check, {**recorded, "version_code": 4}) == "Unsupported app version"
    assert screens.match(check, screens.capture(None, sample="original")) == "Unknown app version"
    assert screens.match(check, {**recorded, "resources": {prefix+"saved": 1, prefix+"toolbar": 2}}) == "Ambiguous landmark"
    for invalid in ([True,3], [3,2], [2], "2-3"):
        with pytest.raises(ValueError):
            screens.candidate(None, recorded, prefix+"saved", "Saved marker", versions=invalid)


def test_item_scope_follows_identity_across_shelf_order_and_transfer(app):
    prefix = screens.READER + ":id/"
    scope, marker = prefix+"field_notes_row", prefix+"row_saved"
    full = call(app, "capture", {"sample":"shelf"})["screen"]
    assert full["resources"][prefix+"row_title"] == 2
    added = apply(app, "record", name="Field Notes on shelf", sample="shelf", within=scope, resource=marker)
    check = {"item":added["id"]}
    assert call(app, "capture", {**check,"sample":"reordered-shelf"})["result"] == "Verified"
    for sample, reason in (("other-book-saved","Missing element"),("ambiguous-shelf","Ambiguous item container"),("login","Missing item container")):
        assert call(app, "capture", {**check,"sample":sample})["result"] == reason
        apply(app, "record", **check, sample=sample, expect="rejected")
    call(app, "record", {**check,"sample":"shelf","within":prefix+"reading_list_row","resource":marker},status=400)
    bundle = call(app, "export-bundle", {"item":added["template"],"slug":"reader-shelf"})["bundle"]
    assert bundle["format"] == "devicekit-template/7"
    evidence = bundle["checks"]["check-1"]
    assert evidence["within"] == scope and set(evidence["fixtures"][0]["resources"]) == {marker}
    preview, imported = transfer(app,bundle,"destination")
    assert preview["layouts_verified"] == 4
    flow = install(app,imported["id"],"destination")
    replay = call(app,"replay",{"copy":flow,"sample":"other-book-saved"},headers={"Workspace":"destination"})
    assert replay["results"][0]["result"] == "Missing element"
    for change in ("version", "scope", "count", "ambiguous data"):
        bad = copy.deepcopy(bundle)
        evidence = bad["checks"]["check-1"]
        if change == "version":
            bad["format"] = "devicekit-template/6"
        elif change == "scope":
            evidence["fixtures"][0]["within"] = prefix+"reading_list_row"
        elif change == "count":
            evidence["fixtures"][0]["scope_count"] = True
        else:
            evidence["rejected"][1]["resources"] = {marker:1}
        call(app,"import-bundle",{"bundle":bad},status=400)


def test_repair_suggestions_replay_all_layouts_without_changing_the_check(app):
    prefix = screens.READER + ":id/"
    saved = apply(app, "record", name="Bookmark indicator", sample="original", resource=prefix+"saved")
    info = call(app, "capture", {"item":saved["id"],"sample":"updated"})
    assert info["result"] == "Missing element"
    assert info["suggestions"] == [{"resource":prefix+"saved_marker","previous":prefix+"saved",
                                    "passing_layouts":2,"rejected_layouts":0}]
    assert call(app, "capture", {"item":saved["id"],"sample":"login"})["suggestions"] == []
    assert call(app, "capture", {"item":saved["id"],"sample":"ambiguous"})["suggestions"] == []
    apply(app, "record", item=saved["id"],sample="updated",expect="rejected")
    assert call(app, "capture", {"item":saved["id"],"sample":"updated"})["suggestions"] == []
    assert call(app, "replay", {"copy":saved["automation_id"]})["results"][-1]["expected"] == "rejected"
