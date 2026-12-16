"""Serve an installed DeviceKit dashboard and API on one loopback port."""
import argparse
import hmac
import json
import os
from pathlib import Path
import threading
from devicekit.services.managed_gateway import ManagedGateway
from devicekit.services.reader_sessions import ReaderSessions

from werkzeug.exceptions import NotFound
from werkzeug.serving import WSGIRequestHandler, make_server
from werkzeug.utils import send_from_directory
from werkzeug.wrappers import Request, Response

ROOT = Path(__file__).resolve().parent.parent


class LocalHost:
    def __init__(self, port, instance, release, control):
        self.port = port
        self.instance = instance
        self.release = release
        self.control = control
        self.client = None
        self.api = None
        self.server = None
        self.gateway = ManagedGateway(port, self.require_worker)
        self.reader_sessions = ReaderSessions()
        self.dashboard = ROOT / "frontend" / "dist"
        self.html = (self.dashboard / "index.html").read_text(encoding="utf-8").replace(
            "<head>", '<head><meta name="devicekit-api" content="/api">', 1)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def status(self):
        consumer = self.client._job_consumer if self.client else None
        scheduler = self.client._job_scheduler if self.client else None
        return {"instance":self.instance, "release":self.release, "pid":os.getpid(), "gateway":self.gateway.status(),
                "worker_ready":bool(consumer and consumer.running), "scheduler_ready":bool(scheduler and scheduler.running)}

    def require_worker(self):
        if not self.client or not self.client._job_consumer or not self.client._job_consumer.running:
            raise ValueError("Start the local workflow worker before opening remote access.")

    def __call__(self, environ, start_response):
        request = Request(environ)
        origin = request.headers.get("Origin")
        if (request.host.lower() not in self.hosts or request.remote_addr != "127.0.0.1"
                or (origin and origin not in {"http://" + host for host in self.hosts})
                or (request.headers.get("Sec-Fetch-Site") == "cross-site" and request.method not in ("GET", "HEAD"))):
            return Response("Unknown host or origin.", status=403)(environ, start_response)
        path = request.path
        if path.startswith("/_devicekit/"):
            if path == "/_devicekit/status" and request.method == "GET":
                response = Response(json.dumps(self.status()), mimetype="application/json")
            elif (path in ("/_devicekit/stop", "/_devicekit/gateway/start", "/_devicekit/gateway/stop",
                          "/_devicekit/gateway/package", "/_devicekit/reader/install", "/_devicekit/templates", "/_devicekit/doctor",
                          "/_devicekit/reader-session/start", "/_devicekit/reader-session/stop", "/_devicekit/reader-session/status")
                  and request.method == "POST"
                  and hmac.compare_digest(request.headers.get("X-DeviceKit-Control", "").encode(), self.control.encode())):
                if path == "/_devicekit/stop":
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    response = Response(status=202)
                else:
                    try:
                        if path == "/_devicekit/doctor":
                            from devicekit.services.phone_setup import report
                            state = report(self.client, None, request.get_json(silent=True))
                        elif path.startswith("/_devicekit/reader-session/"):
                            if path.endswith("/start"):
                                self.require_worker()
                                state = self.reader_sessions.start(self.client, request.get_json(silent=True))
                            elif path.endswith("/stop"):
                                state = self.reader_sessions.stop()
                            else:
                                state = self.reader_sessions.status()
                        elif path == "/_devicekit/templates":
                            from devicekit.services.template_collections import MAX_BYTES, review_directory
                            if not request.content_length or request.content_length > MAX_BYTES + 4096:
                                raise ValueError("Choose a package directory under 8 MiB.")
                            self.require_worker()
                            state = review_directory(self.client, request.get_json(silent=True))
                        elif path == "/_devicekit/reader/install":
                            from devicekit.services.reader_install import install
                            self.require_worker()
                            state = install(self.client, ROOT, self.release, request.get_json(silent=True))
                        elif path.endswith("/package"):
                            from devicekit.services.remote_packages import local_review
                            import template_policy
                            self.require_worker()
                            state = local_review(self.client, request.get_json(silent=True), template_policy.directory())
                        else:
                            state = self.gateway.start(self.client) if path.endswith("/start") else self.gateway.stop()
                        response = Response(json.dumps(state), mimetype="application/json")
                    except (OSError, ValueError, LookupError) as exc:
                        response = Response(json.dumps({"error":str(exc)}), status=409, mimetype="application/json")
            else:
                response = Response(status=403)
            response.headers["Cache-Control"] = "no-store"
            return response(environ, start_response)
        if path.startswith("/api/") or path == "/health" or path.startswith(("/hooks/", "/ext/")):
            if path.startswith("/api/") and not (path == "/api/v1" or path.startswith("/api/v1/")):
                environ = {**environ, "PATH_INFO":path[4:]}
            return self.api(environ, start_response)
        if request.method not in ("GET", "HEAD"):
            return Response(status=405)(environ, start_response)
        try:
            response = (None if path in ("/", "/index.html") else
                        send_from_directory(self.dashboard, path.lstrip("/"), environ))
        except NotFound:
            response = None
        if response is None:
            if path != "/index.html" and "." in path.rsplit("/", 1)[-1]:
                return Response(status=404)(environ, start_response)
            response = Response(self.html, mimetype="text/html", headers={"Cache-Control":"no-store"})
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response(environ, start_response)


class LocalRequests(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        # Request paths can contain private hook tokens. Diagnose by status and method.
        if isinstance(code, int) and code >= 500:
            self.log("error", "%s request failed with status %s", self.command, code)


def main():
    os.environ["AGENT_ENROLLMENT_REQUIRED"] = "true"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    host = LocalHost(args.port, args.instance, args.release, os.environ.pop("DEVICEKIT_HOST_CONTROL"))
    server = make_server("127.0.0.1", args.port, host, threaded=True, request_handler=LocalRequests)
    host.server = server
    try:
        from devicekit import Client
        host.client = Client(output_dir=str(args.data / "output"))
        host.client.reader_sessions = host.reader_sessions
        host.api = host.client.build_app()
        if not all(host.status()[key] for key in ("worker_ready", "scheduler_ready")):
            raise RuntimeError("The workflow worker or scheduler did not start.")
        server.serve_forever()
    finally:
        try:
            host.reader_sessions.stop()
            host.gateway.stop(closing=True)
        finally:
            if host.client:
                host.client.stop_job_workers(wait=True)
            server.server_close()


if __name__ == "__main__":
    main()
