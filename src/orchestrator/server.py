"""Zero-dependency control-panel server (stdlib http.server).

Design for the environments it actually runs in:
- binds 0.0.0.0 so a sandbox/dev preview can reach it;
- same-origin by design: the page and the API are served by this one
  process, no external CDN/asset, no CORS wildcard, and no iframe blocking
  headers (it must stay embeddable in a preview pane);
- read-only until a control command is POSTed; every command is a durable
  file write that a running worker (or the next `tick`) honours;
- a single worker thread may be started to advance productions stage by
  stage, with a hard per-tick budget so one long render cannot wedge the
  server.

It never uploads anything. `UPLOAD_ENABLED` is irrelevant to this module.
"""

from __future__ import annotations

import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from src.orchestrator.dashboard import build_state
from src.orchestrator.orchestrator import MasterOrchestrator, _Paused
from src.orchestrator.project import ROOT, Project, list_projects

HERE = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(HERE, "dashboard.html")


class Worker(threading.Thread):
    """Advances running productions, one stage per tick, in the background."""

    def __init__(self, root: str, interval: float = 1.5):
        super().__init__(daemon=True)
        self.root = root
        self.interval = interval
        self.stop_event = threading.Event()
        self.last_error = ""

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                for summary in list_projects(self.root):
                    if summary["status"] != "running":
                        continue
                    project = Project.load(summary["id"], root=self.root)
                    orchestrator = MasterOrchestrator(
                        project, adapters=_adapters(project),
                        root=self.root)
                    try:
                        orchestrator.start(max_stages=1)
                    except _Paused:
                        pass
            except Exception:  # noqa: BLE001 - a worker must never die silently
                self.last_error = traceback.format_exc()[-1200:]
            self.stop_event.wait(self.interval)

    def stop(self) -> None:
        self.stop_event.set()


def _adapters(project: Project):
    from src.orchestrator.orchestrator import default_adapters
    simulated = bool(project.context().get("simulated"))
    return default_adapters(project, simulate=simulated)


class Handler(BaseHTTPRequestHandler):
    root = ROOT
    worker: Worker | None = None
    server_version = "DeepScanOrchestrator/1.0"

    # ------------------------------------------------------------- helpers
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: dict) -> None:
        self._send(status, json.dumps(obj, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return {}

    def log_message(self, fmt, *args):  # quieter, standard-looking logs
        print(f"[dashboard] {self.address_string()} {fmt % args}")

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            try:
                with open(HTML_PATH, "rb") as fh:
                    self._send(200, fh.read(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, b"dashboard.html missing",
                           "text/plain; charset=utf-8")
            return
        if url.path == "/api/projects":
            projects = list_projects(self.root)
            self._json(200, {
                "projects": projects,
                "worker": bool(self.worker and self.worker.is_alive()),
                "worker_error": (self.worker.last_error if self.worker else ""),
                "root": self.root,
            })
            return
        if url.path == "/api/project":
            project_id = (query.get("id") or [""])[0]
            try:
                project = Project.load(project_id, root=self.root)
            except FileNotFoundError:
                self._json(404, {"error": f"no project {project_id!r}"})
                return
            self._json(200, build_state(project, all_projects=list_projects(self.root)))
            return
        if url.path == "/healthz":
            self._json(200, {"ok": True})
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    # --------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802 - http.server API
        url = urlparse(self.path)
        body = self._body()
        try:
            if url.path == "/api/start":
                self._start(body)
            elif url.path == "/api/control":
                self._control(body)
            elif url.path == "/api/approve":
                self._approve(body)
            else:
                self._json(404, {"error": "unknown endpoint"})
        except Exception as exc:  # noqa: BLE001 - report, never crash a server
            self._json(400, {"error": f"{type(exc).__name__}: {exc}"})

    def _start(self, body: dict) -> None:
        topic = (body.get("topic") or "").strip()
        if not topic:
            self._json(400, {"error": "topic required"})
            return
        simulate = (body.get("mode") or "real") == "sim"
        from src.orchestrator.orchestrator import default_adapters
        project = Project.create(topic, niche=body.get("niche", ""), root=self.root)
        adapters = default_adapters(project, simulate=simulate)
        orchestrator = MasterOrchestrator(project, adapters=adapters, root=self.root)
        project.update_context(simulated=simulate)
        if simulate:
            from src.orchestrator.sim_adapters import simulation_notice
            project.bus.note(agent="orchestrator",
                             payload={"simulation": simulation_notice()})
        orchestrator.request_resume("dashboard start")
        project.set_status("running")
        project.save()
        self._json(200, {"id": project.id, "simulated": simulate})

    def _control(self, body: dict) -> None:
        project = Project.load((body.get("project") or "").strip(), root=self.root)
        command = body.get("command")
        orchestrator = MasterOrchestrator(project, adapters=_adapters(project),
                                          root=self.root)
        if command == "pause":
            orchestrator.request_pause("dashboard")
        elif command == "cancel":
            orchestrator.request_cancel("dashboard")
        elif command in ("resume", "run"):
            orchestrator.request_resume("dashboard")
            project.set_status("running")
            if project.stage("publish_prep").get("status") in ("done", "failed"):
                project.set_status("completed")
            project.save()
        elif command == "tick":
            orchestrator.request_resume("dashboard tick")
            try:
                orchestrator.start(max_stages=1)
            except _Paused:
                pass
        else:
            self._json(400, {"error": f"unknown command {command!r}"})
            return
        self._json(200, {"ok": True, "command": command,
                         "status": Project.load(project.id, root=self.root).status})

    def _approve(self, body: dict) -> None:
        project = Project.load((body.get("project") or "").strip(), root=self.root)
        orchestrator = MasterOrchestrator(project, adapters=_adapters(project),
                                          root=self.root)
        result = orchestrator.approve_claims([{
            "claim_id": body.get("claim_id", ""),
            "decision": body.get("decision", "approved"),
            "note": body.get("note", "dashboard"),
        }], by="human (dashboard)")
        self._json(200, result)


class DashboardServer:
    """Context manager around the HTTP server + optional worker thread."""

    def __init__(self, host: str = "0.0.0.0", port: int = 8787,
                 root: str = ROOT, with_worker: bool = True):
        handler = type("BoundHandler", (Handler,), {"root": root})
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.worker = Worker(root) if with_worker else None
        handler.worker = self.worker
        self.host, self.port = host, self.httpd.server_address[1]

    def start(self) -> DashboardServer:
        if self.worker:
            self.worker.start()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def serve_forever(self) -> None:
        if self.worker:
            self.worker.start()
        print(f"Deep Scan dashboard: http://{self.host}:{self.port}  "
              f"(root {self.httpd.RequestHandlerClass.root})")
        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        if self.worker:
            self.worker.stop()
        self.httpd.shutdown()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"
