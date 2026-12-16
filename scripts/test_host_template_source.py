"""Sync two data-only repository releases through the shipped Windows CLI and run both on the host."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from devicekit_host import api


def verify(home):
    home = home.resolve()
    if not home.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not home.parent.name.startswith("devicekit-host-release-"):
        raise ValueError("Choose a disposable packaged host.")
    config = json.loads((home/"install.json").read_text())
    port = config["port"]
    assert api(port,"/_devicekit/status")["instance"] == config["instance"]
    library = "/api/automations/library/"
    def commit(op, body):
        plan = api(port,library+op,body)
        return api(port,library+op,{**body,"fingerprint":plan["fingerprint"],"commit":True})
    def run(flow,expected):
        started = api(port,"/api/automations/"+flow+"/run",{})["id"]
        for _ in range(120):
            row = api(port,"/api/automations/runs/"+started)
            if row["status"] not in ("queued","running"):
                assert row["status"] == "completed" and "Waited "+str(expected)+"ms" == row["step_results"][0]["output"]
                return started
            time.sleep(.25)
        raise AssertionError("Packaged worker did not complete the selected template.")
    slug = "directory-worker-"+uuid.uuid4().hex[:10]
    name = "private-templates"
    first = json.loads((home/"releases"/config["current"]["release"]/"examples/template-packages/worker-check-r1.devicekit.json").read_text())
    first.update(slug=slug)
    first["recipe"]["steps"][0]["config"]["delay"] = 1
    with tempfile.TemporaryDirectory(prefix="devicekit-template-source-") as scratch:
        repo = Path(scratch)
        def cli(op, *extra, ok=True):
            command = [sys.executable,"-B",str(home/"devicekit_host.py"),"templates",op,name,str(repo),"--home",str(home),*extra]
            result = subprocess.run(command,capture_output=True,text=True,timeout=90)
            if ok:
                assert result.returncode == 0, result.stderr[-800:]
                return json.loads(result.stdout)
            assert result.returncode != 0
            return result.stderr
        def publish():
            review = cli("review")
            assert len(review["additions"]) == 1
            return cli("sync","--fingerprint",review["fingerprint"])
        def select(release):
            rows = api(port, library+"packages")["packages"]
            row, = [r for r in rows if r["source"]==name and r["slug"]==slug and r["release"]==release]
            return commit("import-package",{k:row[k] for k in ("source","slug","release","sha256")})
        original = repo/(slug+"-r1.devicekit.json")
        original.write_text(json.dumps(first),encoding="utf-8")
        assert publish()["added"] == 1
        entry = select(1)
        flow = commit("install",{"item":entry["id"],"version":entry["version"],"inputs":{}})["automation_id"]
        previous = run(flow,1)
        original.unlink()
        second = {**first, "release":2}
        second["recipe"]["steps"][0]["config"]["delay"] = 2
        changed = repo/(slug+"-r2.devicekit.json")
        changed.write_text(json.dumps(second),encoding="utf-8")
        old_review = cli("review")
        second["recipe"]["steps"][0]["config"]["delay"] = 3
        changed.write_text(json.dumps(second),encoding="utf-8")
        assert "changed" in cli("sync","--fingerprint",old_review["fingerprint"],ok=False).lower()
        assert publish()["added"] == 1
        assert select(1)["id"] == entry["id"]
        following = select(2)
        assert following["id"] == entry["id"]
        retained = run(flow,1)
        upgraded = commit("install",{"item":entry["id"],"version":following["version"],"copy":flow,"inputs":{}})
        assert upgraded["automation_id"] == flow
        latest = run(flow,3)
        assert not cli("review")["additions"]
        second["recipe"]["name"] = "An incompatible replacement"
        changed.write_text(json.dumps(second),encoding="utf-8")
        assert "different content" in cli("review",ok=False)
        return {"source":name,"workflow":flow,"first":previous,"retained_until_update":retained,"updated":latest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home",type=Path,required=True)
    print(json.dumps(verify(parser.parse_args().home)))
