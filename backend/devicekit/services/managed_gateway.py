"""Run the installed host's optional template-only TLS listener alongside its current worker."""
import socket
import threading
import time

from template_host import gateway_config
import template_policy


class ManagedGateway:
    def __init__(self, service_port, require_worker):
        self.service_port = service_port
        self.require_worker = require_worker
        self.lock = threading.RLock()
        self.server = self.thread = None
        self.closing = False

    def status(self):
        with self.lock:
            active = bool(self.thread and self.thread.is_alive() and self.server.started and not self.server.should_exit)
            return {"running":active, **({"host":self.server.config.host, "port":self.server.config.port} if active else {})}

    def start(self, runtime=None):
        import uvicorn
        with self.lock:
            if self.closing:
                raise ValueError("The local host is stopping.")
            if self.status()["running"]:
                return self.status()
            if self.thread and self.thread.is_alive():
                raise ValueError("The gateway is changing state. Check its status again.")
            self.require_worker()
            directory = template_policy.directory()
            policy = template_policy.read(directory / "policy.json")
            config = gateway_config(directory, policy, self.service_port, self.require_worker, runtime=runtime)
            config.load()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((config.host, config.port))
            except OSError:
                sock.close()
                raise ValueError("The private gateway address or port is unavailable.") from None
            self.server = uvicorn.Server(config)
            server = self.server
            def serve():
                with sock:
                    server.run(sockets=[sock])
            self.thread = threading.Thread(target=serve, name="devicekit-template-https", daemon=True)
            self.thread.start()
            deadline = time.monotonic() + 8
            while self.thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(.03)
            if not self.status()["running"]:
                server.should_exit = True
                raise ValueError("The HTTPS template gateway could not start.")
            return self.status()

    def stop(self, *, closing=False):
        with self.lock:
            self.closing |= closing
            if self.server:
                self.server.should_exit = True
            if self.thread:
                self.thread.join(10)
                if self.thread.is_alive():
                    raise ValueError("The gateway is finishing outstanding requests.")
            return self.status()
