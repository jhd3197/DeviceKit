"""A short-lived TLS connection from an approved Reader agent. Only two item-state queries exist."""
from collections import OrderedDict
from datetime import timedelta
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import ssl
import tempfile
import threading
import time
import uuid

from devicekit.db import session_scope
from devicekit.services import agent_screens, app_accounts, phone_readiness, reader_action, workflow_screen
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.run_reviews import owner_scope

ACTION = "check_agent_reader_item"
FIELDS = ("saved", "read")
STATUSES = {"ready", "yes", "no", "locked", "profile_changed", "unsupported", "stopped"}
ITEM_ID = re.compile(r"[0-9a-f]{32}")
FAILURES = {"locked": ("phone_locked", "Unlock the linked Android profile."),
            "unsupported": ("reader_unavailable", "The paired agent could not read this version of Reader."),
            "profile_changed": ("app_account_changed", "The active Reader profile changed after session approval.")}


def signature(key, sid, seq, reply, status, version, serial):
    message = "\n".join(("devicekit/reader/v1", sid, str(seq), reply, status, str(version), str(serial)))
    return hmac.new(key.encode(), message.encode("ascii"), hashlib.sha256).hexdigest()


class ReaderSession:
    def __init__(self, link, key, scope, reader_version, duration):
        self.link, self.epoch, self.agent = link.generation, link.key_epoch, link.agent_id
        self.serial, self.scope, self.version = link.user_serial, scope, reader_version
        self.key = key
        self.id = secrets.token_hex(32)
        self.expires = time.time() + duration
        self.deadline = time.monotonic() + duration
        self.condition = threading.Condition()
        self.requests = OrderedDict()
        self.account_ids = frozenset()
        self.sequence = 0
        self.last_seen = 0
        self.closed = False
        self.ended_by = None
        self.thread = None
        self.port = None

    def active(self):
        return self.end_reason() is None

    def end_reason(self):
        if self.closed:
            return self.ended_by
        now = time.monotonic()
        if now >= self.deadline or time.time() >= self.expires:
            return "expired"
        if self.sequence and now - self.last_seen >= 15:
            return "connection_lost"
        return None

    def current(self):
        with session_scope() as s:
            link, row = agent_screens.binding(s, self.scope, self.link)
            return link.agent_id == self.agent and link.key_epoch == self.epoch and agent_screens.enrollment_key(link,row) == self.key

    def close(self, reason="host"):
        with self.condition:
            self.ended_by = self.end_reason() or reason
            self.closed = True
            self.condition.notify_all()

    def poll(self, payload):
        keys = {"session","sequence","reply","status","version","user_serial","proof"}
        if not isinstance(payload, dict) or set(payload) != keys or payload["session"] != self.id:
            raise ValueError("Unknown session.")
        seq, reply, status = payload["sequence"], payload["reply"], payload["status"]
        version, serial, proof = payload["version"], payload["user_serial"], payload["proof"]
        if (type(seq) is not int or not 1 <= seq <= 2**53 or not isinstance(reply,str)
                or not (reply == "-" or ITEM_ID.fullmatch(reply)) or not isinstance(status,str) or status not in STATUSES
                or (reply == "-") != (status in ("ready","stopped"))
                or type(version) is not int or not 0 <= version <= 2147483647
                or type(serial) is not int or not -1 <= serial <= 2**53
                or not isinstance(proof,str) or not re.fullmatch("[a-f0-9]{64}", proof)
                or not hmac.compare_digest(signature(self.key,self.id,seq,reply,status,version,serial),proof)):
            raise ValueError("Invalid Reader session report.")
        with self.condition:
            if not self.active() or seq <= self.sequence or not self.current():
                raise ValueError("Reader session expired or changed.")
            self.sequence, self.last_seen = seq, time.monotonic()
            if status == "stopped":
                self.close("phone")
                return {"closed":True}
            if reply in self.requests and self.requests[reply]["result"] is None:
                if status in ("yes","no") and (serial != self.serial or version != self.version):
                    status = "profile_changed" if serial != self.serial else "unsupported"
                self.requests[reply]["result"] = status
                self.condition.notify_all()
            for ref, request in self.requests.items():
                if request["result"] is None and time.monotonic() < request["deadline"]:
                    return {"request": {"id":ref,"item":request["item"],"field":request["field"]}}
            return {"wait_ms":800}

    def inspect(self, scope, link, item, field):
        if item not in reader_action.ITEMS or field not in FIELDS:
            raise ValueError("Choose a known Reader item and status.")
        with self.condition:
            if scope != self.scope or link != self.link or not self.active():
                raise BlockRun("agent_session_unavailable", "Open a Reader session for this linked Android installation.")
            if not self.sequence or time.monotonic() - self.last_seen > 8:
                raise BlockRun("agent_session_offline", "Allow Reader checks on the phone and confirm its private connection.")
            if len(self.requests) >= 16:
                raise BlockRun("agent_session_busy", "The linked Reader session already has 16 pending checks.")
            ref = secrets.token_hex(16)
            request = {"item":item,"field":field,"result":None,"deadline":min(self.deadline,time.monotonic()+12)}
            self.requests[ref] = request
            try:
                from devicekit.services import run_limits
                while request["result"] is None and self.active() and time.monotonic() < request["deadline"]:
                    run_limits.check_deadline()
                    workflow_screen.check_current_authorization()
                    self.condition.wait(min(.35,max(0,request["deadline"]-time.monotonic())))
                if not self.active() or not request["result"]:
                    raise BlockRun("agent_session_offline", "The paired phone did not confirm this check before its deadline.")
                if not self.current():
                    raise ValueError("The paired Reader installation changed during its check.")
                status = request["result"]
                if status in FAILURES:
                    raise BlockRun(*FAILURES[status])
                if status != "yes":
                    raise BlockRun("reader_item_unsaved" if field == "saved" else "reader_item_unread",
                                   "Reader reports that this item is " + ("unsaved." if field == "saved" else "unread."))
                return {"item_id":item,"state":field,"app_version_code":self.version,"user_serial":self.serial,
                        "confirmed":True}
            except ValueError as exc:
                raise BlockRun("agent_link_changed", str(exc)) from None
            finally:
                self.requests.pop(ref,None)


class PollHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        path = "/v1/reader"
        sizes = self.headers.get_all("Content-Length", [])
        if (self.path != path or self.headers.get("Transfer-Encoding") or len(sizes) != 1
                or not re.fullmatch(r"[1-9][0-9]{0,3}", sizes[0]) or int(sizes[0]) > 2048):
            self.send_error(400)
            return
        try:
            result = self.server.session.poll(json.loads(self.rfile.read(int(sizes[0]))))
        except (ValueError, LookupError, RecursionError):
            self.send_error(403)
            return
        data = json.dumps(result,separators=(",",":")).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PollServer(ThreadingHTTPServer):
    allow_reuse_address = False
    request_queue_size = 8

    def __init__(self, address, session, tls):
        self.session, self.tls = session, tls
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, PollHandler)
        self.timeout = .3

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(4)
        return self.tls.wrap_socket(conn,server_side=True,do_handshake_on_connect=False), addr

    def process_request(self, sock, address):
        if not self.slots.acquire(False):
            self.shutdown_request(sock)
            return
        try:
            super().process_request(sock,address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, sock, address):
        try:
            super().process_request_thread(sock,address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # Closed clients and failed TLS handshakes contain no workflow evidence.


class ReaderSessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.session = None

    def status(self):
        session = self.session
        return ({"active":True,"connected":bool(session.sequence and time.monotonic()-session.last_seen <= 8),
                 "expires_at":session.expires, "link":session.link,"port":session.port}
                if session and session.active() else {"active":False, **({"ended_by":session.end_reason()} if session else {})})

    def stop(self):
        with self.lock:
            if self.session:
                self.session.close()
                if self.session.thread:
                    self.session.thread.join(3)
                self.session = None
        return {"active":False}

    def start(self, client, data):
        from template_host import gateway_port, private_ip
        if not isinstance(data,dict) or data.keys() - {"link","host","port","minutes","emulator","workspace"}:
            raise ValueError("Choose a linked installation and private host address.")
        host = private_ip(data.get("host"))
        port = gateway_port(data.get("port",7322))
        minutes = data.get("minutes",15)
        if type(minutes) is not int or not 1 <= minutes <= 30 or type(data.get("emulator",False)) is not bool:
            raise ValueError("Choose a session duration from 1 to 30 minutes.")
        workspace = str(uuid.UUID(str(data["workspace"]))) if data.get("workspace") else None
        scope = owner_scope(workspace)
        with self.lock:
            if self.session and self.session.active():
                raise ValueError("End the existing Reader session before starting another.")
            if self.session and self.session.thread:
                self.session.thread.join(3)
            with session_scope() as s:
                link, row = agent_screens.binding(s,scope,data.get("link"))
                device, identity, user, serial = link.device, link.identity, link.android_user, link.user_serial
                key = agent_screens.enrollment_key(link,row)
                session = ReaderSession(link,key,scope,5,minutes*60)
            try:
                with workflow_screen.external_screen(client,device) as verify:
                    connection = client.screen_connection(device)
                    if not connection or connection[0] != identity:
                        raise ValueError("Reconnect the Android installation used to create this link.")
                    report = phone_readiness.inspect(client,device,connection,[reader_action.READER,agent_screens.PACKAGE])
                    if not report["ready"] or (report["android_user"], report["user_serial"]) != (user,serial):
                        raise ValueError("Wake and unlock the linked Android profile.")
                    session.version = report["packages"][reader_action.READER]
                    if session.version not in (5,6):
                        raise ValueError("Install a supported Reader version (5 or 6) before opening an agent session.")
                    marker = app_accounts.read_marker(client,device,connection,user)
                    with session_scope() as s:
                        current_link, _ = agent_screens.binding(s,scope,session.link)
                        session.account_ids = app_accounts.active_on_link(s,scope,current_link,marker)
                    if not session.account_ids:
                        raise ValueError("Bind the active Reader profile to a named account on this phone before opening a session.")
                    profile = hashlib.sha256((session.id+":"+marker).encode("ascii")).hexdigest()
                    published = host
                    if data.get("emulator"):
                        if host != "127.0.0.1" or client.run_adb_command(["-t",str(connection[1]),"shell","getprop","ro.kernel.qemu"]) != "1":
                            raise ValueError("The emulator alias requires a loopback listener and a verified Android emulator.")
                        published = "10.0.2.2"
                    self._listen(session,host,published,port)
                    verify()
                    launch = ["-t",str(connection[1]),"shell","am","start","-W","--user",str(user),"-n",
                              agent_screens.PACKAGE+"/.ReaderSessionActivity","--es","host",published,"--ei","port",str(port),
                              "--es","session",session.id,"--es","profile",profile,"--es","pin",session.pin,
                              "--el","expires",str(int(session.expires*1000))]
                    if "Status: ok" not in client.run_adb_command(launch):
                        raise ValueError("Install the updated full DeviceKit agent and open the Reader session again.")
                    verify()
                    self.session = session
            except Exception as exc:
                session.close()
                if session.thread:
                    session.thread.join(3)
                if isinstance(exc,workflow_screen.ScreenUnavailable):
                    raise ValueError(str(exc)) from None
                raise
            return self.status()

    @staticmethod
    def _listen(session,host,published,port):
        from template_host import server_identity
        with tempfile.TemporaryDirectory(prefix="devicekit-reader-tls-") as tmp:
            directory = Path(tmp)
            session.pin = server_identity(directory,published,"DeviceKit Reader session",timedelta(hours=1))
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(directory/"server.pem",directory/"server.key")
        server = PollServer((host,port),session,tls)
        session.port = port
        def serve():
            with server:
                try:
                    while session.active():
                        server.handle_request()
                finally:
                    session.close()
        session.thread = threading.Thread(target=serve,name="reader-session",daemon=True)
        session.thread.start()


def check(client, config, device):
    scope = workflow_screen.current_owner_scope()
    with session_scope() as s:
        try:
            link, _ = agent_screens.binding(s,scope,config.get("link_id"))
            account = app_accounts.linked_account(s,scope,link,config.get("account_id")).id
        except ValueError as exc:
            raise BlockRun("agent_link_changed", str(exc)) from None
    manager = getattr(client,"reader_sessions",None)
    session = manager.session if manager else None
    if not scope or not session or not session.active():
        raise BlockRun("agent_session_unavailable", "Open a private Reader session with the installed host.")
    if account not in session.account_ids:
        raise BlockRun("app_account_changed", "Open a Reader session with the named account selected by this workflow.")
    workflow_screen.release_before_agent_check()
    return session.inspect(scope,config["link_id"],config.get("item_id"),config.get("field"))
