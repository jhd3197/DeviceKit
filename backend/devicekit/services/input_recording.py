"""Capture and dispatch one explicitly requested recording tap while its phone is reserved."""
import time
import uuid

from devicekit.services import screen_actions, workflow_screen
from devicekit.services.template_catalog import ReviewChanged


def tap(client, session, data):
    if not isinstance(data, dict) or set(data) != {"device_id","x","y","mode","request_id"}:
        raise ValueError("Choose a point, recording mode and request ID.")
    if data["device_id"] != session["device_id"]:
        raise ReviewChanged("This recording belongs to another phone.")
    x, y, mode = data["x"], data["y"], data["mode"]
    if any(type(value) is not int or not 0 <= value <= 65535 for value in (x,y)) or mode not in ("resource","coordinates"):
        raise ValueError("Choose a valid screen position and tap recording mode.")
    try:
        request_id = str(uuid.UUID(data["request_id"]))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("Choose a valid tap request ID.") from None
    previous = session["_requests"].get(request_id)
    if previous:
        if previous["input"] != (x,y,mode):
            raise ReviewChanged("This tap request ID was used for a different input.")
        if previous["result"] is None:
            raise ReviewChanged("The previous tap has no confirmed reply. Check the phone before continuing.")
        return previous["result"]
    if len(session["_requests"]) >= 512 or len(session["actions"]) >= 512:
        raise ValueError("Finish this recording before adding more steps.")
    device = session["device_id"]
    with workflow_screen.external_screen(client, device) as verify:
        if not session["_connection"] or client.screen_connection(device) != session["_connection"]:
            raise ReviewChanged("The recorded phone connection changed. Start a new recording.")
        phone = client.get_device(device)
        width, height = phone.window_size()
        if x >= width or y >= height:
            raise ValueError("The screen size changed. Refresh the phone view.")
        if mode == "coordinates":
            action = {"type":"tap","x":x,"y":y}
        else:
            selected = screen_actions.tap_control(phone,x,y)
            if screen_actions.tap_control(phone,x,y) != selected:
                raise ReviewChanged("The control moved. Refresh the phone view and choose it again.")
            action = {"type":"tap_by_resource_id",**selected}
        verify()
        request = session["_requests"][request_id] = {"input":(x,y,mode),"result":None}
        try:
            if mode == "resource":
                client.click_by_resource_id(action["resource_id"],device)
            else:
                client.click(x,y,device)
            verify()
        except Exception:
            raise ReviewChanged("The tap has no confirmed reply. Check the phone before continuing.") from None
        session["actions"].append({**action,"recorded_at":time.time()})
        request["result"] = {"count":len(session["actions"]),"type":action["type"]}
        return request["result"]
