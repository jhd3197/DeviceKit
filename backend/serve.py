"""Run the DeviceKit backend as a quiet background service.

``app.py`` is the dev entry point: Flask debug on (its reloader runs the startup code twice, so
two sets of job workers), console logging, listening on every interface. This is the one for a
machine that keeps DeviceKit running, e.g. a scheduled task started at login with ``pythonw.exe``
(no console window):

    backend\\.venv\\Scripts\\pythonw.exe backend\\serve.py

- Debug and the reloader are always off, so scheduled jobs run once.
- It listens on ``127.0.0.1`` unless ``DEVICEKIT_SERVICE_HOST`` says otherwise: the API has no
  key by default and can run ``adb shell`` on every connected phone. Set ``API_KEY`` before
  opening it to the network.
- Output goes to ``backend/output/logs/devicekit-service.log``; the previous run's log is kept
  as ``devicekit-service.prev.log``.
- It exits at once if something already answers on the port (a dev server, another copy), so two
  schedulers never drive the same phones.
"""
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "output", "logs")
LOG_PATH = os.path.join(LOG_DIR, "devicekit-service.log")
PREV_LOG_PATH = os.path.join(LOG_DIR, "devicekit-service.prev.log")


def _redirect_output(rotate):
    os.makedirs(LOG_DIR, exist_ok=True)
    if rotate and os.path.exists(LOG_PATH):
        try:
            os.replace(LOG_PATH, PREV_LOG_PATH)
        except OSError:
            pass  # still open in another process: keep appending
    out = open(LOG_PATH, "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = out


def _port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    os.chdir(HERE)
    sys.path.insert(0, HERE)
    os.environ["DEBUG_MODE"] = "false"

    import logging
    from config import API_PORT, LOG_LEVEL

    host = os.environ.get("DEVICEKIT_SERVICE_HOST", "127.0.0.1")
    if _port_in_use(API_PORT):
        _redirect_output(rotate=False)   # the running copy owns the log: only add a line
        print(f"DeviceKit service: port {API_PORT} already answers; another DeviceKit is running. "
              f"Not starting.", flush=True)
        return 1
    _redirect_output(rotate=True)

    logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO))
    from devicekit import Client

    print(f"DeviceKit service: starting on {host}:{API_PORT} (debug off)", flush=True)
    Client().api_app(host=host, port=API_PORT, debug=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
