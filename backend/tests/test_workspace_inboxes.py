"""A workspace notification stays in the selected inbox at every delivery stage."""
from flask import Flask, g, request
import pytest

from devicekit.mixins.notifications import NotificationsMixin
from devicekit.notifications.config import NotificationChannelService
from devicekit.notifications.consumer import deliver
from devicekit.notifications.service import NotificationService
from devicekit.models.notification import NotificationDelivery
from devicekit.routes.notifications import make_blueprint
from devicekit.services.principal import Principal


@pytest.fixture
def inbox_api(fresh_db):
    app = Flask(__name__)
    app.register_blueprint(make_blueprint(NotificationsMixin(), None))
    @app.before_request
    def identity():
        g.principal = Principal(kind="apikey", workspace_id=request.headers.get("Workspace"),
                                scopes=request.headers.get("Scopes", "notifications:read,notifications:write").split(","))
    return app.test_client()


def test_two_private_inboxes_and_host_channels(inbox_api):
    a = NotificationService.send("reader.saved", recipient="workspace:a")
    b = NotificationService.send("reader.saved", recipient="workspace:b")
    host = NotificationService.send("device.offline")
    own = {"Workspace":"a"}
    listing = inbox_api.get("/notifications", headers=own)
    assert [row["id"] for row in listing.json["notifications"]] == [a["id"]]
    for other in (b, host):
        path = "/notifications/" + other["id"]
        assert inbox_api.get(path, headers=own).status_code == 404
        assert inbox_api.put(path + "/read", headers=own, json={}).status_code == 404
        assert inbox_api.delete(path, headers=own).status_code == 404
    assert inbox_api.get("/notifications?recipient=workspace:a").status_code == 404
    assert inbox_api.get("/notifications?recipient=default", headers=own).status_code == 404
    assert inbox_api.put("/notifications/" + a["id"] + "/read", headers=own).json["read"]
    assert inbox_api.get("/notifications/channels", headers={"Workspace":"a","Scopes":"*"}).status_code == 403
    assert inbox_api.post("/notifications/digests/flush", headers=own).status_code == 403
    assert inbox_api.delete("/notifications", headers=own).json["deleted"] == 1
    assert NotificationService.get(b["id"]) and NotificationService.get(host["id"])


def test_workspace_alert_is_never_queued_for_a_host_channel(fresh_db, monkeypatch):
    NotificationChannelService.set("webhook", enabled=True, config={"url":"https://example.invalid/inbox"})
    monkeypatch.setattr("devicekit.notifications.channels.webhook.transmit",
                        lambda *args: pytest.fail("Workspace alert reached an unbound destination"))
    for subject in ("automation_run", "digest"):
        note = NotificationService.send("workflow.finished", subject_type=subject, recipient="workspace:a")
        deliveries = NotificationService.list_deliveries(note["id"])
        assert [d["channel"] for d in deliveries] == ["inapp"]
        # Earlier versions may have persisted a delivery before a host upgrade.
        stale = NotificationService.record_delivery(note["id"], "webhook", NotificationDelivery.STATUS_PENDING)
        assert deliver({"payload":{"delivery_id":stale["id"]}}) == {"skipped":"workspace notification"}
        assert NotificationService.get_delivery(stale["id"])["status"] == NotificationDelivery.STATUS_SKIPPED
